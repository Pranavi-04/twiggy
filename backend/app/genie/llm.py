"""The model behind Genie, behind a small protocol so tests can script it.

Messages and tools use the OpenAI chat format, which LiteLLM speaks for every provider.
"""

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.config import Settings, get_settings

log = logging.getLogger(__name__)
_sleep = asyncio.sleep  # patched in tests
_now = time.monotonic  # patched in tests
MAX_COOLDOWN_S = 3600.0
STALL_COOLDOWN_S = 60.0

Message = dict[str, Any]
OnToken = Callable[[str], None]


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str = ""

    def as_message_part(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": self.raw_arguments or json.dumps(self.arguments),
            },
        }


@dataclass
class LLMReply:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    model: str = ""


class LLMUnavailable(Exception):
    """The provider could not be reached or refused us (no key, quota, outage)."""


class LLM(Protocol):
    model: str

    async def complete(
        self, messages: list[Message], tools: list[dict[str, Any]] | None, on_token: OnToken
    ) -> LLMReply: ...


def price_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Cost from the configured price table (USD per million tokens)."""
    prices = get_settings().genie_prices_per_mtok.get(model)
    if not prices:
        return 0.0
    return (prompt_tokens * prices[0] + completion_tokens * prices[1]) / 1_000_000


def _parse_args(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {"__invalid_json__": raw[:200]}
    return value if isinstance(value, dict) else {"__invalid_json__": raw[:200]}


class LiteLLMClient:
    """Streams from any LiteLLM-supported provider. The model comes from config; overloaded or
    failing models are retried with backoff, then the fallback models are tried in order."""

    def __init__(self, model: str | None = None, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.model = model or self.settings.genie_model
        self.models = [self.model, *self.settings.genie_fallback_models]
        # A (model, key number) whose quota is gone for a long while (e.g. a daily cap) is
        # skipped until this time instead of being retried with backoff on every call.
        self.cooling_until: dict[tuple[str, int], float] = {}

    def _api_keys(self, model: str) -> list[str | None]:
        """The keys to try for a model, in order."""
        s = self.settings
        if model.startswith("gemini/"):
            keys = dict.fromkeys(k for k in (s.gemini_api_key, s.gemini_api_key_second) if k)
            if keys:
                return list(keys)
        return [None]  # LiteLLM reads the provider's own env var

    def temperature(self, model: str) -> float:
        """Gemini 3 models get their own temperature (1.0); any other model the general one."""
        if is_gemini3(model):
            return self.settings.genie_gemini3_temperature
        return self.settings.genie_temperature

    async def complete(
        self, messages: list[Message], tools: list[dict[str, Any]] | None, on_token: OnToken
    ) -> LLMReply:
        last_error = "no model configured"
        now = _now()
        # The best model on either key comes before a weaker model.
        routes = [(m, i, k) for m in self.models for i, k in enumerate(self._api_keys(m), 1)]
        ready = [r for r in routes if self.cooling_until.get(r[:2], 0.0) <= now]
        stalled: set[str] = set()
        queue = list(ready or routes)  # all cooling down: try them anyway
        second_chance = False
        while queue:
            model, key_no, key = queue.pop(0)
            if model in stalled and not second_chance:
                continue
            for attempt in range(self.settings.genie_llm_retries + 1):
                emitted = False

                def tracked(text: str) -> None:
                    nonlocal emitted
                    emitted = True
                    on_token(text)

                try:
                    # LiteLLM's own timeout does not bound a streaming call that never answers
                    # (seen in the evals: 135 s with no response), so enforce it here too.
                    return await asyncio.wait_for(
                        self._complete_once(model, messages, tools, tracked, key),
                        self.settings.genie_llm_timeout_seconds,
                    )
                except Exception as exc:  # provider boundary
                    last_error = f"{model} (key {key_no}): {type(exc).__name__}: {str(exc)[:200]}"
                    log.warning("Genie LLM call failed (attempt %d) %s", attempt + 1, last_error)
                    if emitted:  # the user already saw part of a reply: do not repeat it
                        raise LLMUnavailable(last_error) from exc
                    if _timed_out(exc):
                        # Waiting out the same model again would hold the user for minutes:
                        # go to the next one, and skip this one for the rest of the turn. The
                        # model is slow, not the key, so the other key would not help.
                        stalled.add(model)
                        if not second_chance and all(m in stalled for m, _, _ in queue):
                            # Nothing else is left (the others are out of quota): a stall is
                            # often a one-off, so try this model once more before giving up.
                            second_chance = True
                            queue = [(model, key_no, key)]
                        for i in range(1, len(self._api_keys(model)) + 1):
                            until = max(
                                self.cooling_until.get((model, i), 0.0), _now() + STALL_COOLDOWN_S
                            )
                            self.cooling_until[(model, i)] = until
                        break
                    if not _retryable(exc):
                        break  # e.g. bad key or unknown model: try the next model
                    if (wait := _long_retry_delay(exc)) is not None:
                        # Quota exhausted for minutes or hours: retrying now only adds latency.
                        self.cooling_until[(model, key_no)] = _now() + min(wait, MAX_COOLDOWN_S)
                        log.warning(
                            "Genie LLM %s (key %d) out of quota; skipping it for %.0f s",
                            model,
                            key_no,
                            wait,
                        )
                        break
                    await _sleep(0.5 * 3**attempt)
        raise LLMUnavailable(last_error)

    async def _complete_once(
        self,
        model: str,
        messages: list[Message],
        tools: list[dict[str, Any]] | None,
        on_token: OnToken,
        api_key: str | None = None,
    ) -> LLMReply:
        import litellm  # heavy import, only when Genie actually talks to a model

        stream = await litellm.acompletion(
            model=model,
            messages=messages,
            tools=tools or None,
            temperature=self.temperature(model),
            stream=True,
            stream_options={"include_usage": True},
            timeout=self.settings.genie_llm_timeout_seconds,
            api_key=api_key,
            drop_params=True,  # e.g. newer Gemini models reject temperature
        )
        chunks = []
        async for chunk in stream:
            chunks.append(chunk)
            choices = getattr(chunk, "choices", None) or []
            delta = getattr(choices[0], "delta", None) if choices else None
            text = getattr(delta, "content", None) if delta else None
            if text:
                on_token(text)
        full = litellm.stream_chunk_builder(chunks, messages=messages)
        if full is None:
            raise RuntimeError("the model returned nothing")

        msg = full.choices[0].message  # type: ignore[union-attr]
        calls = [
            ToolCall(
                id=tc.id or f"call_{i}",
                name=tc.function.name or "",
                arguments=_parse_args(tc.function.arguments),
                raw_arguments=tc.function.arguments or "",
            )
            for i, tc in enumerate(getattr(msg, "tool_calls", None) or [])
        ]
        usage = getattr(full, "usage", None)
        prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion = int(getattr(usage, "completion_tokens", 0) or 0)
        cost = price_usd(model, prompt, completion)
        if not cost:
            try:  # LiteLLM may know prices the table lacks; unknown models must not crash
                cost = float(litellm.completion_cost(completion_response=full, model=model))
            except Exception:
                cost = 0.0
        return LLMReply(
            content=msg.content or "",
            tool_calls=calls,
            prompt_tokens=prompt,
            completion_tokens=completion,
            cost_usd=cost,
            model=model,
        )


def is_gemini3(model: str) -> bool:
    """'gemini/gemini-3.1-flash-lite', 'vertex_ai/gemini-3-pro', 'gemini-3.5-flash-lite'."""
    return model.rsplit("/", 1)[-1].lower().startswith("gemini-3")


_RETRY_DELAY = re.compile(r"retryDelay\W+(\d+(?:\.\d+)?)s")


def _long_retry_delay(exc: Exception) -> float | None:
    """Seconds the provider says to wait, when that is longer than a backoff could cover (a
    429 from a daily quota carries e.g. "retryDelay": "10188s"; a per-minute one a few s)."""
    m = _RETRY_DELAY.search(str(exc))
    if m and float(m.group(1)) > 60:
        return float(m.group(1))
    return None


def _timed_out(exc: Exception) -> bool:
    return isinstance(exc, TimeoutError) or "Timeout" in type(exc).__name__


def _retryable(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status == 429 or status >= 500
    name = type(exc).__name__
    return any(
        k in name for k in ("RateLimit", "ServiceUnavailable", "InternalServer", "APIConnection")
    )


# --- Tests ----------------------------------------------------------------------------------

Step = LLMReply | Callable[[list[Message], list[dict[str, Any]] | None], LLMReply] | Exception


class ScriptedLLM:
    """Replays a script, one step per model call. A step may be a reply, a function of the
    messages and tools (to pick ids from earlier tool results), or an exception to raise.
    Every call is recorded for assertions."""

    model = "scripted"

    def __init__(self, steps: Sequence[Step]) -> None:
        self.steps = list(steps)
        self.calls: list[tuple[list[Message], list[dict[str, Any]] | None]] = []

    async def complete(
        self, messages: list[Message], tools: list[dict[str, Any]] | None, on_token: OnToken
    ) -> LLMReply:
        self.calls.append(([dict(m) for m in messages], tools))
        if not self.steps:
            reply = LLMReply(content="(end of script)")
        else:
            step = self.steps.pop(0)
            if isinstance(step, Exception):
                raise step
            reply = step(messages, tools) if callable(step) else step
        for word in reply.content.split(" "):
            if word:
                on_token(word + " ")
        reply.prompt_tokens = reply.prompt_tokens or 100
        reply.completion_tokens = reply.completion_tokens or 10
        return reply

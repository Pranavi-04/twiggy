"""Retries and fallbacks around the real provider, with the provider faked."""

from typing import Any

import pytest

from app.config import get_settings
from app.genie import llm as llm_module
from app.genie.llm import LiteLLMClient, LLMReply, LLMUnavailable


class Status(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"status {status_code}")
        self.status_code = status_code


def client_with(outcomes: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch) -> LiteLLMClient:
    settings = get_settings().model_copy(
        update={
            "genie_model": "p/main",
            "genie_fallback_models": ["p/backup"],
            "genie_llm_retries": 2,
        }
    )
    client = LiteLLMClient(settings=settings)
    tried: list[str] = []

    async def once(model: str, messages: Any, tools: Any, on_token: Any, key: Any) -> LLMReply:
        tried.append(model)
        result = outcomes[model].pop(0)
        if isinstance(result, Exception):
            if getattr(result, "emit", False):
                on_token("partial ")
            raise result
        return LLMReply(content=result, model=model)

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(client, "_complete_once", once)
    monkeypatch.setattr(llm_module, "_sleep", no_sleep)
    client.tried = tried  # type: ignore[attr-defined]
    return client


async def test_overloaded_model_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    c = client_with({"p/main": [Status(503), Status(429), "hi"]}, monkeypatch)
    reply = await c.complete([], None, lambda _: None)
    assert reply.content == "hi" and reply.model == "p/main"
    assert c.tried == ["p/main"] * 3  # type: ignore[attr-defined]


async def test_falls_back_after_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    c = client_with({"p/main": [Status(503)] * 3, "p/backup": ["from backup"]}, monkeypatch)
    reply = await c.complete([], None, lambda _: None)
    assert reply.model == "p/backup"


async def test_bad_key_skips_straight_to_the_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    c = client_with({"p/main": [Status(401)], "p/backup": ["ok"]}, monkeypatch)
    assert (await c.complete([], None, lambda _: None)).content == "ok"
    assert c.tried == ["p/main", "p/backup"]  # type: ignore[attr-defined]


async def test_all_failing_is_llm_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    c = client_with({"p/main": [Status(404)], "p/backup": [Status(500)] * 3}, monkeypatch)
    with pytest.raises(LLMUnavailable):
        await c.complete([], None, lambda _: None)


async def test_no_retry_once_tokens_reached_the_user(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = Status(503)
    broken.emit = True  # type: ignore[attr-defined]
    c = client_with({"p/main": [broken, "never"]}, monkeypatch)
    with pytest.raises(LLMUnavailable):
        await c.complete([], None, lambda _: None)
    assert c.tried == ["p/main"]  # type: ignore[attr-defined]


class Quota(Status):
    """A 429 like Gemini's daily free-tier cap."""

    def __init__(self, delay_s: int) -> None:
        super().__init__(429)
        self.args = (
            f'quotaId": "GenerateRequestsPerDayPerProjectPerModel" "retryDelay": "{delay_s}s"',
        )


async def test_daily_quota_skips_the_model_until_it_resets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Regression (found by the evals): with the main model's daily quota gone, every call
    # retried it with backoff before falling back, adding ~10 s per model call.
    clock = [1000.0]
    monkeypatch.setattr(llm_module, "_now", lambda: clock[0])
    c = client_with(
        {"p/main": [Quota(10188), "main is back"], "p/backup": ["b1", "b2"]}, monkeypatch
    )
    assert (await c.complete([], None, lambda _: None)).content == "b1"
    assert (await c.complete([], None, lambda _: None)).content == "b2"
    assert c.tried == ["p/main", "p/backup", "p/backup"]  # type: ignore[attr-defined]
    clock[0] += 3601  # the cooldown is capped at an hour
    assert (await c.complete([], None, lambda _: None)).content == "main is back"


async def test_short_rate_limit_is_still_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    c = client_with({"p/main": [Quota(7), "hi"]}, monkeypatch)
    assert (await c.complete([], None, lambda _: None)).content == "hi"
    assert c.tried == ["p/main", "p/main"]  # type: ignore[attr-defined]


async def test_every_model_cooling_down_still_tries(monkeypatch: pytest.MonkeyPatch) -> None:
    c = client_with({"p/main": [Quota(5000), "late"], "p/backup": [Quota(5000)]}, monkeypatch)
    with pytest.raises(LLMUnavailable):
        await c.complete([], None, lambda _: None)
    assert (await c.complete([], None, lambda _: None)).content == "late"


async def test_a_stalled_call_times_out_and_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    # Regression (found by the evals): a streaming request that never answered held a Genie
    # turn for 135 s although the timeout was 60 s.
    import asyncio

    settings = get_settings().model_copy(
        update={
            "genie_model": "p/main",
            "genie_fallback_models": ["p/backup"],
            "genie_llm_retries": 0,
            "genie_llm_timeout_seconds": 0.05,
        }
    )
    c = LiteLLMClient(settings=settings)

    async def once(model: str, messages: Any, tools: Any, on_token: Any, key: Any) -> LLMReply:
        if model == "p/main":
            await asyncio.sleep(30)
        return LLMReply(content="backup", model=model)

    monkeypatch.setattr(c, "_complete_once", once)
    reply = await asyncio.wait_for(c.complete([], None, lambda _: None), 5)
    assert reply.model == "p/backup"


async def test_a_timeout_is_not_retried_on_the_same_model(monkeypatch: pytest.MonkeyPatch) -> None:
    # Three waits per model, on every tool round, kept a live chat "thinking" for minutes.
    clock = [1000.0]
    monkeypatch.setattr(llm_module, "_now", lambda: clock[0])
    c = client_with({"p/main": [TimeoutError(), "back"], "p/backup": ["b1", "b2"]}, monkeypatch)
    assert (await c.complete([], None, lambda _: None)).content == "b1"
    assert (await c.complete([], None, lambda _: None)).content == "b2"
    assert c.tried == ["p/main", "p/backup", "p/backup"]  # type: ignore[attr-defined]
    clock[0] += 61
    assert (await c.complete([], None, lambda _: None)).content == "back"


async def test_the_last_model_left_gets_a_second_chance_after_a_stall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Regression (live): the main model was out of quota, the backup stalled once, and Genie
    # gave up although the backup answered a moment later.
    c = client_with({"p/main": [Quota(9000)], "p/backup": [TimeoutError(), "ok"]}, monkeypatch)
    assert (await c.complete([], None, lambda _: None)).content == "ok"
    assert c.tried == ["p/main", "p/backup", "p/backup"]  # type: ignore[attr-defined]


async def test_a_second_stall_gives_up(monkeypatch: pytest.MonkeyPatch) -> None:
    c = client_with(
        {"p/main": [Quota(9000)], "p/backup": [TimeoutError(), TimeoutError(), "late"]}, monkeypatch
    )
    with pytest.raises(LLMUnavailable):
        await c.complete([], None, lambda _: None)
    assert c.tried == ["p/main", "p/backup", "p/backup"]  # type: ignore[attr-defined]


def test_gemini_key_is_passed_only_to_gemini() -> None:
    keys = {"gemini_api_key": "k", "gemini_api_key_second": ""}
    c = LiteLLMClient(settings=get_settings().model_copy(update=keys))
    assert c._api_keys("gemini/x") == ["k"]
    assert c._api_keys("groq/y") == [None]


async def test_the_second_key_takes_over_when_the_first_is_out_of_quota(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings = get_settings().model_copy(
        update={
            "genie_model": "gemini/main",
            "genie_fallback_models": ["gemini/backup"],
            "gemini_api_key": "first-secret",
            "gemini_api_key_second": "second-secret",
        }
    )
    c = LiteLLMClient(settings=settings)
    tried: list[tuple[str, str]] = []
    broken: dict[tuple[str, str], Exception] = {("gemini/main", "first-secret"): Quota(9000)}

    async def once(model: str, messages: Any, tools: Any, on_token: Any, key: Any) -> LLMReply:
        tried.append((model, key))
        if error := broken.get((model, key)):
            raise error
        return LLMReply(content="ok", model=model)

    monkeypatch.setattr(c, "_complete_once", once)
    # The same, best model on the second key, and the first key is not tried again.
    assert (await c.complete([], None, lambda _: None)).model == "gemini/main"
    assert (await c.complete([], None, lambda _: None)).model == "gemini/main"
    assert tried == [
        ("gemini/main", "first-secret"),
        ("gemini/main", "second-secret"),
        ("gemini/main", "second-secret"),
    ]
    # Both keys out: the fallback model, on the first key.
    broken["gemini/main", "second-secret"] = Quota(9000)
    assert (await c.complete([], None, lambda _: None)).model == "gemini/backup"
    assert tried[-1] == ("gemini/backup", "first-secret")
    assert "secret" not in caplog.text, "keys are never logged"


async def test_a_stalled_model_is_not_tried_on_the_other_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings().model_copy(
        update={
            "genie_model": "gemini/main",
            "genie_fallback_models": ["gemini/backup"],
            "gemini_api_key": "a",
            "gemini_api_key_second": "b",
        }
    )
    c = LiteLLMClient(settings=settings)
    tried: list[str] = []

    async def once(model: str, messages: Any, tools: Any, on_token: Any, key: Any) -> LLMReply:
        tried.append(model)
        if model == "gemini/main":
            raise TimeoutError
        return LLMReply(content="ok", model=model)

    monkeypatch.setattr(c, "_complete_once", once)
    await c.complete([], None, lambda _: None)
    await c.complete([], None, lambda _: None)
    assert tried == ["gemini/main", "gemini/backup", "gemini/backup"]


@pytest.mark.parametrize(
    ("model", "temperature"),
    [
        ("gemini/gemini-3.1-flash-lite", 1.0),
        ("gemini/gemini-3.5-flash-lite", 1.0),
        ("vertex_ai/gemini-3-pro", 1.0),
        ("gemini/gemini-2.5-flash", 0.0),
        ("groq/llama-3.3-70b-versatile", 0.0),
    ],
)
async def test_gemini_3_runs_at_temperature_one(
    model: str, temperature: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gemini 3 below 1.0 can loop (LiteLLM warns about it); other models keep their setting."""
    import litellm

    seen: dict[str, Any] = {}

    async def fake(**kwargs: Any) -> Any:
        seen.update(kwargs)
        raise RuntimeError("stop here")

    monkeypatch.setattr(litellm, "acompletion", fake)
    c = LiteLLMClient(settings=get_settings().model_copy(update={"genie_temperature": 0.0}))
    with pytest.raises(RuntimeError):
        await c._complete_once(model, [], None, lambda _: None)
    assert seen["temperature"] == temperature

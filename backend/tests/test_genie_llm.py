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

    async def once(model: str, messages: Any, tools: Any, on_token: Any) -> LLMReply:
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


def test_gemini_key_is_passed_only_to_gemini() -> None:
    settings = get_settings().model_copy(update={"gemini_api_key": "k"})
    c = LiteLLMClient(settings=settings)
    assert c._api_key("gemini/x") == "k"
    assert c._api_key("groq/y") is None

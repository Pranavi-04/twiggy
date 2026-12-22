"""POST /api/genie/chat: one chat message in, a stream of Server-Sent Events out.

Events: token {text}, tool_call {name, arguments, blocked}, tool_result {name, ok, summary},
cart_updated {cart}, confirmation_required {stage, items, total, eta_min, high_value, ...},
order_placed {order}, error {code, message},
repeat_options {options: [{index, restaurant_name, dishes: [{name, quantity}], total,
                times_ordered, last_ordered}]} (sent with the "Want to repeat a past order?"
                question; replying "1", "2" or "3" picks one),
done {thread_id, outcome, awaiting_reply,
      usage {prompt_tokens, completion_tokens, cost_usd, model}}.
Replying to a confirmation ("yes") is just the next message on the same thread_id.
"""

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sse_starlette import EventSourceResponse, ServerSentEvent

from app import db
from app.api.deps import CurrentUser, _bearer
from app.errors import AppError
from app.genie.llm import LLMUnavailable
from app.genie.service import Genie
from app.models import AgentRun

log = logging.getLogger(__name__)
router = APIRouter(prefix="/genie", tags=["genie"])


class ChatIn(BaseModel):
    message: Annotated[str, Field(min_length=1, max_length=2000)]
    thread_id: Annotated[
        str | None,
        Field(pattern=r"^[A-Za-z0-9_-]{1,64}$", description="Omit to start a new chat"),
    ] = None


def get_genie(request: Request) -> Genie:
    genie: Genie | None = getattr(request.app.state, "genie", None)
    if genie is None:
        raise AppError(
            "GENIE_DISABLED",
            "Genie is not running on this server.",
            status=503,
            hint="Use the MCP server at /mcp or the REST API instead.",
        )
    return genie


async def _record(run: AgentRun) -> None:
    try:
        async with db.SessionLocal() as session:
            session.add(run)
            await session.commit()
    except Exception:  # recording must never break a chat
        log.exception("could not record agent run")


@router.post("/chat", response_class=EventSourceResponse)
async def chat(
    body: ChatIn,
    principal: CurrentUser,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    genie: Annotated[Genie, Depends(get_genie)],
) -> EventSourceResponse:
    assert creds is not None  # CurrentUser already verified it
    thread_id = body.thread_id or uuid.uuid4().hex

    async def events() -> AsyncIterator[ServerSentEvent]:
        started = time.monotonic()
        usage: dict[str, Any] = {"prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0}
        tool_calls, outcome, model = 0, "error", genie.llm.model
        try:
            async for event, data in genie.run(
                principal.user_id, creds.credentials, thread_id, body.message
            ):
                if event == "_usage":
                    for k in usage:
                        usage[k] += data.get(k) or 0
                    model = str(data.get("model") or model)
                    continue
                if event == "tool_call":
                    tool_calls += 1
                if event == "done":
                    outcome = str(data.get("outcome"))
                    data = {**data, "usage": {**usage, "model": model}}
                yield ServerSentEvent(data=json.dumps(data, ensure_ascii=False), event=event)
        except LLMUnavailable as exc:
            log.warning("Genie LLM unavailable: %s", exc)
            outcome = "llm_unavailable"
            err = {
                "code": "LLM_UNAVAILABLE",
                "message": "Genie's language model is not reachable right now. Nothing was "
                "ordered; please try again in a moment.",
            }
            yield ServerSentEvent(data=json.dumps(err), event="error")
            done = {"thread_id": thread_id, "outcome": outcome, "awaiting_reply": False}
            yield ServerSentEvent(data=json.dumps(done), event="done")
        except Exception:
            log.exception("Genie failed")
            err = {"code": "GENIE_ERROR", "message": "Something went wrong. Nothing was ordered."}
            yield ServerSentEvent(data=json.dumps(err), event="error")
            done = {"thread_id": thread_id, "outcome": outcome, "awaiting_reply": False}
            yield ServerSentEvent(data=json.dumps(done), event="done")
        finally:
            await _record(
                AgentRun(
                    user_id=principal.user_id,
                    thread_id=thread_id,
                    model=model[:120],
                    prompt_tokens=usage["prompt_tokens"],
                    completion_tokens=usage["completion_tokens"],
                    cost_usd=usage["cost_usd"],
                    latency_ms=int((time.monotonic() - started) * 1000),
                    tool_calls=tool_calls,
                    outcome=outcome[:40],
                )
            )

    return EventSourceResponse(events(), ping=15)

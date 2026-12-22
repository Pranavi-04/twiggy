"""GET /api/orders/{order_id}/events: an order's status changes as Server-Sent Events.

Each event is one order_events row: `id` is the row id, `event` is "status", and `data` is
{order_id, status, label, at}. On connect the stream replays every row after Last-Event-ID
(all rows when absent), then follows the order live and closes after DELIVERED or CANCELLED.
Reconnect with the last id you saw to miss nothing. Only the order's owner may open it;
anyone else gets the same 404 as an unknown id.
"""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Header
from sqlalchemy import select
from sse_starlette import EventSourceResponse, ServerSentEvent

from app import db
from app.api.deps import Ctx
from app.config import get_settings
from app.errors import AppError
from app.models import Order, OrderEvent
from app.services.live import hub

router = APIRouter(tags=["orders"])

TERMINAL = frozenset({"DELIVERED", "CANCELLED"})
LABELS = {
    "PLACED": "Order placed",
    "ACCEPTED": "Accepted",
    "PREPARING": "Preparing",
    "OUT_FOR_DELIVERY": "Out for delivery",
    "DELIVERED": "Delivered",
    "CANCELLED": "Cancelled",
}


def _not_found(order_id: str) -> AppError:
    return AppError(
        "ORDER_NOT_FOUND",
        f"No order {order_id}.",
        status=404,
        hint="Use an order id returned by place_order.",
    )


def _last_id(raw: str | None) -> int:
    try:
        return max(0, int((raw or "0").strip()))
    except ValueError:
        return 0


async def _rows_after(order_id: str, after: int) -> list[OrderEvent]:
    async with db.SessionLocal() as session:
        rows = await session.scalars(
            select(OrderEvent)
            .where(OrderEvent.order_id == order_id, OrderEvent.id > after)
            .order_by(OrderEvent.id)
        )
        return list(rows.all())


async def _status(order_id: str) -> str | None:
    async with db.SessionLocal() as session:
        return await session.scalar(select(Order.status).where(Order.id == order_id))


def _event(e: OrderEvent) -> ServerSentEvent:
    data: dict[str, Any] = {
        "order_id": e.order_id,
        "status": e.status,
        "label": LABELS.get(e.status, e.status),
        "at": e.at.isoformat(),
    }
    return ServerSentEvent(data=json.dumps(data), event="status", id=str(e.id))


@router.get("/orders/{order_id}/events", response_class=EventSourceResponse)
async def order_events(
    order_id: str,
    ctx: Ctx,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> EventSourceResponse:
    order_id = order_id.strip()
    async with db.SessionLocal() as session:
        owned = await session.scalar(
            select(Order.id).where(Order.id == order_id, Order.user_id == ctx.user_id)
        )
    if owned is None:  # unknown, or another user's: the same answer
        raise _not_found(order_id)
    poll = get_settings().order_events_poll_seconds

    async def stream() -> AsyncIterator[ServerSentEvent]:
        last = _last_id(last_event_id)
        # Subscribe before the first read, so nothing can slip between replay and live.
        with hub.subscribe(ctx.user_id) as queue:
            while True:
                rows = await _rows_after(order_id, last)
                for e in rows:
                    last = e.id
                    yield _event(e)
                    if e.status in TERMINAL:
                        return
                if not rows and await _status(order_id) in TERMINAL:
                    return  # reconnected after the end: nothing more will come
                # Wait for a notification about this user's orders, or re-read on a timer.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(queue.get(), timeout=poll)
                while not queue.empty():  # one re-read covers every queued wake-up
                    queue.get_nowait()

    return EventSourceResponse(stream(), ping=15)

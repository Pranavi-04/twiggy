"""Moves orders along PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED.

Runs as one asyncio task per API process. FOR UPDATE SKIP LOCKED lets several replicas run it
without double-stepping an order. If it falls behind, it catches up step by step, stamping
each event with the time it was due.
"""

import asyncio
import contextlib
import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.clock import clock
from app.config import get_settings
from app.models import Order, OrderEvent
from app.services.orders import ACTIVE, notify, status_duration

log = logging.getLogger("twiggy.simulator")

NEXT = {
    "PLACED": "ACCEPTED",
    "ACCEPTED": "PREPARING",
    "PREPARING": "OUT_FOR_DELIVERY",
    "OUT_FOR_DELIVERY": "DELIVERED",
}


async def advance_due(session: AsyncSession, now: datetime | None = None, batch: int = 100) -> int:
    """Advance every due order as far as it should have got by `now`. Returns steps taken."""
    now = now or clock.now()
    orders = (
        await session.scalars(
            select(Order)
            .where(Order.status.in_(ACTIVE), Order.next_step_at <= now)
            .order_by(Order.next_step_at)
            .limit(batch)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
    ).all()
    steps = 0
    for o in orders:
        while o.status in NEXT and o.next_step_at is not None and o.next_step_at <= now:
            at = o.next_step_at
            o.status = NEXT[o.status]
            duration = status_duration(o, o.status)
            o.next_step_at = None if duration is None else at + duration
            session.add(OrderEvent(order_id=o.id, status=o.status, at=at))
            steps += 1
        await notify(session, o)
    await session.commit()
    return steps


async def run_simulator(maker: async_sessionmaker[AsyncSession], stop: asyncio.Event) -> None:
    interval = get_settings().simulator_interval_seconds
    log.info("order simulator started (speed x%s)", get_settings().sim_speed)
    while not stop.is_set():
        try:
            async with maker() as session:
                await advance_due(session)
        except Exception:  # keep the loop alive; the next tick retries
            log.exception("simulator tick failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)

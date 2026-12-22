"""Live order events: one LISTEN connection per API process, fanned out to in-memory queues.

orders.notify() sends pg_notify('order_events', {order_id, user_id, status}) whenever an
order moves (place, the simulator, cancel). The listener holds one dedicated asyncpg
connection on that channel and wakes every subscriber of that user. A notification is only
a wake-up: the SSE endpoint reads the order_events rows itself, so a missed or merged
notification loses nothing, and the endpoint also re-reads on a timer when the listener is
down or disabled.
"""

import asyncio
import contextlib
import json
import logging
from collections import defaultdict
from collections.abc import Iterator
from typing import Any

import asyncpg  # type: ignore[import-untyped]

log = logging.getLogger("twiggy.live")

CHANNEL = "order_events"
QUEUE_SIZE = 100


def asyncpg_dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


class OrderEventHub:
    def __init__(self) -> None:
        self._subs: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)
        self.connected = asyncio.Event()

    @contextlib.contextmanager
    def subscribe(self, user_id: object) -> Iterator[asyncio.Queue[dict[str, Any]]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(QUEUE_SIZE)
        key = str(user_id)
        self._subs[key].add(q)
        try:
            yield q
        finally:
            self._subs[key].discard(q)
            if not self._subs[key]:
                del self._subs[key]

    def subscribers(self, user_id: object) -> int:
        return len(self._subs.get(str(user_id), ()))

    def publish(self, payload: dict[str, Any]) -> None:
        for q in list(self._subs.get(str(payload.get("user_id")), ())):
            with contextlib.suppress(asyncio.QueueFull):  # a slow reader re-reads the rows
                q.put_nowait(payload)

    def _on_notify(self, _conn: object, _pid: int, _channel: str, raw: str) -> None:
        try:
            payload = json.loads(raw)
        except ValueError:
            log.warning("ignoring malformed order_events payload")
            return
        if isinstance(payload, dict):
            self.publish(payload)

    async def run(self, dsn: str, stop: asyncio.Event, retry_seconds: float = 2.0) -> None:
        """LISTEN until stop is set, reconnecting (with backoff) whenever the connection drops."""
        delay = retry_seconds
        while not stop.is_set():
            conn: Any = None
            lost = asyncio.Event()
            try:
                conn = await asyncpg.connect(asyncpg_dsn(dsn), timeout=10)
                conn.add_termination_listener(lambda _c, lost=lost: lost.set())
                await conn.add_listener(CHANNEL, self._on_notify)
                self.connected.set()
                delay = retry_seconds
                log.info("listening on %s", CHANNEL)
                waits = [asyncio.ensure_future(stop.wait()), asyncio.ensure_future(lost.wait())]
                try:
                    await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for w in waits:
                        w.cancel()
                if lost.is_set() and not stop.is_set():
                    log.warning("order_events listener lost its connection; reconnecting")
            except (OSError, asyncpg.PostgresError, TimeoutError) as exc:
                log.warning("order_events listener cannot connect (%s); retrying", exc)
            finally:
                self.connected.clear()
                if conn is not None and not conn.is_closed():
                    with contextlib.suppress(Exception):
                        await conn.close(timeout=5)
            if not stop.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=delay)
                delay = min(delay * 2, 30.0)


hub = OrderEventHub()

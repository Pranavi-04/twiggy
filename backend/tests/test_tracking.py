"""G3: live order tracking. GET /api/orders/{id}/events replays order_events after
Last-Event-ID, follows the order live through the LISTEN hub and closes when it ends."""

import asyncio
import json
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.clock import clock
from app.config import get_settings
from app.services.live import OrderEventHub, hub
from app.services.simulator import advance_due
from tests.test_genie import make_user
from tests.test_usuals import dish, order

pytestmark = pytest.mark.usefixtures("seeded")

ALL = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


async def simulate(engine: AsyncEngine, minutes: float) -> None:
    clock.advance(minutes=minutes)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        await advance_due(session, clock.now())


def parse(body: str) -> list[dict[str, Any]]:
    out = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        ev: dict[str, Any] = {}
        for line in block.split("\n"):
            if line.startswith("id:"):
                ev["id"] = int(line[3:].strip())
            elif line.startswith("event:"):
                ev["event"] = line[6:].strip()
            elif line.startswith("data:"):
                ev["data"] = json.loads(line[5:].strip())
        if "data" in ev:
            out.append(ev)
    return out


async def events(
    client: AsyncClient, headers: dict[str, str], order_id: str, last: int | None = None
) -> list[dict[str, Any]]:
    h = headers | ({"Last-Event-ID": str(last)} if last is not None else {})
    r = await client.get(f"/api/orders/{order_id}/events", headers=h)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    return parse(r.text)


async def test_replay_and_resume_after_last_event_id(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    oid = await order(client, u.headers, [((await dish(seeded)).id, 1)])
    await simulate(seeded, 120)

    full = await events(client, u.headers, oid)  # closes by itself after DELIVERED
    assert [e["data"]["status"] for e in full] == ALL
    assert all(e["event"] == "status" and e["data"]["order_id"] == oid for e in full)
    assert [e["data"]["label"] for e in full][-2:] == ["Out for delivery", "Delivered"]
    ids = [e["id"] for e in full]
    assert ids == sorted(ids) and len(set(ids)) == 5

    rest = await events(client, u.headers, oid, last=ids[1])
    assert [e["data"]["status"] for e in rest] == ALL[2:]
    assert [e["id"] for e in rest] == ids[2:]
    assert await events(client, u.headers, oid, last=ids[-1]) == [], "ended: closes at once"


async def test_another_users_order_is_not_found(client: AsyncClient, seeded: AsyncEngine) -> None:
    a, b = await make_user(client), await make_user(client)
    oid = await order(client, a.headers, [((await dish(seeded)).id, 1)])
    theirs = await client.get(f"/api/orders/{oid}/events", headers=b.headers)
    unknown = await client.get("/api/orders/ord_doesnotexist/events", headers=b.headers)
    assert theirs.status_code == unknown.status_code == 404
    assert theirs.json()["error"]["code"] == unknown.json()["error"]["code"] == "ORDER_NOT_FOUND"
    assert theirs.json()["error"]["hint"]
    assert (await client.get(f"/api/orders/{oid}/events")).status_code == 401


async def test_a_cancelled_order_ends_the_stream(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    oid = await order(client, u.headers, [((await dish(seeded)).id, 1)])
    r = await client.post(f"/api/orders/{oid}/cancel", headers=u.headers, json={})
    assert r.status_code == 200
    got = await events(client, u.headers, oid)
    assert [e["data"]["status"] for e in got] == ["PLACED", "CANCELLED"]


async def test_live_events_arrive_through_the_listener(
    client: AsyncClient, seeded: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stream is open before the order moves; only the LISTEN hub can wake it in time
    (the fallback re-read is pushed out to a minute)."""
    monkeypatch.setattr(get_settings(), "order_events_poll_seconds", 60.0)
    u = await make_user(client)
    oid = await order(client, u.headers, [((await dish(seeded)).id, 1)])

    stop = asyncio.Event()
    listener = asyncio.create_task(hub.run(get_settings().test_database_url, stop))
    try:
        await asyncio.wait_for(hub.connected.wait(), timeout=10)
        stream = asyncio.create_task(events(client, u.headers, oid))
        for _ in range(200):
            if hub.subscribers(u.user_id):
                break
            await asyncio.sleep(0.02)
        assert hub.subscribers(u.user_id) == 1
        await simulate(seeded, 120)
        got = await asyncio.wait_for(stream, timeout=15)
    finally:
        stop.set()
        await listener
    assert [e["data"]["status"] for e in got] == ALL
    assert hub.subscribers(u.user_id) == 0, "the subscription ends with the stream"


async def test_hub_fans_out_by_user() -> None:
    h = OrderEventHub()
    with h.subscribe("u1") as q1, h.subscribe("u1") as q2, h.subscribe("u2") as q3:
        h._on_notify(None, 0, "order_events", '{"order_id": "o", "user_id": "u1"}')
        h._on_notify(None, 0, "order_events", "not json")
        assert q1.qsize() == q2.qsize() == 1 and q3.empty()
    assert h.subscribers("u1") == 0


async def test_listener_reconnects_after_losing_its_connection(seeded: AsyncEngine) -> None:
    h = OrderEventHub()
    stop = asyncio.Event()
    task = asyncio.create_task(h.run(get_settings().test_database_url, stop, retry_seconds=0.05))
    try:
        await asyncio.wait_for(h.connected.wait(), timeout=10)
        async with seeded.begin() as conn:
            killed = (
                await conn.execute(
                    text(
                        "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                        "WHERE query ILIKE 'LISTEN%order_events%' AND pid <> pg_backend_pid()"
                    )
                )
            ).scalar_one()
        assert killed >= 1
        for _ in range(250):  # it drops, then comes back on its own
            if not h.connected.is_set():
                break
            await asyncio.sleep(0.02)
        await asyncio.wait_for(h.connected.wait(), timeout=10)

        with h.subscribe("someone") as q:
            async with seeded.begin() as conn:
                await conn.execute(
                    text("SELECT pg_notify('order_events', :p)"),
                    {"p": json.dumps({"order_id": "o", "user_id": "someone", "status": "X"})},
                )
            assert (await asyncio.wait_for(q.get(), timeout=10))["status"] == "X"
    finally:
        stop.set()
        await task

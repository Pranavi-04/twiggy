"""The recent cart: the newest of the last replaced cart and the last order, restored with one
tap (GET /api/cart/recent, POST /api/cart/recent/restore)."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.clock import clock
from tests.test_commerce import add, code, place, preview, user

pytestmark = pytest.mark.usefixtures("seeded")

H = dict[str, str]
TWO_RESTAURANTS = (
    "SELECT DISTINCT ON (d.restaurant_id) d.id, d.name, d.restaurant_id FROM dishes d "
    "JOIN restaurants r ON r.id = d.restaurant_id WHERE r.is_open AND d.is_available "
    "AND r.city = 'Bengaluru' AND d.veg_type = 'veg' AND d.allergens = '{}' "
    "ORDER BY d.restaurant_id, d.id LIMIT 2"
)


async def rows(engine: AsyncEngine, sql: str) -> list[Any]:
    async with engine.connect() as conn:
        return list((await conn.execute(text(sql))).all())


async def replace(client: AsyncClient, h: H, dish_id: str) -> None:
    """Switch restaurants the way every client must: refused once, then yes."""
    r = await add(client, h, dish_id)
    assert r.status_code == 409 and code(r) == "CART_RESTAURANT_MISMATCH"
    r = await add(client, h, dish_id, replace_cart=True)
    assert r.status_code == 200, r.text


async def recent(client: AsyncClient, h: H) -> Any:
    r = await client.get("/api/cart/recent", headers=h)
    assert r.status_code == 200, r.text
    return r.json()["recent"]


async def restore(client: AsyncClient, h: H, key: str) -> Any:
    return await client.post("/api/cart/recent/restore", headers=h, json={"key": key})


def ids(cart: dict[str, Any]) -> dict[str, int]:
    return {i["dish_id"]: i["quantity"] for i in cart["items"]}


async def test_nothing_to_restore_for_a_new_user(client: AsyncClient) -> None:
    h = await user(client)
    assert await recent(client, h) is None
    r = await restore(client, h, "cart:anything")
    assert r.status_code == 404 and code(r) == "NOTHING_TO_RESTORE"


async def test_restore_the_replaced_cart_and_switch_back(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    a, b = await rows(seeded, TWO_RESTAURANTS)
    h = await user(client)
    assert (await add(client, h, a.id, quantity=2)).status_code == 200
    await replace(client, h, b.id)

    rec = await recent(client, h)
    assert rec["source"] == "replaced_cart" and rec["restaurant_id"] == a.restaurant_id
    assert [(i["dish_id"], i["quantity"], i["restorable"]) for i in rec["items"]] == [
        (a.id, 2, True)
    ]
    assert rec["restorable_count"] == 1 and rec["order_id"] is None

    out = (await restore(client, h, rec["key"])).json()
    assert ids(out["cart"]) == {a.id: 2} and out["restored"] == 1 and out["skipped"] == []
    assert out["saved_previous"] is True

    # The cart it replaced (b) is now the recent one: the same button switches back.
    rec = await recent(client, h)
    assert rec["source"] == "replaced_cart" and [i["dish_id"] for i in rec["items"]] == [b.id]
    out = (await restore(client, h, rec["key"])).json()
    assert ids(out["cart"]) == {b.id: 1}


async def test_a_later_order_is_the_recent_one(client: AsyncClient, seeded: AsyncEngine) -> None:
    a, b = await rows(seeded, TWO_RESTAURANTS)
    h = await user(client)
    assert (await add(client, h, a.id)).status_code == 200
    await replace(client, h, b.id)  # a is saved
    clock.advance(seconds=5)
    cnf = (await preview(client, h)).json()["confirmation_id"]
    order = (await place(client, h, cnf)).json()

    rec = await recent(client, h)
    assert rec["source"] == "order" and rec["order_id"] == order["order_id"]
    assert rec["order_status"] == "PLACED" and [i["dish_id"] for i in rec["items"]] == [b.id]

    out = (await restore(client, h, rec["key"])).json()
    assert ids(out["cart"]) == {b.id: 1} and out["saved_previous"] is False


async def test_restore_needs_the_key_that_was_shown(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    a, b = await rows(seeded, TWO_RESTAURANTS)
    h = await user(client)
    assert (await add(client, h, a.id)).status_code == 200
    await replace(client, h, b.id)
    shown = (await recent(client, h))["key"]

    clock.advance(seconds=5)
    await replace(client, h, a.id)  # the recent cart is now b, not what was shown
    r = await restore(client, h, shown)
    assert r.status_code == 409 and code(r) == "RECENT_CHANGED"
    assert ids((await client.get("/api/cart", headers=h)).json()) == {a.id: 1}


async def test_todays_profile_wins_over_the_recent_cart(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    dairy = (
        await rows(
            seeded,
            "SELECT d.id, d.restaurant_id FROM dishes d JOIN restaurants r "
            "ON r.id = d.restaurant_id WHERE r.is_open AND d.is_available AND r.city = 'Bengaluru' "
            "AND d.veg_type = 'veg' AND d.allergens = '{dairy}' AND EXISTS (SELECT 1 FROM dishes p "
            "WHERE p.restaurant_id = d.restaurant_id AND p.is_available AND p.veg_type = 'veg' "
            "AND p.allergens = '{}') ORDER BY d.id LIMIT 1",
        )
    )[0]
    rid = dairy.restaurant_id
    base = (
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
        "WHERE r.is_open AND d.is_available AND r.city = 'Bengaluru' AND d.veg_type = 'veg' "
        "AND d.allergens = '{}' AND d.restaurant_id OP '" + rid + "' ORDER BY d.id LIMIT 1"
    )
    plain = (await rows(seeded, base.replace("OP", "=")))[0]  # same restaurant, no allergens
    other = (await rows(seeded, base.replace("OP", "<>")))[0]
    h = await user(client)
    assert (await add(client, h, dairy.id)).status_code == 200
    assert (await add(client, h, plain.id)).status_code == 200
    await replace(client, h, other.id)

    r = await client.patch("/api/me", headers=h, json={"allergens": ["dairy"]})
    assert r.status_code == 200, r.text
    rec = await recent(client, h)
    by_id = {i["dish_id"]: i for i in rec["items"]}
    assert by_id[dairy.id]["restorable"] is False and by_id[dairy.id]["reason"]
    assert by_id[plain.id]["restorable"] is True and rec["restorable_count"] == 1

    out = (await restore(client, h, rec["key"])).json()
    assert ids(out["cart"]) == {plain.id: 1}
    assert [s["dish_id"] for s in out["skipped"]] == [dairy.id]


async def test_a_cleared_cart_can_be_restored(client: AsyncClient, seeded: AsyncEngine) -> None:
    a, _ = await rows(seeded, TWO_RESTAURANTS)
    h = await user(client)
    assert (await add(client, h, a.id, quantity=2)).status_code == 200
    cleared = await client.delete("/api/cart", headers=h)
    assert cleared.status_code == 200 and cleared.json()["items"] == []
    await client.delete("/api/cart", headers=h)  # clearing an empty cart loses nothing
    rec = await recent(client, h)
    assert ids((await restore(client, h, rec["key"])).json()["cart"]) == {a.id: 2}

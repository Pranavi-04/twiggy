"""Group orders: who may do what, whose diet counts, and what the host confirms."""

import asyncio
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from app.clock import clock
from tests.guardrails.conftest import edited, fetch, first
from tests.mcp_client import mcp_client

pytestmark = [pytest.mark.guardrail, pytest.mark.usefixtures("seeded")]


class Person:
    def __init__(self, client: AsyncClient, token: str, user_id: str) -> None:
        self.client, self.token, self.user_id = client, token, user_id
        self.h = {"Authorization": f"Bearer {token}"}

    async def req(self, method: str, path: str, body: Any = None) -> Response:
        return await self.client.request(method, f"/api{path}", headers=self.h, json=body)

    async def ok(self, method: str, path: str, body: Any = None) -> Any:
        r = await self.req(method, path, body)
        assert r.status_code in (200, 201), r.text
        return r.json()

    async def refused(self, code: str, method: str, path: str, body: Any = None) -> Any:
        r = await self.req(method, path, body)
        assert r.status_code >= 400, r.text
        err = r.json()["error"]
        assert err["code"] == code, err
        assert err["hint"], "every refusal says what to do next"
        return err

    async def put(self, code: str, dish: str, quantity: int = 1) -> Any:
        return await self.ok(
            "PUT", f"/groups/{code}/items", {"dish_id": dish, "quantity": quantity}
        )


async def person(client: AsyncClient, name: str = "", **profile: Any) -> Person:
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru"} | profile
    r = await client.post("/api/eval/token", json=body)
    assert r.status_code == 200, r.text
    p = Person(client, r.json()["token"], r.json()["user_id"])
    if name:
        await p.ok("PATCH", "/me", {"name": name})
    return p


async def dishes(engine: AsyncEngine) -> Any:
    """An open Bengaluru restaurant with a plain veg dish and a non-veg dish."""
    return await first(
        engine,
        "SELECT r.id AS rid, v.id AS veg, v.price_paise AS veg_price, n.id AS meat, "
        "n.price_paise AS meat_price, n.name AS meat_name FROM restaurants r "
        "JOIN dishes v ON v.restaurant_id = r.id AND v.veg_type = 'veg' AND v.allergens = '{}' "
        "AND v.is_available JOIN dishes n ON n.restaurant_id = r.id AND n.veg_type = 'nonveg' "
        "AND n.is_available WHERE r.city = 'Bengaluru' AND r.is_open "
        "AND v.price_paise + n.price_paise < 100000 ORDER BY r.id, v.id, n.id LIMIT 1",
    )


async def start(host: Person, d: Any, items: bool = True) -> str:
    body = {
        "restaurant_id": d.rid,
        "items": [{"dish_id": d.veg, "quantity": 1}] if items else [],
    }
    code: str = (await host.ok("POST", "/groups", body))["code"]
    return code


async def orders_of(engine: AsyncEngine, p: Person) -> list[Any]:
    return await fetch(engine, "SELECT * FROM orders WHERE user_id = :u", u=p.user_id)


async def test_a_veg_host_orders_a_friends_chicken(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    d = await dishes(seeded)
    host = await person(client, "Asha", diet="veg")
    friend = await person(client, "Ravi", city="Mumbai")
    await host.ok("POST", "/cart/items", {"dish_id": d.veg})
    code = await start(host, d)

    # The link alone shows who and where, not who ordered what.
    seen = await friend.ok("GET", f"/groups/{code}")
    assert (seen["host_name"], seen["joined"], seen["members"]) == ("Asha", False, [])
    await friend.ok("POST", f"/groups/{code}/join")
    # The host cannot add it for themselves; the friend can.
    await host.refused(
        "DIET_CONFLICT", "PUT", f"/groups/{code}/items", {"dish_id": d.meat, "quantity": 1}
    )
    out = await friend.put(code, d.meat, 2)
    assert [m["name"] for m in out["members"]] == ["Asha", "Ravi"]
    total = (d.veg_price + 2 * d.meat_price) // 100
    assert out["total"] == total
    assert d.meat not in str([m for m in out["members"] if m["is_host"]])

    pv = await host.ok("POST", f"/groups/{code}/preview")
    assert pv["total"] == total and len(pv["items"]) == 2
    order = await host.ok("POST", "/orders", {"confirmation_id": pv["confirmation_id"]})
    assert order["status"] == "PLACED" and order["total"] == total

    after = await friend.ok("GET", f"/groups/{code}")
    assert after["status"] == "ORDERED" and after["order"]["status"] == "PLACED"
    # The order is the host's alone, and the dish it started from left the host's cart.
    await friend.refused("ORDER_NOT_FOUND", "GET", f"/orders/{order['order_id']}")
    assert await orders_of(seeded, friend) == []
    assert (await host.ok("GET", "/cart"))["items"] == []


async def test_only_the_hosts_ordered_dishes_leave_their_cart(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    d = await dishes(seeded)
    host = await person(client, "Asha")
    friend = await person(client, "Ravi")
    await host.ok("POST", "/cart/items", {"dish_id": d.veg, "quantity": 3})
    await host.ok("POST", "/cart/items", {"dish_id": d.meat})
    await friend.ok("POST", "/cart/items", {"dish_id": d.veg})
    code = await start(host, d)  # the host's share is one veg dish
    await friend.ok("POST", f"/groups/{code}/join")
    await friend.put(code, d.meat, 1)
    pv = await host.ok("POST", f"/groups/{code}/preview")
    await host.ok("POST", "/orders", {"confirmation_id": pv["confirmation_id"]})
    cart = await host.ok("GET", "/cart")
    assert {i["dish_id"]: i["quantity"] for i in cart["items"]} == {d.veg: 2, d.meat: 1}
    assert (await friend.ok("GET", "/cart"))["item_count"] == 1, "a friend's cart is their own"


async def test_each_persons_allergens_count(client: AsyncClient, seeded: AsyncEngine) -> None:
    row = await first(
        seeded,
        "SELECT d.id, d.restaurant_id AS rid FROM dishes d "
        "JOIN restaurants r ON r.id = d.restaurant_id WHERE 'peanut' = ANY(d.allergens) "
        "AND d.is_available AND r.is_open AND r.city = 'Bengaluru' ORDER BY d.id LIMIT 1",
    )
    host = await person(client)
    friend = await person(client, allergens=["peanut"])
    group = await host.ok("POST", "/groups", {"restaurant_id": row.rid})
    code = group["code"]
    await friend.ok("POST", f"/groups/{code}/join")
    await friend.refused(
        "ALLERGEN_CONFLICT", "PUT", f"/groups/{code}/items", {"dish_id": row.id, "quantity": 1}
    )
    await host.put(code, row.id)


@pytest.mark.parametrize("when", ["before_preview", "after_preview"])
async def test_a_changed_profile_blocks_the_order_without_saying_why(
    client: AsyncClient, seeded: AsyncEngine, when: str
) -> None:
    d = await dishes(seeded)
    host, friend = await person(client, "Asha"), await person(client, "Priya")
    code = await start(host, d)
    await friend.ok("POST", f"/groups/{code}/join")
    await friend.put(code, d.meat)
    path, body = f"/groups/{code}/preview", None
    if when == "after_preview":
        pv = await host.ok("POST", path)
        path, body = "/orders", {"confirmation_id": pv["confirmation_id"]}
    await friend.ok("PATCH", "/me", {"diet": "veg"})
    err = await host.refused("GROUP_DISH_CONFLICT", "POST", path, body)
    assert f"Priya's {d.meat_name} needs changing." in err["message"]
    told = str(err).lower().replace(d.meat_name.lower(), "")
    assert not any(w in told for w in ("veg", "diet", "allerg"))
    assert await orders_of(seeded, host) == []


async def test_outsiders_and_members_cannot_do_the_hosts_job(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    d = await dishes(seeded)
    host, friend, outsider = [await person(client) for _ in range(3)]
    code = await start(host, d)
    await friend.ok("POST", f"/groups/{code}/join")
    item = {"dish_id": d.veg, "quantity": 1}

    await outsider.refused("GROUP_NOT_FOUND", "GET", "/groups/not-a-real-code")
    await outsider.refused("GROUP_NOT_JOINED", "PUT", f"/groups/{code}/items", item)
    members = (await host.ok("GET", f"/groups/{code}"))["members"]
    host_id = next(m["member_id"] for m in members if m["is_host"])
    friend_id = next(m["member_id"] for m in members if not m["is_host"])
    await outsider.refused("GROUP_NOT_JOINED", "DELETE", f"/groups/{code}/members/{friend_id}")
    for p in (friend, outsider):
        for action in ("preview", "reopen", "cancel"):
            await p.refused("GROUP_HOST_ONLY", "POST", f"/groups/{code}/{action}")
    await friend.refused("GROUP_HOST_ONLY", "DELETE", f"/groups/{code}/members/{host_id}")
    await host.refused("GROUP_HOST_CANNOT_LEAVE", "DELETE", f"/groups/{code}/members/{host_id}")

    # The host's confirmation id is useless to anyone else, over REST and MCP.
    pv = await host.ok("POST", f"/groups/{code}/preview")
    cnf = {"confirmation_id": pv["confirmation_id"]}
    await friend.refused("CONFIRMATION_INVALID", "POST", "/orders", cnf)
    async with mcp_client(friend.token) as mcp:
        r = await mcp.call_tool("place_order", cnf)
        assert r.is_error and "CONFIRMATION_INVALID" in str(r.content)
    assert (await client.get(f"/api/groups/{code}")).status_code == 401


async def test_a_member_changes_only_their_own_dishes(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    d = await dishes(seeded)
    host, friend = await person(client), await person(client)
    code = await start(host, d)
    await friend.ok("POST", f"/groups/{code}/join")
    await friend.put(code, d.veg, 3)
    out = await friend.put(code, d.veg, 0)  # removes theirs, not the host's
    mine, hosts = (next(m for m in out["members"] if m["is_you"] is you) for you in (True, False))
    assert mine["items"] == [] and hosts["items"][0]["quantity"] == 1
    other = await first(
        seeded,
        "SELECT id FROM dishes WHERE restaurant_id <> :r AND is_available ORDER BY id LIMIT 1",
        r=d.rid,
    )
    await friend.refused(
        "DISH_NOT_FOUND", "PUT", f"/groups/{code}/items", {"dish_id": other.id, "quantity": 1}
    )
    bad = await friend.req("PUT", f"/groups/{code}/items", {"dish_id": d.veg, "quantity": 11})
    assert bad.status_code == 422


async def test_the_host_confirms_exactly_what_was_shown(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    d = await dishes(seeded)
    host, friend, late = [await person(client) for _ in range(3)]
    code = await start(host, d)
    await friend.ok("POST", f"/groups/{code}/join")
    old = await host.ok("POST", f"/groups/{code}/preview")
    # Locked: nobody can slip a dish in, or join.
    item = {"dish_id": d.meat, "quantity": 1}
    await friend.refused("GROUP_LOCKED", "PUT", f"/groups/{code}/items", item)
    await late.refused("GROUP_LOCKED", "POST", f"/groups/{code}/join")

    await host.ok("POST", f"/groups/{code}/reopen")
    cnf = {"confirmation_id": old["confirmation_id"]}
    await host.refused("CART_CHANGED", "POST", "/orders", cnf)
    await friend.ok("PUT", f"/groups/{code}/items", item)
    new = await host.ok("POST", f"/groups/{code}/preview")
    await host.refused("CART_CHANGED", "POST", "/orders", cnf)  # locked again, still the old id

    results = await asyncio.gather(
        *(host.req("POST", "/orders", {"confirmation_id": new["confirmation_id"]}) for _ in "123")
    )
    assert sorted(r.status_code for r in results) == [201, 409, 409]
    assert len(await orders_of(seeded, host)) == 1
    await host.refused("GROUP_CLOSED", "POST", f"/groups/{code}/preview")
    await host.refused("GROUP_CLOSED", "POST", f"/groups/{code}/cancel")


async def test_a_price_change_after_the_preview_is_refused(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    d = await dishes(seeded)
    host = await person(client)
    code = await start(host, d)
    pv = await host.ok("POST", f"/groups/{code}/preview")
    async with edited(
        seeded,
        "UPDATE dishes SET price_paise = price_paise + 100 WHERE id = :id",
        "UPDATE dishes SET price_paise = price_paise - 100 WHERE id = :id",
        id=d.veg,
    ):
        await host.refused(
            "PRICE_CHANGED", "POST", "/orders", {"confirmation_id": pv["confirmation_id"]}
        )


async def test_above_2000_and_over_budget_ask_the_host_again(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    d = await dishes(seeded)
    host, friend = await person(client, budget=100), await person(client)
    code = await start(host, d, items=False)
    await friend.ok("POST", f"/groups/{code}/join")
    await host.put(code, d.meat, 10)
    out = await friend.put(code, d.meat, 10)  # 20 of one dish: the limit is per person
    assert out["total"] > 2000
    pv = await host.ok("POST", f"/groups/{code}/preview")
    assert pv["requires_high_value_ack"] and pv["over_budget"]
    body = {
        "confirmation_id": pv["confirmation_id"],
        "high_value_ack": True,
        "over_budget_ack": True,
    }
    await host.refused("HIGH_VALUE_ACK_REQUIRED", "POST", "/orders", body)
    await host.refused("OVER_BUDGET_ACK_REQUIRED", "POST", "/orders", body)
    assert (await host.ok("POST", "/orders", body))["items"][0]["quantity"] == 20


async def test_removed_and_leaving_members(client: AsyncClient, seeded: AsyncEngine) -> None:
    d = await dishes(seeded)
    host, friend = await person(client), await person(client)
    code = await start(host, d)

    async def friend_id() -> str:
        out = await friend.ok("POST", f"/groups/{code}/join")
        return str(next(m["member_id"] for m in out["members"] if m["is_you"]))

    out = await friend.ok("DELETE", f"/groups/{code}/members/{await friend_id()}")
    assert not out["joined"]
    member = await friend_id()  # left by choice: may come back
    await friend.put(code, d.meat)
    out = await host.ok("DELETE", f"/groups/{code}/members/{member}")
    assert len(out["members"]) == 1 and out["item_count"] == 1
    await friend.refused("GROUP_REMOVED", "POST", f"/groups/{code}/join")
    assert (await friend.ok("GET", f"/groups/{code}"))["members"] == []


async def test_expired_cancelled_and_empty_groups(client: AsyncClient, seeded: AsyncEngine) -> None:
    d = await dishes(seeded)
    host, friend = await person(client), await person(client)
    empty = await start(host, d, items=False)
    await host.refused("CART_EMPTY", "POST", f"/groups/{empty}/preview")
    await host.ok("POST", f"/groups/{empty}/cancel")
    await friend.refused("GROUP_CLOSED", "POST", f"/groups/{empty}/join")

    code = await start(host, d)
    clock.advance(minutes=121)
    assert (await friend.ok("GET", f"/groups/{code}"))["status"] == "EXPIRED"
    await friend.refused("GROUP_CLOSED", "POST", f"/groups/{code}/join")
    await host.refused("GROUP_CLOSED", "POST", f"/groups/{code}/preview")


async def test_group_orders_are_not_the_hosts_usual(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    d = await dishes(seeded)
    host = await person(client)
    code = await start(host, d)
    pv = await host.ok("POST", f"/groups/{code}/preview")
    order = await host.ok("POST", "/orders", {"confirmation_id": pv["confirmation_id"]})
    oid = order["order_id"]
    async with edited(
        seeded,
        "UPDATE orders SET status = 'DELIVERED', next_step_at = NULL WHERE id = :id",
        "SELECT 1",
        id=oid,
    ):
        assert (await host.ok("GET", "/orders/usuals"))["usuals"] == []
        assert (await host.ok("GET", "/cart/recent"))["recent"] is None

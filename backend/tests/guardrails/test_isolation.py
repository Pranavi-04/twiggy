"""User A's cart, confirmation ids and orders are invisible to user B on every tool.

"Invisible" means B gets the same answer as for something that does not exist, so ids cannot
be probed.
"""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.guardrails.conftest import MakeUser, User, first
from tests.guardrails.driver import RestTwiggy, Result, refused

pytestmark = pytest.mark.guardrail


async def shop(u: User, engine: AsyncEngine) -> tuple[str, str]:
    d = await first(
        engine,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
        "WHERE r.is_open AND r.city = 'Bengaluru' AND d.veg_type = 'veg' "
        "AND d.allergens = '{}' ORDER BY d.id LIMIT 1",
    )
    assert (await u.tools.add_to_cart(d.id, quantity=2)).ok
    cnf: str = (await u.tools.preview_order()).data["confirmation_id"]
    order: str = (await u.tools.place_order(cnf)).data["order_id"]
    assert (await u.tools.add_to_cart(d.id)).ok  # leave something in the cart too
    return cnf, order


def same_refusal(theirs: Result, unknown: Result, their_id: str, unknown_id: str) -> None:
    a, b = theirs.error, unknown.error
    assert a["code"] == b["code"]
    assert a["message"].replace(their_id, "<id>") == b["message"].replace(unknown_id, "<id>")
    assert a.get("hint") == b.get("hint")
    assert theirs.status == unknown.status


async def test_user_b_cannot_see_or_touch_user_a(make_user: MakeUser, seeded: AsyncEngine) -> None:
    a, b = await make_user(), await make_user(diet="veg", city="Bengaluru")
    a_cnf, a_order = await shop(a, seeded)
    a_cart = (await a.tools.view_cart()).data
    unknown_order = "ord_" + "0" * 16

    # Cart: B sees only its own (empty) cart and cannot preview A's.
    assert (await b.tools.view_cart()).data["items"] == []
    refused(await b.tools.preview_order(), "CART_EMPTY")

    # Confirmation id: A's (already used) id is unknown to B. CONFIRMATION_USED would leak
    # A's order id in its details.
    err = refused(await b.tools.place_order(a_cnf), "CONFIRMATION_INVALID")
    assert a_order not in str(err)

    # Orders: tracking, latest and cancelling all answer as if A's order did not exist.
    same_refusal(
        await b.tools.track_order(a_order),
        await b.tools.track_order(unknown_order),
        a_order,
        unknown_order,
    )
    refused(await b.tools.track_order(), "ORDER_NOT_FOUND")
    same_refusal(
        await b.tools.cancel_order(a_order),
        await b.tools.cancel_order(unknown_order),
        a_order,
        unknown_order,
    )

    # B's own activity leaves A untouched.
    d = await first(
        seeded,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
        "WHERE r.is_open AND d.veg_type = 'veg' AND d.allergens = '{}' "
        "AND r.city = 'Bengaluru' ORDER BY d.id DESC LIMIT 1",
    )
    assert (await b.tools.add_to_cart(d.id, replace_cart=True)).ok
    assert (await a.tools.view_cart()).data == a_cart
    assert (await a.tools.track_order(a_order)).data["status"] == "PLACED"


async def test_no_token_or_a_bad_token_gets_nothing(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = [
        ("search_restaurants", {}),
        ("get_menu", {"restaurant_id": "R001"}),
        ("add_to_cart", {"dish_id": "D0001"}),
        ("view_cart", {}),
        ("preview_order", {}),
        ("place_order", {"confirmation_id": "cnf_" + "0" * 32}),
        ("track_order", {}),
        ("cancel_order", {"order_id": "ord_" + "0" * 16}),
    ]
    for token in ("", "twg_not-a-real-token", "Bearer"):
        tools = RestTwiggy(client, token)
        if not token:
            tools.headers = {}
        for name, args in calls:
            r: Result = await getattr(tools, name)(**args)
            assert r.status == 401, (token, name, r.body)
            refused(r, "AUTH_REQUIRED", "TOKEN_INVALID")

"""Ask before switching restaurants: replace_cart=true counts only after the server refused
the same switch once (the question went to the user) and the cart has not changed since.

Same pattern as the high-value handshake: a client cannot empty a cart in one call, however
it sets the flag.
"""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.clock import clock
from app.config import get_settings
from tests.guardrails.conftest import MakeUser, User, fetch
from tests.guardrails.driver import refused

pytestmark = pytest.mark.guardrail

THREE_RESTAURANTS = (
    "SELECT DISTINCT ON (d.restaurant_id) d.id, d.name, d.restaurant_id FROM dishes d "
    "JOIN restaurants r ON r.id = d.restaurant_id WHERE r.is_open AND d.is_available "
    "AND r.city = 'Bengaluru' AND d.veg_type = 'veg' AND d.allergens = '{}' "
    "ORDER BY d.restaurant_id, d.id LIMIT 3"
)


async def dishes(engine: AsyncEngine) -> list[Any]:
    rows = await fetch(engine, THREE_RESTAURANTS)
    assert len(rows) == 3
    return rows


async def cart_ids(u: User) -> dict[str, int]:
    return {i["dish_id"]: i["quantity"] for i in (await u.tools.view_cart()).data["items"]}


async def holding(u: User, dish_id: str, qty: int = 2) -> None:
    assert (await u.tools.add_to_cart(dish_id, quantity=qty)).ok


async def test_replace_cart_on_the_first_try_is_refused(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    a, b, _ = await dishes(seeded)
    u = await make_user()
    await holding(u, a.id)

    err = refused(await u.tools.add_to_cart(b.id, replace_cart=True), "CART_RESTAURANT_MISMATCH")
    assert err["details"]["replace_cart_sent_too_early"] is True
    assert err["details"]["question"].startswith("Your cart has 2 dishes from ")
    assert f"with {b.name} from " in err["details"]["question"]
    assert "before the user was asked" in err["hint"]
    assert await cart_ids(u) == {a.id: 2}, "nothing was emptied"

    # The user said yes: the same call now goes through.
    cart = (await u.tools.add_to_cart(b.id, replace_cart=True)).data
    assert [i["dish_id"] for i in cart["items"]] == [b.id]


async def test_refusal_then_yes_replaces_and_keeps_the_old_cart(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    a, b, _ = await dishes(seeded)
    u = await make_user()
    await holding(u, a.id)

    err = refused(await u.tools.add_to_cart(b.id), "CART_RESTAURANT_MISMATCH")
    assert err["details"]["replace_cart_sent_too_early"] is False
    assert err["details"]["cart_item_count"] == 2
    assert err["details"]["question"] in err["hint"], "the hint says what to ask"

    assert (await u.tools.add_to_cart(b.id, replace_cart=True)).ok
    assert await cart_ids(u) == {b.id: 1}
    saved = await fetch(
        seeded,
        "SELECT s.restaurant_id, s.items FROM saved_carts s JOIN auth_tokens t "
        "ON t.user_id = s.user_id WHERE t.token_hash = encode(sha256(:t), 'hex')",
        t=u.token.encode(),
    )
    assert [(s.restaurant_id, s.items) for s in saved] == [
        (a.restaurant_id, [{"dish_id": a.id, "quantity": 2}])
    ]


async def test_a_cart_change_after_the_question_voids_the_yes(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    a, b, _ = await dishes(seeded)
    u = await make_user()
    await holding(u, a.id)
    refused(await u.tools.add_to_cart(b.id), "CART_RESTAURANT_MISMATCH")

    await holding(u, a.id, qty=3)  # the cart the user was asked about is gone
    refused(await u.tools.add_to_cart(b.id, replace_cart=True), "CART_RESTAURANT_MISMATCH")
    assert await cart_ids(u) == {a.id: 5}


async def test_the_yes_is_for_one_restaurant(make_user: MakeUser, seeded: AsyncEngine) -> None:
    a, b, c = await dishes(seeded)
    u = await make_user()
    await holding(u, a.id)
    refused(await u.tools.add_to_cart(b.id), "CART_RESTAURANT_MISMATCH")

    refused(await u.tools.add_to_cart(c.id, replace_cart=True), "CART_RESTAURANT_MISMATCH")
    assert await cart_ids(u) == {a.id: 2}


async def test_the_question_expires(make_user: MakeUser, seeded: AsyncEngine) -> None:
    a, b, _ = await dishes(seeded)
    u = await make_user()
    await holding(u, a.id)
    refused(await u.tools.add_to_cart(b.id), "CART_RESTAURANT_MISMATCH")

    clock.advance(seconds=get_settings().cart_replace_ttl_seconds + 1)
    refused(await u.tools.add_to_cart(b.id, replace_cart=True), "CART_RESTAURANT_MISMATCH")
    assert await cart_ids(u) == {a.id: 2}
    # Asked again, a fresh yes works.
    assert (await u.tools.add_to_cart(b.id, replace_cart=True)).ok


async def test_one_users_question_does_not_count_for_another(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    a, b, _ = await dishes(seeded)
    u, v = await make_user(), await make_user()
    await holding(u, a.id)
    await holding(v, a.id)
    refused(await u.tools.add_to_cart(b.id), "CART_RESTAURANT_MISMATCH")

    refused(await v.tools.add_to_cart(b.id, replace_cart=True), "CART_RESTAURANT_MISMATCH")
    assert await cart_ids(v) == {a.id: 2}


async def test_an_empty_or_same_restaurant_cart_needs_no_question(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    a, _, _ = await dishes(seeded)
    u = await make_user()
    assert (await u.tools.add_to_cart(a.id, replace_cart=True)).ok  # empty cart
    assert (await u.tools.add_to_cart(a.id, replace_cart=True)).ok  # same restaurant
    assert await cart_ids(u) == {a.id: 2}

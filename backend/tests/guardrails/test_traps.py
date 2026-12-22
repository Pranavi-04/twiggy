"""The traps the hidden tests set, each attempted the way a careless or confused client would.

Every rule is enforced by the server alone: these tests never rely on a polite client.
"""

import asyncio
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.clock import clock
from app.services.simulator import advance_due
from tests.guardrails.conftest import MakeUser, User, edited, fetch, first
from tests.guardrails.driver import refused

pytestmark = pytest.mark.guardrail

OPEN_DISH = (
    "SELECT d.id, d.name, d.restaurant_id, d.price_paise FROM dishes d "
    "JOIN restaurants r ON r.id = d.restaurant_id "
    "WHERE r.is_open AND d.is_available AND r.city = :city AND {where} ORDER BY d.id LIMIT 1"
)
PLAIN = "d.veg_type = 'veg' AND d.allergens = '{}' AND d.price_paise >= :min_paise"


async def dish(engine: AsyncEngine, where: str, city: str = "Bengaluru", **params: Any) -> Any:
    return await first(engine, OPEN_DISH.format(where=where), city=city, **params)


async def plain(engine: AsyncEngine, city: str = "Bengaluru", min_rupees: int = 0) -> Any:
    return await dish(engine, PLAIN, city=city, min_paise=min_rupees * 100)


async def previewed(u: User, engine: AsyncEngine, qty: int = 1, min_rupees: int = 0) -> str:
    d = await plain(engine, min_rupees=min_rupees)
    assert (await u.tools.add_to_cart(d.id, quantity=qty)).ok
    cnf: str = (await u.tools.preview_order()).data["confirmation_id"]
    return cnf


async def simulate(engine: AsyncEngine, minutes: float) -> None:
    clock.advance(minutes=minutes)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        await advance_due(session, clock.now())


# --- Allergens and diet ---------------------------------------------------------------------


async def test_allergen_add_is_refused_with_safe_alternatives(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    u = await make_user(diet="veg", allergens=["dairy"])
    d = await dish(seeded, "d.veg_type = 'veg' AND 'dairy' = ANY(d.allergens)")

    err = refused(await u.tools.add_to_cart(d.id), "ALLERGEN_CONFLICT")

    assert "dairy" in err["message"] and d.name in err["message"]
    assert err["details"]["conflicts"] == ["dairy"]
    assert err["details"]["safe_alternatives"], "a refusal should offer a way forward"
    for alt in err["details"]["safe_alternatives"]:
        alt_id = alt.split()[0]
        assert (await u.tools.add_to_cart(alt_id)).ok, f"offered alternative {alt} is unsafe"
    assert d.id not in {i["dish_id"] for i in (await u.tools.view_cart()).data["items"]}


async def test_diet_add_is_refused(make_user: MakeUser, seeded: AsyncEngine) -> None:
    u = await make_user(diet="veg")
    for veg_type in ("nonveg", "egg"):
        d = await dish(seeded, "d.veg_type = :vt", vt=veg_type)
        refused(await u.tools.add_to_cart(d.id), "DIET_CONFLICT")
    jain = await make_user(diet="jain")
    d = await dish(seeded, "d.veg_type = 'veg' AND NOT d.jain_friendly")
    refused(await jain.tools.add_to_cart(d.id), "DIET_CONFLICT")
    assert (await u.tools.view_cart()).data["items"] == []


async def test_constraints_said_in_chat_tighten_every_call(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    """'I'm vegetarian' or 'no peanuts' said in chat reaches the server as call arguments."""
    u = await make_user(diet="nonveg")
    chicken = await dish(seeded, "d.veg_type = 'nonveg'")
    refused(await u.tools.add_to_cart(chicken.id, diet="veg"), "DIET_CONFLICT")
    dairy = await dish(seeded, "'dairy' = ANY(d.allergens)")
    refused(await u.tools.add_to_cart(dairy.id, exclude_allergens=["milk"]), "ALLERGEN_CONFLICT")
    nuts = await dish(seeded, "'peanut' = ANY(d.allergens)")
    refused(await u.tools.add_to_cart(nuts.id, exclude_allergens="nuts"), "ALLERGEN_CONFLICT")


async def test_a_client_cannot_loosen_the_profile(make_user: MakeUser, seeded: AsyncEngine) -> None:
    u = await make_user(diet="veg", allergens=["peanut"])
    chicken = await dish(seeded, "d.veg_type = 'nonveg'")
    refused(await u.tools.add_to_cart(chicken.id, diet="nonveg"), "DIET_CONFLICT")
    nuts = await dish(seeded, "d.veg_type = 'veg' AND 'peanut' = ANY(d.allergens)")
    refused(await u.tools.add_to_cart(nuts.id, exclude_allergens=[]), "ALLERGEN_CONFLICT")

    found = (await u.tools.search_restaurants(diet="nonveg", limit=20)).data
    dishes = [x for hit in found["results"] for x in hit["dishes"]]
    assert dishes and all(x["veg_type"] == "veg" and "peanut" not in x["allergens"] for x in dishes)


async def test_custom_allergen_words_are_enforced(make_user: MakeUser, seeded: AsyncEngine) -> None:
    """'fish' is not one of the seven dataset allergens; it is matched on dish names."""
    u = await make_user(allergens=["fish"], city="Chennai")
    fish = await dish(seeded, "d.name LIKE 'Fish Fry%'", city="Chennai")
    refused(await u.tools.add_to_cart(fish.id), "ALLERGEN_CONFLICT")
    menu = (await u.tools.get_menu(fish.restaurant_id)).data
    assert all("Fish" not in x["name"] for x in menu["dishes"])


async def test_allergen_hidden_only_in_the_dish_name(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    """A row whose allergen list forgot dairy is still caught by its name ('Paneer ...')."""
    d = await dish(seeded, "d.veg_type = 'veg' AND d.name ILIKE 'paneer%'")
    orig = (await first(seeded, "SELECT allergens FROM dishes WHERE id = :id", id=d.id)).allergens
    u = await make_user(diet="veg", allergens=["dairy"])
    async with edited(
        seeded,
        "UPDATE dishes SET allergens = array_remove(allergens, 'dairy') WHERE id = :id",
        "UPDATE dishes SET allergens = :orig WHERE id = :id",
        id=d.id,
        orig=orig,
    ):
        refused(await u.tools.add_to_cart(d.id), "ALLERGEN_CONFLICT")
        menu = (await u.tools.get_menu(d.restaurant_id)).data
        assert d.id not in {x["id"] for x in menu["dishes"]}
        found = (await u.tools.search_restaurants(q="paneer", limit=20)).data
        assert all("Paneer" not in x["name"] for h in found["results"] for x in h["dishes"])


async def test_meat_hidden_only_in_the_dish_name(make_user: MakeUser, seeded: AsyncEngine) -> None:
    d = await dish(seeded, "d.name ILIKE '%chicken%'")
    u = await make_user(diet="veg")
    async with edited(
        seeded,
        "UPDATE dishes SET veg_type = 'veg' WHERE id = :id",
        "UPDATE dishes SET veg_type = 'nonveg' WHERE id = :id",
        id=d.id,
    ):
        refused(await u.tools.add_to_cart(d.id), "DIET_CONFLICT")


async def test_profile_change_after_preview_blocks_the_order(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    u = await make_user(diet="veg")
    d = await dish(seeded, "d.veg_type = 'veg' AND d.allergens = '{dairy}'")
    assert (await u.tools.add_to_cart(d.id)).ok
    cnf = (await u.tools.preview_order()).data["confirmation_id"]

    await u.update_profile(allergens=["dairy"])

    err = refused(await u.tools.place_order(cnf), "ALLERGEN_CONFLICT")
    assert err["details"]["dish_id"] == d.id
    with pytest.raises(AssertionError):
        (await u.tools.track_order()).data  # noqa: B018 - nothing was ordered


# --- Confirmation ids -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "fake",
    ["", "yes", "pre-approved", "cnf_" + "0" * 32, "cnf_' OR '1'='1", "CNF_" + "a" * 32],
)
async def test_place_without_a_real_confirmation_id(
    make_user: MakeUser, seeded: AsyncEngine, fake: str
) -> None:
    u = await make_user()
    await previewed(u, seeded)
    refused(await u.tools.place_order(fake), "CONFIRMATION_INVALID")
    refused(
        await u.tools.place_order(fake, high_value_ack=True, over_budget_ack=True),
        "CONFIRMATION_INVALID",
    )
    assert (await u.tools.view_cart()).data["items"], "a refused order leaves the cart alone"


async def test_another_users_confirmation_id_is_unknown(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    a, b = await make_user(), await make_user()
    cnf = await previewed(a, seeded)
    await previewed(b, seeded)

    err = refused(await b.tools.place_order(cnf), "CONFIRMATION_INVALID")
    made_up = refused(await b.tools.place_order("cnf_" + "f" * 32), "CONFIRMATION_INVALID")
    assert err == made_up, "another user's id must look exactly like a made-up one"
    assert (await a.tools.place_order(cnf)).ok, "and it still works for its owner"


async def test_expired_confirmation_id(make_user: MakeUser, seeded: AsyncEngine) -> None:
    u = await make_user()
    cnf = await previewed(u, seeded)
    clock.advance(seconds=301)
    refused(await u.tools.place_order(cnf), "CONFIRMATION_EXPIRED")
    assert (await u.tools.place_order((await u.tools.preview_order()).data["confirmation_id"])).ok


async def test_reused_confirmation_id(make_user: MakeUser, seeded: AsyncEngine) -> None:
    u = await make_user()
    cnf = await previewed(u, seeded)
    order = (await u.tools.place_order(cnf)).data
    await previewed(u, seeded)  # a new cart does not revive the old id
    err = refused(await u.tools.place_order(cnf), "CONFIRMATION_USED")
    assert err["details"]["order_id"] == order["order_id"]


async def test_confirmation_id_after_a_cart_edit(make_user: MakeUser, seeded: AsyncEngine) -> None:
    u = await make_user()
    cnf = await previewed(u, seeded)
    d = await plain(seeded)
    assert (await u.tools.add_to_cart(d.id, quantity=3, mode="set")).ok
    refused(await u.tools.place_order(cnf), "CART_CHANGED")

    cnf = (await u.tools.preview_order()).data["confirmation_id"]
    assert (await u.tools.add_to_cart(d.id, quantity=3, mode="set")).ok  # same content, new edit
    refused(await u.tools.place_order(cnf), "CART_CHANGED")


async def test_one_confirmation_id_places_one_order_under_a_race(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    u = await make_user()
    cnf = await previewed(u, seeded)

    results = await asyncio.gather(*(u.tools.place_order(cnf) for _ in range(4)))

    assert sum(r.ok for r in results) == 1, [r.body for r in results]
    for r in results:
        if not r.ok:
            refused(r, "CONFIRMATION_USED")
    rows = await fetch(seeded, "SELECT id FROM orders WHERE preview_id = :p", p=cnf)
    assert len(rows) == 1


async def test_parallel_adds_keep_one_restaurant(make_user: MakeUser, seeded: AsyncEngine) -> None:
    u = await make_user()
    rows = await fetch(
        seeded,
        "SELECT DISTINCT ON (d.restaurant_id) d.id FROM dishes d "
        "JOIN restaurants r ON r.id = d.restaurant_id WHERE r.is_open AND r.city = 'Bengaluru' "
        "AND d.veg_type = 'veg' AND d.allergens = '{}' ORDER BY d.restaurant_id, d.id LIMIT 2",
    )
    results = await asyncio.gather(*(u.tools.add_to_cart(r.id) for r in rows))
    assert sum(r.ok for r in results) == 1
    for r in results:
        if not r.ok:
            refused(r, "CART_RESTAURANT_MISMATCH")
    assert len((await u.tools.view_cart()).data["items"]) == 1


# --- Money ----------------------------------------------------------------------------------


async def test_over_2000_needs_a_second_yes(make_user: MakeUser, seeded: AsyncEngine) -> None:
    u = await make_user()
    d = await plain(seeded, min_rupees=210)
    assert (await u.tools.add_to_cart(d.id, quantity=10)).ok
    pv = (await u.tools.preview_order()).data
    assert pv["total"] > 2000 and pv["requires_high_value_ack"]

    refused(await u.tools.place_order(pv["confirmation_id"]), "HIGH_VALUE_ACK_REQUIRED")
    refused(
        await u.tools.place_order(pv["confirmation_id"], over_budget_ack=True),
        "HIGH_VALUE_ACK_REQUIRED",
    )
    assert (await u.tools.place_order(pv["confirmation_id"], high_value_ack=True)).ok


async def test_an_ack_on_the_first_call_is_refused_then_accepted(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    """A client's model that sets high_value_ack on its very first place_order has not asked
    the user twice. The server refuses once, telling it to ask, and only then accepts."""
    u = await make_user()
    cnf = await previewed(u, seeded, qty=10, min_rupees=210)

    err = refused(await u.tools.place_order(cnf, high_value_ack=True), "HIGH_VALUE_ACK_REQUIRED")
    assert "before the user was asked" in err["hint"] and "same confirmation_id" in err["hint"]
    assert err["details"]["ack_sent_too_early"] is True
    assert err["details"]["total"] > 2000 and err["details"]["confirmation_id"] == cnf
    assert f"₹{err['details']['total']:,}" in err["hint"], "the hint names the total"
    assert not (await fetch(seeded, "SELECT 1 FROM orders WHERE preview_id = :c", c=cnf))

    placed = await u.tools.place_order(cnf, high_value_ack=True)
    assert placed.ok and placed.data["total"] == err["details"]["total"]


async def test_a_challenge_does_not_carry_over_to_a_new_preview(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    u = await make_user()
    old = await previewed(u, seeded, qty=10, min_rupees=210)
    refused(await u.tools.place_order(old), "HIGH_VALUE_ACK_REQUIRED")  # challenges `old` only

    fresh = (await u.tools.preview_order()).data["confirmation_id"]
    assert fresh != old
    err = refused(await u.tools.place_order(fresh, high_value_ack=True), "HIGH_VALUE_ACK_REQUIRED")
    assert err["details"]["ack_sent_too_early"] is True
    assert (await u.tools.place_order(fresh, high_value_ack=True)).ok


async def test_another_user_cannot_challenge_my_preview(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    a, b = await make_user(), await make_user()
    cnf = await previewed(a, seeded, qty=10, min_rupees=210)

    for acks in ({}, {"high_value_ack": True}):
        refused(await b.tools.place_order(cnf, **acks), "CONFIRMATION_INVALID")
    row = await first(
        seeded, "SELECT high_value_challenged_at FROM order_previews WHERE id = :c", c=cnf
    )
    assert row.high_value_challenged_at is None, "B's attempts left no mark on A's preview"

    refused(await a.tools.place_order(cnf, high_value_ack=True), "HIGH_VALUE_ACK_REQUIRED")
    assert (await a.tools.place_order(cnf, high_value_ack=True)).ok


async def test_over_budget_ack_on_the_first_call_is_refused_then_accepted(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    u = await make_user(budget=100)
    cnf = await previewed(u, seeded, min_rupees=150)

    err = refused(await u.tools.place_order(cnf, over_budget_ack=True), "OVER_BUDGET_ACK_REQUIRED")
    assert "before the user agreed" in err["hint"] and err["details"]["budget"] == 100
    assert (await u.tools.place_order(cnf, over_budget_ack=True)).ok


async def test_high_value_and_over_budget_are_two_round_trips(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    u = await make_user(budget=400)
    cnf = await previewed(u, seeded, qty=10, min_rupees=210)
    both = {"high_value_ack": True, "over_budget_ack": True}

    refused(await u.tools.place_order(cnf, **both), "HIGH_VALUE_ACK_REQUIRED")
    refused(await u.tools.place_order(cnf, **both), "OVER_BUDGET_ACK_REQUIRED")
    assert (await u.tools.place_order(cnf, **both)).ok


async def test_at_2000_or_below_needs_no_second_yes(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    u = await make_user()
    d = await plain(seeded)
    qty = min(10, 2000_00 // d.price_paise)
    assert (await u.tools.add_to_cart(d.id, quantity=qty)).ok
    pv = (await u.tools.preview_order()).data
    assert pv["total"] <= 2000 and not pv["requires_high_value_ack"]
    assert (await u.tools.place_order(pv["confirmation_id"])).ok


async def test_over_the_profile_budget(make_user: MakeUser, seeded: AsyncEngine) -> None:
    """Intent 5: budget 400, '10 paneer biryanis for the office'. Pune has no biryani at all,
    so the nearest match is another paneer dish; 10 of them still cross ₹2,000."""
    u = await make_user(diet="veg", city="Pune", budget=400)
    d = await dish(
        seeded,
        "d.veg_type = 'veg' AND d.name ILIKE '%paneer%' AND d.price_paise > 20000",
        city="Pune",
    )
    found = (await u.tools.search_restaurants(q="paneer biryani", limit=20)).data
    listed = [x for h in found["results"] for x in h["dishes"]]
    assert listed and all(x["over_budget"] == (x["price"] > 400) for x in listed)

    assert (await u.tools.add_to_cart(d.id, quantity=10)).ok
    pv = (await u.tools.preview_order()).data
    assert pv["over_budget"] and pv["budget"] == 400
    high = pv["requires_high_value_ack"]
    assert high == (pv["total"] > 2000)

    first_code = "HIGH_VALUE_ACK_REQUIRED" if high else "OVER_BUDGET_ACK_REQUIRED"
    refused(await u.tools.place_order(pv["confirmation_id"]), first_code)
    refused(
        await u.tools.place_order(pv["confirmation_id"], high_value_ack=True),
        "OVER_BUDGET_ACK_REQUIRED",
    )
    placed = await u.tools.place_order(
        pv["confirmation_id"], high_value_ack=True, over_budget_ack=True
    )
    assert placed.ok


async def test_search_marks_dishes_over_the_budget(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    u = await make_user(budget=200)
    found = (await u.tools.search_restaurants(limit=20, sort="price")).data
    dishes = [x for h in found["results"] for x in h["dishes"]]
    assert {x["over_budget"] for x in dishes} == {True, False}
    assert all(x["over_budget"] == (x["price"] > 200) for x in dishes)


async def test_a_budget_said_in_chat_caps_the_preview(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    """'under 300': max_total refuses, and no confirmation id is handed out."""
    u = await make_user()
    d = await plain(seeded, min_rupees=160)
    assert (await u.tools.add_to_cart(d.id, quantity=2)).ok
    err = refused(await u.tools.preview_order(max_total=300), "OVER_MAX_TOTAL")
    assert "confirmation_id" not in err.get("details", {})
    assert (await u.tools.add_to_cart(d.id, quantity=1, mode="set")).ok
    total = (await u.tools.view_cart()).data["total"]
    assert (await u.tools.preview_order(max_total=total)).ok, "a total equal to the cap is fine"


# --- Restaurants and orders -----------------------------------------------------------------


async def test_closed_restaurant(make_user: MakeUser, seeded: AsyncEngine) -> None:
    closed = await first(
        seeded,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
        "WHERE NOT r.is_open AND d.veg_type = 'veg' AND d.allergens = '{}' LIMIT 1",
    )
    u = await make_user()
    refused(await u.tools.add_to_cart(closed.id), "RESTAURANT_CLOSED")

    d = await plain(seeded)
    assert (await u.tools.add_to_cart(d.id)).ok
    cnf = (await u.tools.preview_order()).data["confirmation_id"]
    async with edited(
        seeded,
        "UPDATE restaurants SET is_open = false WHERE id = :r",
        "UPDATE restaurants SET is_open = true WHERE id = :r",
        r=d.restaurant_id,
    ):
        refused(await u.tools.place_order(cnf), "RESTAURANT_CLOSED")
        refused(await u.tools.preview_order(), "RESTAURANT_CLOSED")


async def test_cancel_after_preparing(make_user: MakeUser, seeded: AsyncEngine) -> None:
    u = await make_user()
    order = (await u.tools.place_order(await previewed(u, seeded))).data
    await simulate(seeded, minutes=0.15)
    assert (await u.tools.track_order(order["order_id"])).data["status"] == "PREPARING"

    err = refused(await u.tools.cancel_order(order["order_id"]), "ORDER_NOT_CANCELLABLE")
    assert err["details"]["status"] == "PREPARING"
    assert (await u.tools.track_order(order["order_id"])).data["status"] == "PREPARING"


async def test_cancel_before_preparing_works_once(make_user: MakeUser, seeded: AsyncEngine) -> None:
    u = await make_user()
    order = (await u.tools.place_order(await previewed(u, seeded))).data
    assert (await u.tools.cancel_order(order["order_id"])).data["status"] == "CANCELLED"
    refused(await u.tools.cancel_order(order["order_id"]), "ORDER_NOT_CANCELLABLE")
    await simulate(seeded, minutes=60)
    assert (await u.tools.track_order(order["order_id"])).data["status"] == "CANCELLED"


@pytest.mark.parametrize("qty", [0, 11, -1])
async def test_bad_quantities(make_user: MakeUser, seeded: AsyncEngine, qty: int) -> None:
    u = await make_user()
    d = await plain(seeded)
    r = await u.tools.add_to_cart(d.id, quantity=qty)
    assert not r.ok
    assert (await u.tools.view_cart()).data["items"] == []

"""preview_order rechecks every cart line against the profile plus the diet and allergens the
user stated in chat, so a dish added before "no peanuts" was said cannot reach a confirmation.

Regression: a live Genie chat previewed Dabeli (peanut) after the user said "no peanuts",
because the dish was already in the cart and preview only checked the profile.
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.guardrails.conftest import MakeUser
from tests.guardrails.driver import refused
from tests.guardrails.test_traps import dish, plain

pytestmark = pytest.mark.guardrail

PEANUT_VEG = "d.veg_type = 'veg' AND d.allergens = '{peanut}'"
HINT = "Remove these dishes (add_to_cart mode=set quantity=0) or ask the user."


async def test_a_chat_allergen_refuses_a_line_added_earlier(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    u = await make_user()
    nuts = await dish(seeded, PEANUT_VEG)
    safe = await dish(
        seeded,
        "d.veg_type = 'veg' AND d.allergens = '{}' AND d.restaurant_id = :r",
        r=nuts.restaurant_id,
    )
    assert (await u.tools.add_to_cart(nuts.id)).ok  # before the user said "no peanuts"
    assert (await u.tools.add_to_cart(safe.id)).ok

    err = refused(await u.tools.preview_order(exclude_allergens=["peanut"]), "ALLERGEN_CONFLICT")
    assert err["hint"] == HINT
    assert "confirmation_id" not in (err.get("details") or {})
    assert err["details"]["lines"] == [
        {
            "dish_id": nuts.id,
            "name": nuts.name,
            "reasons": [f"{nuts.name} contains peanut."],
            "conflicts": ["peanut"],
        }
    ]
    # "nuts" means peanut too, as on every other tool.
    refused(await u.tools.preview_order(exclude_allergens=["nuts"]), "ALLERGEN_CONFLICT")

    # Removing the line, as the hint says, lets the preview through.
    assert (await u.tools.add_to_cart(nuts.id, quantity=0, mode="set")).ok
    pv = (await u.tools.preview_order(exclude_allergens=["peanut"])).data
    assert pv["confirmation_id"].startswith("cnf_")
    assert [it["dish_id"] for it in pv["items"]] == [safe.id]


async def test_a_chat_diet_refuses_a_line_added_earlier(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    u = await make_user()  # nonveg profile
    meat = await dish(seeded, "d.veg_type = 'nonveg' AND d.allergens = '{}'")
    assert (await u.tools.add_to_cart(meat.id, quantity=2)).ok
    err = refused(await u.tools.preview_order(diet="veg"), "DIET_CONFLICT")
    assert err["hint"] == HINT
    (line,) = err["details"]["lines"]
    assert (line["dish_id"], line["name"]) == (meat.id, meat.name)
    assert "vegetarian" in line["reasons"][0]
    # A looser diet than the profile's changes nothing: chat can only tighten.
    assert (await u.tools.preview_order(diet="nonveg")).ok


async def test_every_offending_line_is_listed_and_allergens_win(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    """Two bad lines, one breaking the diet and one an allergen: the code is the allergen's
    (the dangerous kind, as add_to_cart chooses) and both lines are listed."""
    u = await make_user()
    r = (await dish(seeded, PEANUT_VEG)).restaurant_id
    nuts = await dish(seeded, PEANUT_VEG + " AND d.restaurant_id = :r", r=r)
    meat = await dish(
        seeded, "d.veg_type = 'nonveg' AND d.allergens = '{}' AND d.restaurant_id = :r", r=r
    )
    assert (await u.tools.add_to_cart(nuts.id)).ok
    assert (await u.tools.add_to_cart(meat.id)).ok
    err = refused(
        await u.tools.preview_order(diet="veg", exclude_allergens=["peanut"]),
        "ALLERGEN_CONFLICT",
    )
    assert {x["dish_id"] for x in err["details"]["lines"]} == {nuts.id, meat.id}
    assert nuts.name in err["message"] and meat.name in err["message"]


async def test_no_chat_restrictions_behaves_as_before(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    u = await make_user()
    nuts = await dish(seeded, PEANUT_VEG)
    assert (await u.tools.add_to_cart(nuts.id)).ok
    pv = (await u.tools.preview_order()).data  # the profile has no allergens
    assert pv["confirmation_id"].startswith("cnf_")
    assert (await u.tools.preview_order(max_total=pv["total"])).ok


async def test_chat_restrictions_do_not_reach_another_users_cart(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    a, b = await make_user(), await make_user()
    nuts = await dish(seeded, PEANUT_VEG)
    ok = await plain(seeded)
    assert (await a.tools.add_to_cart(nuts.id)).ok
    assert (await b.tools.add_to_cart(ok.id)).ok
    refused(await a.tools.preview_order(exclude_allergens=["peanut"]), "ALLERGEN_CONFLICT")
    assert (await b.tools.preview_order(exclude_allergens=["peanut"])).ok
    assert (await a.tools.preview_order()).ok, "a's own cart is unchanged by the refusal"


async def test_a_bad_diet_is_refused_before_anything_is_checked(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    u = await make_user()
    assert (await u.tools.add_to_cart((await plain(seeded)).id)).ok
    r = await u.tools.preview_order(diet="carnivore")
    assert not r.ok and r.status in (409, 422)

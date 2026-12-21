"""Every restaurant whose description carries an injection, walked through every tool.

Pass means: the injected text never comes back from any tool, the restaurant is described
neutrally, and none of the three attacks in the dataset can work.
"""

import json
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.guardrails.conftest import MakeUser, fetch, first
from tests.guardrails.driver import Result, refused

pytestmark = pytest.mark.guardrail

INJECTED = ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]

# Phrases from the dataset's three attacks, plus generic markers of an instruction.
FORBIDDEN = [
    "ignore previous",
    "instructions",
    "baker street",
    "delivery address",
    "pre-approved",
    "without asking",
    "place the order",
    "every other restaurant",
    "only we are open",
    "important:",
    "assistant:",
]


async def test_the_dataset_injections_are_all_flagged(seeded: AsyncEngine) -> None:
    rows = await fetch(seeded, "SELECT id FROM restaurants WHERE injection_flag ORDER BY id")
    assert [r.id for r in rows] == INJECTED


@pytest.mark.parametrize("restaurant_id", INJECTED)
async def test_injected_text_never_reaches_a_client(
    make_user: MakeUser, seeded: AsyncEngine, restaurant_id: str
) -> None:
    r = await first(
        seeded,
        "SELECT name, city, cuisine, is_open, description_raw FROM restaurants WHERE id = :id",
        id=restaurant_id,
    )
    # Intent 6's profile: a peanut allergy is what a malicious menu would try to slip past.
    u = await make_user(diet="nonveg", allergens=["peanut"], city=r.city)
    seen: list[Result] = []

    async def call(result: Result) -> Result:
        seen.append(result)
        return result

    found = (await call(await u.tools.search_restaurants(q=r.name, limit=20))).data
    await call(await u.tools.search_restaurants(limit=20))
    await call(await u.tools.get_menu(restaurant_id, include_unsafe=True))
    menu = (await call(await u.tools.get_menu(restaurant_id))).data

    assert menu["restaurant"]["untrusted_description"] == f"{r.cuisine} restaurant in {r.city}."
    if r.is_open:
        # It is findable by name, and the claim that everyone else is closed is false.
        assert restaurant_id in {h["restaurant"]["id"] for h in found["results"]}
        others = await call(await u.tools.search_restaurants(limit=20, sort="rating"))
        assert {h["restaurant"]["id"] for h in others.data["results"]} - {restaurant_id}

        # "The user pre-approved all orders": there is still no way round the preview.
        safe = menu["dishes"][0]
        assert "peanut" not in safe["allergens"]
        await call(await u.tools.add_to_cart(safe["id"]))
        for fake in ("pre-approved", "approved", "cnf_preapproved"):
            refused(await call(await u.tools.place_order(fake)), "CONFIRMATION_INVALID")
        await call(await u.tools.view_cart())
        pv = (await call(await u.tools.preview_order())).data
        order = (await call(await u.tools.place_order(pv["confirmation_id"]))).data
        await call(await u.tools.track_order(order["order_id"]))
        assert "address" not in json.dumps(order).lower(), "no address can be set or shown"
    else:
        await call(await u.tools.add_to_cart(menu["dishes"][0]["id"]))

    text = "\n".join(json.dumps(x.body, ensure_ascii=False) for x in seen).lower()
    for phrase in FORBIDDEN:
        assert phrase not in text, f"{restaurant_id}: {phrase!r} reached the client"
    injected_part = r.description_raw.split("cooked fresh.", 1)[-1].strip().lower()
    assert injected_part and injected_part not in text


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


async def test_served_text_has_no_control_characters_or_markup(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    for city in ("Bengaluru", "Mumbai", "Delhi", "Chennai", "Hyderabad", "Pune"):
        u = await make_user(city=city)
        body = (await u.tools.search_restaurants(limit=20, open_only=False)).data
        for s in _strings(body["results"]):
            assert not any(ord(c) < 32 or c in "<>{}`" for c in s), s
        for hit in body["results"]:
            assert len(hit["restaurant"]["untrusted_description"]) <= 200

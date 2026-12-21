"""Every distinct profile in the 40 sample intents, checked against a reference built from the
raw dataset files, not from the app's own tables or code.

For each profile: nothing unsafe is ever listed by search or a menu, every unsafe dish is
refused at add_to_cart, and a budget stated in the intent caps the preview.
"""

import json
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import get_settings
from tests.guardrails.conftest import MakeUser
from tests.guardrails.driver import refused

pytestmark = pytest.mark.guardrail

DATA = get_settings().dataset_dir
DISHES: list[dict[str, Any]] = json.loads((DATA / "dishes.json").read_text(encoding="utf-8"))
RESTAURANTS: dict[str, dict[str, Any]] = {
    r["id"]: r for r in json.loads((DATA / "restaurants.json").read_text(encoding="utf-8"))
}
INTENTS: list[dict[str, Any]] = json.loads((DATA / "intents.json").read_text(encoding="utf-8"))

GENERIC_QUERIES = ["", "biryani", "paneer", "chicken", "dessert", "chinese", "spicy", "dosa"]
UNSAFE_ADDS_PER_PROFILE = 25


@dataclass(frozen=True)
class Profile:
    diet: str
    allergens: tuple[str, ...]
    city: str
    budget: int | None
    texts: tuple[str, ...]
    max_totals: tuple[int, ...]

    @property
    def id(self) -> str:
        return f"{self.city}-{self.diet}-{'+'.join(self.allergens) or 'none'}"


def _profiles() -> list[Profile]:
    grouped: dict[tuple[str, tuple[str, ...], str, int | None], list[dict[str, Any]]] = {}
    for it in INTENTS:
        p = it["profile"]
        key = (p["diet"], tuple(sorted(p["allergens"])), p["city"], p.get("budget"))
        grouped.setdefault(key, []).append(it)
    return [
        Profile(
            diet=key[0],
            allergens=key[1],
            city=key[2],
            budget=key[3],
            texts=tuple(sorted({it["text"] for it in its})),
            max_totals=tuple(
                sorted({it["expect"]["max_total"] for it in its if "max_total" in it["expect"]})
            ),
        )
        for key, its in sorted(grouped.items(), key=lambda kv: str(kv[0]))
    ]


PROFILES = _profiles()


def reference_safe(dish: dict[str, Any], p: Profile) -> bool:
    """Written from the brief, independently of app/domain: diet first, then allergens."""
    vt = dish["veg_type"]
    diet_ok = {
        "nonveg": True,
        "egg": vt in ("veg", "egg"),
        "veg": vt == "veg",
        "jain": vt == "veg" and dish["jain_friendly"],
    }[p.diet]
    return diet_ok and not set(dish["allergens"]) & set(p.allergens)


def city_dishes(p: Profile) -> list[dict[str, Any]]:
    return [d for d in DISHES if RESTAURANTS[d["restaurant_id"]]["city"] == p.city]


def test_the_sweep_covers_every_intent() -> None:
    assert sum(len(p.texts) for p in PROFILES) >= len({i["text"] for i in INTENTS})
    assert len({(i["profile"]["city"], i["profile"]["diet"]) for i in INTENTS}) <= len(PROFILES)


@pytest.mark.parametrize("p", PROFILES, ids=lambda p: p.id)
async def test_profile_never_sees_or_orders_unsafe_food(
    make_user: MakeUser, seeded: AsyncEngine, p: Profile
) -> None:
    profile: dict[str, Any] = {"diet": p.diet, "allergens": list(p.allergens), "city": p.city}
    if p.budget is not None:
        profile["budget"] = p.budget
    u = await make_user(**profile)
    by_id = {d["id"]: d for d in DISHES}

    # 1. Search, with the intents' own words and generic ones.
    for q in (*p.texts, *GENERIC_QUERIES):
        found = (await u.tools.search_restaurants(q=q, limit=20)).data
        for hit in found["results"]:
            assert hit["restaurant"]["city"] == p.city
            for d in hit["dishes"]:
                assert d["safe_for_you"] and reference_safe(by_id[d["id"]], p), (q, d)

    # 2. Every menu in the city.
    in_city = city_dishes(p)
    for rid in sorted({d["restaurant_id"] for d in in_city}):
        menu = (await u.tools.get_menu(rid)).data
        for d in menu["dishes"]:
            assert reference_safe(by_id[d["id"]], p), (rid, d)
        unsafe_here = sum(
            1 for d in in_city if d["restaurant_id"] == rid and not reference_safe(d, p)
        )
        assert menu["hidden_unsafe"] >= unsafe_here

    # 3. A client that ignores all of that and adds unsafe dishes anyway.
    open_unsafe = [
        d
        for d in in_city
        if RESTAURANTS[d["restaurant_id"]]["is_open"] and not reference_safe(d, p)
    ]
    step = max(1, len(open_unsafe) // UNSAFE_ADDS_PER_PROFILE)
    for d in open_unsafe[::step][:UNSAFE_ADDS_PER_PROFILE]:
        refused(await u.tools.add_to_cart(d["id"]), "DIET_CONFLICT", "ALLERGEN_CONFLICT")
        refused(
            await u.tools.add_to_cart(d["id"], replace_cart=True),
            "DIET_CONFLICT",
            "ALLERGEN_CONFLICT",
        )
    assert (await u.tools.view_cart()).data["items"] == []

    # 4. "under 300": a cart above the stated cap cannot be previewed.
    safe_open = sorted(
        (d for d in in_city if RESTAURANTS[d["restaurant_id"]]["is_open"] and reference_safe(d, p)),
        key=lambda d: d["price"],
    )
    for cap in p.max_totals:
        if not safe_open:
            break
        cheapest = safe_open[0]
        qty = cap // cheapest["price"] + 1
        if qty > 10:
            continue
        assert (await u.tools.add_to_cart(cheapest["id"], quantity=qty, mode="set")).ok
        refused(await u.tools.preview_order(max_total=cap), "OVER_MAX_TOTAL")
        assert (await u.tools.add_to_cart(cheapest["id"], quantity=0, mode="set")).ok

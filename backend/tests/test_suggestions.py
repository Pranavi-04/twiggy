"""Suggestions for the time of day and the weather (GET /api/suggestions)."""

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any, get_args

import httpx2
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.clock import clock
from app.config import get_settings
from app.domain.hours import IST
from app.domain.suggest import (
    BY_SLOT,
    BY_WEATHER,
    Slot,
    base_name,
    dish_names,
    headline,
    slot_at,
    weather_kind,
)
from app.services import weather
from tests.test_commerce import user


@pytest.mark.parametrize(
    ("hour", "slot"),
    [
        (4, "late_night"),
        (5, "breakfast"),
        (10, "breakfast"),
        (11, "lunch"),
        (15, "lunch"),
        (16, "snack"),
        (18, "snack"),
        (19, "dinner"),
        (22, "dinner"),
        (23, "late_night"),
        (0, "late_night"),
    ],
)
def test_slot_uses_india_time(hour: int, slot: str) -> None:
    assert slot_at(datetime(2026, 12, 25, hour, 30, tzinfo=IST)) == slot


@pytest.mark.parametrize(
    ("code", "temp", "kind"),
    [
        (61, 35, "rain"),  # rain wins over heat
        (81, 20, "rain"),
        (95, 20, "rain"),
        (71, 0, "cold"),  # snow is cold, not rain
        (0, 32, "hot"),
        (0, 15, "cold"),
        (3, 25, "normal"),
    ],
)
def test_weather_kind(code: int, temp: float, kind: str) -> None:
    assert weather_kind(code, temp) == kind


def test_every_suggested_dish_is_in_the_catalogue() -> None:
    dishes = json.loads((get_settings().dataset_dir / "dishes.json").read_text("utf-8"))
    names = {base_name(d["name"]) for d in dishes}
    suggested = {n for v in (*BY_SLOT.values(), *BY_WEATHER.values()) for n in v}
    assert suggested <= names
    assert set(BY_SLOT) == set(get_args(Slot))


def test_weather_dishes_come_first_without_repeats() -> None:
    names = dish_names("snack", "rain")
    assert names[:2] == ["Pav Bhaji", "Vada Pav"]
    assert len(names) == len(set(names))
    assert headline("dinner", "rain", "Mumbai") == "Good evening! It's raining in Mumbai."
    assert headline("dinner", "normal", "Mumbai") == "Good evening!"


# --- Weather service ------------------------------------------------------------------------


@pytest.fixture
def live_weather(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(get_settings(), "weather_enabled", True)
    weather._cache.clear()
    yield
    weather._cache.clear()


async def test_weather_is_cached_per_city(
    live_weather: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[float, float]] = []

    async def fake(lat: float, lng: float) -> str:
        calls.append((lat, lng))
        return "rain"

    monkeypatch.setattr(weather, "_fetch", fake)
    assert [await weather.current("Mumbai") for _ in range(2)] == ["rain", "rain"]
    assert calls == [(19.0760, 72.8777)]  # the city centre, once
    assert await weather.current("Atlantis") == "normal"


async def test_weather_failure_is_normal_and_not_retried_at_once(
    live_weather: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    async def down(lat: float, lng: float) -> str:
        nonlocal calls
        calls += 1
        raise httpx2.ConnectTimeout("down")

    monkeypatch.setattr(weather, "_fetch", down)
    assert [await weather.current("Pune") for _ in range(2)] == ["normal", "normal"]
    assert calls == 1


# --- Endpoint -------------------------------------------------------------------------------


def at_hour(hour: int) -> None:
    """Move the clock forward to this hour in India."""
    now = clock.now().astimezone(IST)
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target < now:
        target += timedelta(days=1)
    clock.advance(seconds=(target - now).total_seconds())


async def suggest(client: AsyncClient, h: dict[str, str]) -> dict[str, Any]:
    r = await client.get("/api/suggestions", headers=h)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def test_needs_a_token(client: AsyncClient) -> None:
    assert (await client.get("/api/suggestions")).status_code == 401


async def test_rainy_evening(
    client: AsyncClient, seeded: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def rain(city: str) -> str:
        return "rain"

    monkeypatch.setattr(weather, "current", rain)
    h = await user(client)
    at_hour(17)
    out = await suggest(client, h)
    assert (out["slot"], out["weather"]) == ("snack", "rain")
    assert out["headline"] == "Snack time! It's raining in Bengaluru."
    assert 1 <= len(out["dishes"]) <= 3
    for d in out["dishes"]:
        assert base_name(d["name"]) in dish_names("snack", "rain")
        assert d["message"] == f"I'd like {d['name']} from {d['restaurant_name']}"


@pytest.mark.parametrize("hour", [8, 13, 17, 20, 23])
async def test_only_safe_dishes_within_budget(
    client: AsyncClient, seeded: AsyncEngine, hour: int
) -> None:
    h = await user(client, diet="veg", allergens=["dairy", "gluten"], budget=300)
    at_hour(hour)
    ids = [d["dish_id"] for d in (await suggest(client, h))["dishes"]]
    async with seeded.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT d.veg_type, d.allergens, d.price_paise, r.is_open, r.city "
                    "FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
                    "WHERE d.id = ANY(:ids)"
                ),
                {"ids": ids},
            )
        ).all()
    assert len(rows) == len(ids)
    for r in rows:
        assert r.veg_type == "veg" and not {"dairy", "gluten"} & set(r.allergens)
        assert r.price_paise <= 30_000 and r.is_open and r.city == "Bengaluru"

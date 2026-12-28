"""Meal and weather tags on dishes, filled in once by the model (services/dish_tags.py)."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.config import get_settings
from app.domain.suggest import base_name, dish_names, weather_fit
from app.genie.llm import LLMReply, LLMUnavailable, Message, ScriptedLLM
from app.seed.load_dataset import load
from app.services import dish_tags, weather
from app.services.dish_tags import Tags, parse_tags, run_tagger, tag_new_dishes
from tests.test_commerce import user
from tests.test_suggestions import at_hour, suggest

UNTAG = "UPDATE dishes SET meal_slots = '{}', weather_tags = '{}', tagged_at = NULL"


@pytest.fixture
async def db(seeded: AsyncEngine) -> AsyncIterator[AsyncEngine]:
    """The seeded catalogue, restored and untagged afterwards (it is shared by the session)."""
    yield seeded
    await load(get_settings().dataset_dir, seeded)
    await run(seeded, UNTAG)


async def run(engine: AsyncEngine, sql: str, **params: Any) -> list[Any]:
    async with engine.begin() as conn:
        result = await conn.execute(text(sql), params)
        return list(result.all()) if result.returns_rows else []


def answering(
    tags: Callable[[str], dict[str, list[str]] | None],
) -> Callable[[list[Message], Any], LLMReply]:
    """A model that labels each name it is asked about; None leaves the name out."""

    def step(messages: list[Message], _: Any) -> LLMReply:
        asked = json.loads(messages[-1]["content"])
        answers = {i: t for i, n in asked.items() if (t := tags(n)) is not None}
        return LLMReply(content=json.dumps(answers))

    return step


def asked_names(llm: ScriptedLLM) -> list[str]:
    return [n for msgs, _ in llm.calls for n in json.loads(msgs[-1]["content"]).values()]


# --- Reading the model's answer -------------------------------------------------------------


def test_parse_keeps_known_labels_only() -> None:
    reply = """```json
    {"1": {"meals": ["snack", "brunch"], "weather": ["rain", "windy"]},
     "2": {"meals": [], "weather": []},
     "3": {"meals": ["brunch"], "weather": []},
     "4": {"meals": "snack", "weather": []},
     "5": "snack", "9": {"meals": ["lunch"], "weather": []}}
    ```"""
    assert parse_tags(reply, ["A", "B", "C", "D", "E", "F"]) == {
        "A": Tags(["snack"], ["rain"]),
        "B": Tags([], []),  # a real answer: nobody orders it on its own
    }


@pytest.mark.parametrize("reply", ["", "Sorry, I can't.", "{not json}", "[1, 2]"])
def test_parse_survives_nonsense(reply: str) -> None:
    assert parse_tags(reply, ["A"]) == {}


def test_weather_fit_prefers_matching_then_neutral() -> None:
    assert weather_fit(["rain"], "rain") < weather_fit([], "rain") < weather_fit(["hot"], "rain")
    assert weather_fit(["hot"], "normal") == weather_fit([], "normal")


# --- Tagging --------------------------------------------------------------------------------


async def test_each_name_is_asked_once_and_shared_by_its_sizes(db: AsyncEngine) -> None:
    maker = async_sessionmaker(db)
    step = answering(lambda n: {"meals": ["snack"], "weather": ["rain"]})
    llm = ScriptedLLM([step] * 10)
    assert await tag_new_dishes(maker, llm) == 0
    names = {base_name(r.name) for r in await run(db, "SELECT name FROM dishes")}
    assert sorted(asked_names(llm)) == sorted(names)
    left = await run(db, "SELECT 1 FROM dishes WHERE tagged_at IS NULL OR meal_slots <> '{snack}'")
    assert left == []

    assert await tag_new_dishes(maker, llm) == 0
    calls = len(llm.calls)
    # A new dish: known names are copied, only a new name costs a call.
    await run(db, "UPDATE dishes SET tagged_at = NULL, meal_slots = '{}' WHERE id = 'D0001'")
    await run(db, "UPDATE dishes SET tagged_at = NULL, name = 'Onion Pakora' WHERE id = 'D0002'")
    assert await tag_new_dishes(maker, llm) == 0
    assert len(llm.calls) == calls + 1
    assert asked_names(llm)[-1:] == ["Onion Pakora"]
    rows = await run(db, "SELECT meal_slots FROM dishes WHERE id IN ('D0001', 'D0002')")
    assert [r.meal_slots for r in rows] == [["snack"], ["snack"]]


async def test_unanswered_names_stay_untagged(db: AsyncEngine) -> None:
    def tags(n: str) -> dict[str, list[str]] | None:
        return None if n == "Pav Bhaji" else {"meals": ["lunch"], "weather": []}

    assert await tag_new_dishes(async_sessionmaker(db), ScriptedLLM([answering(tags)] * 10)) == 1
    rows = await run(db, "SELECT DISTINCT name FROM dishes WHERE tagged_at IS NULL")
    assert {base_name(r.name) for r in rows} == {"Pav Bhaji"}


async def test_a_failure_keeps_what_was_done(db: AsyncEngine) -> None:
    step = answering(lambda n: {"meals": ["lunch"], "weather": []})
    llm = ScriptedLLM([step, LLMUnavailable("quota")])
    with pytest.raises(LLMUnavailable):
        await tag_new_dishes(async_sessionmaker(db), llm)
    rows = await run(db, "SELECT DISTINCT name FROM dishes WHERE tagged_at IS NOT NULL")
    assert len({base_name(r.name) for r in rows}) == dish_tags.BATCH


async def test_the_loop_backs_off_and_recovers(monkeypatch: pytest.MonkeyPatch) -> None:
    results: list[int | Exception] = [LLMUnavailable("down"), RuntimeError("bug"), 0, 0]
    waits: list[float] = []
    stop = asyncio.Event()

    async def tag(*_: Any) -> int:
        r = results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    async def wait_for(waiter: Any, timeout: float) -> None:  # noqa: ASYNC109
        waiter.close()
        waits.append(timeout)
        if not results:
            stop.set()
        raise TimeoutError

    monkeypatch.setattr(dish_tags, "tag_new_dishes", tag)
    monkeypatch.setattr(dish_tags.asyncio, "wait_for", wait_for)
    await run_tagger(None, ScriptedLLM([]), stop)  # type: ignore[arg-type]
    assert waits == [120, 240, 60, 60]


async def test_reseeding_keeps_tags_unless_the_name_changed(db: AsyncEngine) -> None:
    await run(db, "UPDATE dishes SET meal_slots = '{lunch}', tagged_at = now()")
    await run(db, "UPDATE dishes SET name = 'Old Name' WHERE id = 'D0001'")
    await load(get_settings().dataset_dir, db)
    rows = await run(db, "SELECT id FROM dishes WHERE tagged_at IS NULL")
    assert [r.id for r in rows] == ["D0001"]


async def test_the_database_refuses_unknown_tags(db: AsyncEngine) -> None:
    for column in ("meal_slots", "weather_tags"):
        with pytest.raises(IntegrityError):
            await run(db, f"UPDATE dishes SET {column} = '{{brunch}}' WHERE id = 'D0001'")


# --- Suggestions ----------------------------------------------------------------------------


@pytest.fixture
def raining(monkeypatch: pytest.MonkeyPatch) -> None:
    async def rain(city: str) -> str:
        return "rain"

    monkeypatch.setattr(weather, "current", rain)


async def test_tags_decide_and_the_lists_fill_in(
    client: AsyncClient, db: AsyncEngine, raining: None
) -> None:
    # Neither dish is in the hand-written lists for a rainy snack time.
    tag = "UPDATE dishes SET tagged_at = now(), meal_slots = '{snack}', weather_tags = :w "
    await run(db, tag + "WHERE name LIKE 'Rasmalai%'", w=["hot"])
    await run(db, tag + "WHERE name LIKE 'Aloo Paratha%'", w=["rain"])
    h = await user(client)
    at_hour(17)
    names = [base_name(d["name"]) for d in (await suggest(client, h))["dishes"]]
    assert names[:2] == ["Aloo Paratha", "Rasmalai"]
    assert names[2] == dish_names("snack", "rain")[0]


async def test_tags_never_override_the_profile(
    client: AsyncClient, db: AsyncEngine, raining: None
) -> None:
    await run(
        db, "UPDATE dishes SET tagged_at = now(), meal_slots = '{snack}', weather_tags = '{rain}'"
    )
    h = await user(client, diet="veg", allergens=["dairy", "gluten"], budget=300)
    at_hour(17)
    ids = [d["dish_id"] for d in (await suggest(client, h))["dishes"]]
    assert ids
    rows = await run(
        db,
        "SELECT d.*, r.is_open, r.city FROM dishes d JOIN restaurants r "
        "ON r.id = d.restaurant_id WHERE d.id = ANY(:ids)",
        ids=ids,
    )
    for r in rows:
        assert r.veg_type == "veg" and not {"dairy", "gluten"} & set(r.allergens)
        assert r.price_paise <= 30_000 and r.is_open and r.city == "Bengaluru"

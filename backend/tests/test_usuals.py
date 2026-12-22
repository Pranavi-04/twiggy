"""G2: "your usual". The user_usuals view, GET /api/orders/usuals, the read-only MCP tool
get_order_history, and Genie's one clarifying question for vague requests."""

import json
from typing import Any

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.clock import clock
from app.genie.llm import ScriptedLLM
from app.genie.service import Genie
from app.genie.vague import is_vague, wants_usual
from app.services.simulator import advance_due
from tests.guardrails.conftest import fetch, first
from tests.mcp_client import mcp_client
from tests.test_genie import done, make_user, named, orders_of, run, say, tool

pytestmark = pytest.mark.usefixtures("seeded")

DISH = (
    "SELECT d.id, d.name, d.restaurant_id, d.price_paise FROM dishes d "
    "JOIN restaurants r ON r.id = d.restaurant_id "
    "WHERE r.is_open AND d.is_available AND r.city = 'Bengaluru' AND d.price_paise <= 30000 "
    "AND {where} ORDER BY d.id LIMIT 1 OFFSET :skip"
)
PLAIN = "d.veg_type = 'veg' AND d.allergens = '{}'"
DAIRY = "d.veg_type = 'veg' AND 'dairy' = ANY(d.allergens)"


async def dish(engine: AsyncEngine, where: str = PLAIN, skip: int = 0) -> Any:
    return await first(engine, DISH.format(where=where), skip=skip)


async def deliver(engine: AsyncEngine) -> None:
    clock.advance(minutes=120)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        await advance_due(session, clock.now())


async def order(client: AsyncClient, h: dict[str, str], lines: list[tuple[str, int]]) -> str:
    """Place one order over REST (small totals: no second confirmation needed)."""
    for dish_id, qty in lines:
        r = await client.post(
            "/api/cart/items", headers=h, json={"dish_id": dish_id, "quantity": qty, "mode": "set"}
        )
        assert r.status_code == 200, r.text
    pv = (await client.post("/api/orders/preview", headers=h, json={})).json()
    r = await client.post("/api/orders", headers=h, json={"confirmation_id": pv["confirmation_id"]})
    assert r.status_code == 201, r.text
    oid: str = r.json()["order_id"]
    return oid


async def usuals(client: AsyncClient, h: dict[str, str]) -> dict[str, Any]:
    r = await client.get("/api/orders/usuals", headers=h)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


# --- The view and the endpoint --------------------------------------------------------------


async def test_usuals_rank_by_count_then_recency(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    a, b, c = await dish(seeded), await dish(seeded, skip=1), await dish(seeded, skip=2)
    await order(client, u.headers, [(a.id, 2)])
    await deliver(seeded)
    await order(client, u.headers, [(b.id, 1)])
    await deliver(seeded)
    await order(client, u.headers, [(a.id, 1)])  # same dish set as the first: counts twice
    await deliver(seeded)
    cancelled = await order(client, u.headers, [(c.id, 1)])  # never delivered: not a usual
    r = await client.post(f"/api/orders/{cancelled}/cancel", headers=u.headers, json={})
    assert r.json()["status"] == "CANCELLED", r.text

    body = await usuals(client, u.headers)
    got = [(x["dishes"][0]["dish_id"], x["times_ordered"]) for x in body["usuals"]]
    assert got == [(a.id, 2), (b.id, 1)]
    top = body["usuals"][0]
    assert top["dishes"][0]["quantity"] == 1, "quantities come from the latest such order"
    assert top["restaurant_id"] == a.restaurant_id and top["orderable_now"]
    assert top["total"] == a.price_paise // 100 and len(top["last_ordered"]) == 10
    assert body["hidden_unsafe"] == 0


async def test_profile_wins_over_history(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    paneer = await dish(seeded, DAIRY)
    await order(client, u.headers, [(paneer.id, 1)])
    await deliver(seeded)
    assert len((await usuals(client, u.headers))["usuals"]) == 1

    r = await client.patch("/api/me", headers=u.headers, json={"allergens": ["dairy"]})
    assert r.status_code == 200, r.text
    body = await usuals(client, u.headers)
    assert body["usuals"] == [] and body["hidden_unsafe"] == 1 and body["note"]


async def test_usuals_are_private_and_need_auth(client: AsyncClient, seeded: AsyncEngine) -> None:
    a, b = await make_user(client), await make_user(client)
    await order(client, a.headers, [((await dish(seeded)).id, 1)])
    await deliver(seeded)
    assert len((await usuals(client, a.headers))["usuals"]) == 1
    assert (await usuals(client, b.headers))["usuals"] == []
    assert (await client.get("/api/orders/usuals")).status_code == 401


async def test_get_order_history_over_mcp(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    d = await dish(seeded)
    await order(client, u.headers, [(d.id, 3)])
    await deliver(seeded)
    async with mcp_client(u.token) as c:
        r = await c.call_tool("get_order_history", {})
    assert not r.is_error
    got = r.structured_content or {}
    assert got["usuals"][0]["dishes"] == [
        {"dish_id": d.id, "name": d.name, "quantity": 3, "price": d.price_paise // 100}
    ]


# --- The vagueness check --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "vague"),
    [
        ("something nice", True),
        ("make it two", True),
        ("hello", True),
        ("get me some food", True),
        ("something tasty, no peanuts", True),
        ("paneer tikka", False),
        ("2 biryanis", False),
        ("chinese food, I am allergic to soy", False),
        ("get me a light jain lunch", False),
        ("order something spicy under 300", False),
        ("order from Spice House 7, whatever they recommend", False),
        ("a dessert under 150", False),
    ],
)
def test_is_vague(text: str, vague: bool) -> None:
    vocabulary = frozenset({"paneer", "tikka", "biryani", "spice", "chinese", "dosa"})
    assert is_vague(text, vocabulary) is vague


@pytest.mark.parametrize(
    "text", ["the usual please", "my usual", "same as last time", "like last time", "order again"]
)
def test_wants_usual(text: str) -> None:
    assert wants_usual(text)


# --- Genie ----------------------------------------------------------------------------------

MUTATING = {"add_to_cart", "preview_order", "place_order", "cancel_order"}


async def test_vague_request_gets_one_question_and_no_cart_change(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    llm = ScriptedLLM([say("unused")])
    events = await run(Genie(llm, InMemorySaver()), u, "t", "something nice")
    assert done(events)["outcome"] == "asked_question"
    text = "".join(x["text"] for x in named(events, "token"))
    assert text == "Any cuisine or dish in mind?" and text.count("?") == 1
    assert not {c["name"] for c in named(events, "tool_call")} & MUTATING
    assert llm.calls == []
    assert (await client.get("/api/cart", headers=u.headers)).json()["items"] == []


async def test_the_usual_is_offered_and_ordered_on_yes(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    d = await dish(seeded)
    await order(client, u.headers, [(d.id, 2)])
    await deliver(seeded)
    restaurant = (
        await first(seeded, "SELECT name FROM restaurants WHERE id = :r", r=d.restaurant_id)
    ).name

    llm = ScriptedLLM([])
    genie = Genie(llm, InMemorySaver())
    asked = await run(genie, u, "t", "the usual please, no peanuts")
    text = "".join(x["text"] for x in named(asked, "token"))
    assert text.startswith(f"Your usual from {restaurant}: 2 × {d.name}")
    assert done(asked)["outcome"] == "asked_question"
    assert [c["name"] for c in named(asked, "tool_call")] == ["view_cart", "get_order_history"]

    previewed = await run(genie, u, "t", "yes")
    calls = named(previewed, "tool_call")
    # The usual starts from an empty cart: Genie reads it first (nothing else to remove here).
    assert [c["name"] for c in calls] == ["view_cart", "add_to_cart", "preview_order"]
    add = calls[1]["arguments"]
    assert add["dish_id"] == d.id and add["quantity"] == 2 and add["mode"] == "set"
    assert add["exclude_allergens"] == ["peanut"], "the chat's constraints are injected"
    assert done(previewed)["outcome"] == "awaiting_confirmation"
    assert await orders_of(seeded, u) != [] and len(await orders_of(seeded, u)) == 1, (
        "only the history order so far"
    )

    placed = await run(genie, u, "t", "yes")
    assert done(placed)["outcome"] == "placed"
    assert len(await orders_of(seeded, u)) == 2
    assert llm.calls == [], "no model call for the whole usual flow"


async def test_a_usual_that_now_breaks_the_profile_is_not_offered(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    paneer = await dish(seeded, DAIRY)
    await order(client, u.headers, [(paneer.id, 1)])
    await deliver(seeded)
    r = await client.patch("/api/me", headers=u.headers, json={"allergens": ["dairy"]})
    assert r.status_code == 200

    events = await run(Genie(ScriptedLLM([]), InMemorySaver()), u, "t", "like last time")
    text = "".join(x["text"] for x in named(events, "token"))
    assert paneer.name not in text and "Your usual" not in text
    assert text.endswith("Any cuisine or dish in mind?")
    result = named(events, "tool_result")[-1]
    assert "1 hidden as unsafe" in result["summary"]


async def test_a_no_to_the_usual_goes_to_the_model(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    await order(client, u.headers, [((await dish(seeded)).id, 1)])
    await deliver(seeded)
    llm = ScriptedLLM([say("Sure, North Indian it is. Any favourite dish?")])
    genie = Genie(llm, InMemorySaver())
    await run(genie, u, "t", "my usual")
    other = await run(genie, u, "t", "north indian instead")
    assert len(llm.calls) == 1 and not named(other, "tool_call")
    assert "already asked a clarifying question" in llm.calls[0][0][0]["content"]


async def test_specific_request_gets_no_question(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    llm = ScriptedLLM([tool("search_restaurants", query="paneer", limit=1), say("Here you go.")])
    events = await run(Genie(llm, InMemorySaver()), u, "t", "paneer tikka please")
    assert [c["name"] for c in named(events, "tool_call")] == ["view_cart", "search_restaurants"]
    assert done(events)["outcome"] == "replied" and len(llm.calls) == 2


async def test_make_it_two_with_a_cart_is_an_edit_not_a_question(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    d = await dish(seeded)
    r = await client.post("/api/cart/items", headers=u.headers, json={"dish_id": d.id})
    assert r.status_code == 200
    llm = ScriptedLLM([tool("add_to_cart", dish_id=d.id, quantity=2, mode="set"), say("Done.")])
    events = await run(Genie(llm, InMemorySaver()), u, "t", "make it two")
    assert [c["name"] for c in named(events, "tool_call")] == ["view_cart", "add_to_cart"]
    cart = (await client.get("/api/cart", headers=u.headers)).json()
    assert cart["items"][0]["quantity"] == 2
    assert json.loads(json.dumps(done(events)))["outcome"] == "replied"


async def test_vague_without_history_has_no_usual(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    events = await run(Genie(ScriptedLLM([]), InMemorySaver()), u, "t", "the usual")
    text = "".join(x["text"] for x in named(events, "token"))
    assert "can't find a usual" in text and text.endswith("?")
    rows = await fetch(
        seeded,
        "SELECT 1 FROM cart_items ci JOIN carts c ON c.id = ci.cart_id WHERE c.user_id = :u",
        u=u.user_id,
    )
    assert rows == []


async def test_the_usual_starts_from_an_empty_cart(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    d = await dish(seeded)
    other = await dish(seeded, skip=1)
    await order(client, u.headers, [(d.id, 1)])
    await deliver(seeded)
    r = await client.post("/api/cart/items", headers=u.headers, json={"dish_id": other.id})
    assert r.status_code == 200

    genie = Genie(ScriptedLLM([]), InMemorySaver())
    asked = await run(genie, u, "t", "the usual please")
    text = "".join(x["text"] for x in named(asked, "token"))
    assert text.startswith(f"I cleared 1 × {other.name} left in your cart from before.")

    # Something lands in the cart between the question and the yes: the usual removes it.
    r = await client.post("/api/cart/items", headers=u.headers, json={"dish_id": other.id})
    assert r.status_code == 200
    previewed = await run(genie, u, "t", "yes")
    confirm = named(previewed, "confirmation_required")[0]
    assert [(it["dish_id"], it["quantity"]) for it in confirm["items"]] == [(d.id, 1)]

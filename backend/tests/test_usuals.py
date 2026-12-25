"""G2: "your usual". The user_usuals view, GET /api/orders/usuals, the read-only MCP tool
get_order_history, and Genie's one clarifying question for vague requests, which offers up
to 3 past orders to repeat ("Want to repeat a past order?")."""

import json
import re
from typing import Any

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.clock import clock
from app.genie.graph import repeat_line, repeat_question
from app.genie.llm import ScriptedLLM
from app.genie.service import Genie
from app.genie.vague import is_vague, pick_option, wants_usual
from app.services.simulator import advance_due
from tests.guardrails.conftest import edited, fetch, first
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
PEANUT = "d.veg_type = 'veg' AND 'peanut' = ANY(d.allergens)"
# One dish per open restaurant, so each past order below comes from its own restaurant.
SPREAD = (
    "SELECT DISTINCT ON (r.id) d.id, d.name, d.restaurant_id, d.price_paise, "
    "r.name AS restaurant FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
    "WHERE r.is_open AND d.is_available AND r.city = 'Bengaluru' AND d.price_paise <= 30000 "
    "AND {where} ORDER BY r.id, d.id"
)


async def dish(engine: AsyncEngine, where: str = PLAIN, skip: int = 0) -> Any:
    return await first(engine, DISH.format(where=where), skip=skip)


async def spread(engine: AsyncEngine, n: int, where: str = PLAIN, skip: int = 0) -> list[Any]:
    """n dishes from n different restaurants with different names."""
    rows = (await fetch(engine, SPREAD.format(where=where)))[skip:]
    out: list[Any] = []
    for r in rows:
        if all(r.restaurant != o.restaurant for o in out):
            out.append(r)
    assert len(out) >= n, "not enough restaurants in the dataset"
    return out[:n]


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


async def test_get_order_history_takes_the_chats_diet_and_allergens(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    """Additive, optional params: without them the answer is the same as before."""
    u = await make_user(client)
    nuts = (await spread(seeded, 1, PEANUT))[0]
    await order(client, u.headers, [(nuts.id, 1)])
    await deliver(seeded)
    async with mcp_client(u.token) as c:
        plain = await c.call_tool("get_order_history", {})
        no_nuts = await c.call_tool("get_order_history", {"exclude_allergens": ["peanut"]})
        bad = await c.call_tool("get_order_history", {"diet": "carnivore"})
    assert (plain.structured_content or {})["usuals"][0]["dishes"][0]["dish_id"] == nuts.id
    assert (plain.structured_content or {})["hidden_unsafe"] == 0
    body = no_nuts.structured_content or {}
    assert body["usuals"] == [] and body["hidden_unsafe"] == 1
    assert bad.is_error, "diet is validated like search_restaurants' diet"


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


# --- Picking an offered past order ---------------------------------------------------------

OPTIONS = [
    {"restaurant_name": "Chaat Point 23"},
    {"restaurant_name": "Spice House 7"},
    {"restaurant_name": "Dosa Corner"},
]


@pytest.mark.parametrize(
    ("text", "n", "pick"),
    [
        ("1", 3, 1),
        ("2", 3, 2),
        ("3.", 3, 3),
        ("#2", 3, 2),
        ("no. 2", 3, 2),
        ("number 3", 3, 3),
        ("option 2", 3, 2),
        ("first", 3, 1),
        ("second", 3, 2),
        ("third", 3, 3),
        ("1st", 3, 1),
        ("2nd", 3, 2),
        ("3rd", 3, 3),
        ("the second one", 3, 2),
        ("Go with 2", 3, 2),
        ("2 please", 3, 2),
        ("yes, the first one", 3, 1),
        ("chaat point", 3, 1),
        ("Spice House 7 please", 3, 2),
        ("the dosa corner one", 3, 3),
        ("yes", 1, 1),
        ("ok", 1, 1),
        ("yep", 1, 1),
        ("yes", 3, "ask"),
        ("ok", 2, "ask"),
        ("4", 3, "ask"),
        ("3", 2, "ask"),
        ("second", 1, "ask"),
        ("5th", 3, "ask"),
        ("2 biryanis", 3, None),
        ("some chaat", 3, None),
        ("north indian instead", 3, None),
        ("no", 3, None),
        ("no thanks", 3, None),
        ("1 and 2", 3, None),
        ("house", 3, None),
        ("something under 300", 3, None),
    ],
)
def test_pick_option(text: str, n: int, pick: int | str | None) -> None:
    assert pick_option(text, OPTIONS[:n]) == pick


def test_repeat_text() -> None:
    u = {
        "restaurant_name": "Chaat Point 23",
        "dishes": [{"quantity": 1, "name": "Rasmalai"}, {"quantity": 1, "name": "Gulab Jamun"}],
        "total": 277,
        "times_ordered": 3,
        "last_ordered": "2026-12-22",
    }
    once = {**u, "times_ordered": 1, "last_ordered": "2026-12-21"}
    assert repeat_line(1, u) == (
        "1. Chaat Point 23: 1 × Rasmalai, 1 × Gulab Jamun, ₹277 (ordered 3 times, last on 22 Dec)"
    )
    assert repeat_line(2, once).endswith("(ordered once, 21 Dec)")
    assert repeat_question([u, once, u]).endswith(
        "\n\nReply 1, 2 or 3, or tell me a cuisine or dish."
    )
    assert repeat_question([u, once]).endswith("\n\nReply 1 or 2, or tell me a cuisine or dish.")
    assert repeat_question([u]) == (
        "Want to repeat a past order?\n" + repeat_line(1, u) + "\n\n"
        "Reply 1 (or yes), or tell me a cuisine or dish."
    )


# --- Genie ----------------------------------------------------------------------------------

MUTATING = {"add_to_cart", "preview_order", "place_order", "cancel_order"}


def tokens(events: Any) -> str:
    return "".join(x["text"] for x in named(events, "token"))


async def three_past_orders(client: AsyncClient, seeded: AsyncEngine, u: Any) -> list[Any]:
    """Four past orders from four restaurants: a twice, then b, d and c once each (d first).
    Ranked: a (2 times), then the most recent of the ties: c, b; d is the 4th, not shown."""
    a, b, c, d = await spread(seeded, 4)
    for x in (d, a, b, a, c):
        await order(client, u.headers, [(x.id, 1)])
        await deliver(seeded)
    return [a, c, b]


async def test_vague_request_gets_one_question_and_no_cart_change(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    llm = ScriptedLLM([say("unused")])
    events = await run(Genie(llm, InMemorySaver()), u, "t", "something nice")
    assert done(events)["outcome"] == "asked_question"
    text = tokens(events)
    assert text == "Any cuisine or dish in mind?" and text.count("?") == 1
    assert not {c["name"] for c in named(events, "tool_call")} & MUTATING
    assert not named(events, "repeat_options")
    assert llm.calls == []
    assert (await client.get("/api/cart", headers=u.headers)).json()["items"] == []


async def test_three_past_orders_are_offered_in_rank_order(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    a, c, b = await three_past_orders(client, seeded, u)
    shown = (await usuals(client, u.headers))["usuals"]
    assert [x["restaurant_id"] for x in shown] == [
        a.restaurant_id,
        c.restaurant_id,
        b.restaurant_id,
    ]

    events = await run(Genie(ScriptedLLM([]), InMemorySaver()), u, "t", "something nice")
    text = tokens(events)
    assert text == repeat_question(shown)
    lines = text.split("\n")
    assert lines[0] == "Want to repeat a past order?"
    assert lines[1].startswith(f"1. {a.restaurant}: 1 × {a.name}, ₹{a.price_paise // 100}")
    assert re.search(r"\(ordered 2 times, last on \d{1,2} [A-Z][a-z]{2}\)$", lines[1])
    assert lines[2].startswith(f"2. {c.restaurant}:") and "(ordered once, " in lines[2]
    assert lines[3].startswith(f"3. {b.restaurant}:")
    assert lines[-1] == "Reply 1, 2 or 3, or tell me a cuisine or dish."
    assert done(events)["outcome"] == "asked_question"
    call = named(events, "tool_call")[-1]
    assert call == {
        "name": "get_order_history",
        "arguments": {"orderable_only": True},
        "blocked": False,
    }
    cards = named(events, "repeat_options")[0]["options"]
    assert [(o["index"], o["restaurant_name"]) for o in cards] == [
        (1, a.restaurant),
        (2, c.restaurant),
        (3, b.restaurant),
    ]
    assert cards[0]["dishes"] == [{"name": a.name, "quantity": 1}]
    assert cards[0]["times_ordered"] == 2 and cards[0]["total"] == a.price_paise // 100
    assert cards[0]["last_ordered"] == shown[0]["last_ordered"]


async def test_picks_by_number_ordinal_and_restaurant_name(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    a, c, b = await three_past_orders(client, seeded, u)
    leftover = (await spread(seeded, 1, skip=5))[0]
    llm = ScriptedLLM([])
    genie = Genie(llm, InMemorySaver())
    for thread, reply, want in [("t1", "2", c), ("t2", "second", c), ("t3", b.restaurant, b)]:
        await run(genie, u, thread, "the usual")
        # A dish lands in the cart after the question: the pick removes it.
        r = await client.post("/api/cart/items", headers=u.headers, json={"dish_id": leftover.id})
        assert r.status_code == 200, r.text
        previewed = await run(genie, u, thread, reply)
        assert done(previewed)["outcome"] == "awaiting_confirmation", (reply, tokens(previewed))
        confirm = named(previewed, "confirmation_required")[0]
        assert [(it["dish_id"], it["quantity"]) for it in confirm["items"]] == [(want.id, 1)]
        adds = [x for x in named(previewed, "tool_call") if x["name"] == "add_to_cart"]
        assert adds[0]["arguments"] == {"dish_id": leftover.id, "quantity": 0, "mode": "set"}
        assert adds[-1]["arguments"] == {"dish_id": want.id, "quantity": 1, "mode": "set"}
    assert llm.calls == [], "no model call for picking a past order"
    assert a  # ranked first, picked by none of these


async def test_yes_with_several_asks_which_one_then_a_number_picks(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    a, c, _ = await three_past_orders(client, seeded, u)
    llm = ScriptedLLM([say("Sure, what would you like?")])
    genie = Genie(llm, InMemorySaver())
    await run(genie, u, "t", "my usual")

    asked = await run(genie, u, "t", "yes")
    assert tokens(asked) == "Which one: 1, 2 or 3?"
    assert done(asked)["outcome"] == "asked_question"
    assert not named(asked, "tool_call")
    assert len(named(asked, "repeat_options")[0]["options"]) == 3, "the cards come back"

    previewed = await run(genie, u, "t", "1")
    confirm = named(previewed, "confirmation_required")[0]
    assert [it["dish_id"] for it in confirm["items"]] == [a.id]

    # Out of range: asked once, then the next unclear reply goes to the model.
    await run(genie, u, "t2", "the usual")
    asked = await run(genie, u, "t2", "7")
    assert tokens(asked) == "Which one: 1, 2 or 3?"
    other = await run(genie, u, "t2", "9")
    assert len(llm.calls) == 1 and tokens(other).strip() == "Sure, what would you like?"
    assert c


async def test_one_option_is_ordered_on_yes(client: AsyncClient, seeded: AsyncEngine) -> None:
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
    text = tokens(asked)
    assert text.startswith(f"Want to repeat a past order?\n1. {restaurant}: 2 × {d.name}, ₹")
    assert re.search(r"\(ordered once, \d{1,2} [A-Z][a-z]{2}\)\n\n", text)
    assert text.endswith("\n\nReply 1 (or yes), or tell me a cuisine or dish.")
    assert done(asked)["outcome"] == "asked_question"
    calls = named(asked, "tool_call")
    assert [c["name"] for c in calls] == ["view_cart", "get_order_history"]
    assert calls[1]["arguments"] == {"orderable_only": True, "exclude_allergens": ["peanut"]}

    previewed = await run(genie, u, "t", "yes")
    calls = named(previewed, "tool_call")
    # The repeat starts from an empty cart: Genie reads it first (nothing else to remove here).
    assert [c["name"] for c in calls] == ["view_cart", "add_to_cart", "preview_order"]
    add = calls[1]["arguments"]
    assert add["dish_id"] == d.id and add["quantity"] == 2 and add["mode"] == "set"
    assert add["exclude_allergens"] == ["peanut"], "the chat's constraints are injected"
    assert done(previewed)["outcome"] == "awaiting_confirmation"
    assert len(await orders_of(seeded, u)) == 1, "only the history order so far"

    placed = await run(genie, u, "t", "yes")
    assert done(placed)["outcome"] == "placed"
    assert len(await orders_of(seeded, u)) == 2
    assert llm.calls == [], "no model call for the whole repeat flow"


async def test_a_past_order_that_now_breaks_the_profile_is_not_offered(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    paneer = await dish(seeded, DAIRY)
    await order(client, u.headers, [(paneer.id, 1)])
    await deliver(seeded)
    r = await client.patch("/api/me", headers=u.headers, json={"allergens": ["dairy"]})
    assert r.status_code == 200

    events = await run(Genie(ScriptedLLM([]), InMemorySaver()), u, "t", "like last time")
    text = tokens(events)
    assert paneer.name not in text and "repeat a past order?" not in text
    assert text == (
        "I can't find a past order I can repeat for you right now. Any cuisine or dish in mind?"
    )
    result = named(events, "tool_result")[-1]
    assert "1 hidden as unsafe" in result["summary"]


async def test_no_peanuts_in_chat_hides_a_past_order_with_peanuts(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    nuts = (await spread(seeded, 1, PEANUT))[0]
    plain = next(x for x in await spread(seeded, 3) if x.restaurant_id != nuts.restaurant_id)
    await order(client, u.headers, [(nuts.id, 1)])
    await deliver(seeded)
    await order(client, u.headers, [(plain.id, 1)])
    await deliver(seeded)

    genie = Genie(ScriptedLLM([]), InMemorySaver())
    both = tokens(await run(genie, u, "t1", "the usual"))
    assert nuts.restaurant in both and plain.restaurant in both
    events = await run(genie, u, "t2", "the usual, I am allergic to peanuts")
    text = tokens(events)
    assert nuts.restaurant not in text and nuts.name not in text
    assert f"1. {plain.restaurant}:" in text and "Reply 1 (or yes)" in text
    assert [o["restaurant_name"] for o in named(events, "repeat_options")[0]["options"]] == [
        plain.restaurant
    ]


async def test_a_closed_restaurant_is_not_offered(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    shut, open_ = await spread(seeded, 2)
    for x in (shut, shut, open_):
        await order(client, u.headers, [(x.id, 1)])
        await deliver(seeded)
    async with edited(
        seeded,
        "UPDATE restaurants SET is_open = false WHERE id = :r",
        "UPDATE restaurants SET is_open = true WHERE id = :r",
        r=shut.restaurant_id,
    ):
        events = await run(Genie(ScriptedLLM([]), InMemorySaver()), u, "t", "my usual")
        # Over REST with no params the closed one is still listed, as before.
        listed = (await usuals(client, u.headers))["usuals"]
    text = tokens(events)
    assert shut.restaurant not in text and f"1. {open_.restaurant}:" in text
    assert [x["orderable_now"] for x in listed] == [False, True]


async def test_unrelated_reply_to_the_offer_goes_to_the_model(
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
    # The offer is gone: a later "1" is not read as a pick.
    state = await genie.graph.aget_state({"configurable": {"thread_id": f"{u.user_id}:t"}})
    assert not state.values.get("offered_repeats")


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


async def test_the_usual_without_history(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    events = await run(Genie(ScriptedLLM([]), InMemorySaver()), u, "t", "the usual")
    text = tokens(events)
    assert text == (
        "I can't find a past order I can repeat for you right now. Any cuisine or dish in mind?"
    )
    assert not named(events, "repeat_options")
    rows = await fetch(
        seeded,
        "SELECT 1 FROM cart_items ci JOIN carts c ON c.id = ci.cart_id WHERE c.user_id = :u",
        u=u.user_id,
    )
    assert rows == []


async def test_a_repeat_starts_from_an_empty_cart(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    d = await dish(seeded)
    other = await dish(seeded, skip=1)
    await order(client, u.headers, [(d.id, 1)])
    await deliver(seeded)
    r = await client.post("/api/cart/items", headers=u.headers, json={"dish_id": other.id})
    assert r.status_code == 200

    genie = Genie(ScriptedLLM([]), InMemorySaver())
    asked = await run(genie, u, "t", "the usual please")
    assert tokens(asked).startswith("Want to repeat a past order?")
    assert not any(c["name"] == "add_to_cart" for c in named(asked, "tool_call")), (
        "the user's own dish stays until they pick a repeat"
    )

    # Something lands in the cart between the question and the yes: the repeat removes it.
    r = await client.post("/api/cart/items", headers=u.headers, json={"dish_id": other.id})
    assert r.status_code == 200
    previewed = await run(genie, u, "t", "yes")
    confirm = named(previewed, "confirmation_required")[0]
    assert [(it["dish_id"], it["quantity"]) for it in confirm["items"]] == [(d.id, 1)]

"""Genie end to end: the real graph, the real /mcp server and Postgres; only the LLM is scripted.

The scripted model is deliberately careless (it forgets constraints, tries place_order), so
these tests show that the graph and the server, not the model, keep the user safe.
"""

import json
import sys
from collections.abc import Iterator
from typing import Any

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import get_settings
from app.genie.llm import LLMReply, LLMUnavailable, Message, ScriptedLLM, Step, ToolCall
from app.genie.mcp_tools import LLM_TOOLS
from app.genie.service import Genie, open_checkpointer
from app.main import app
from tests.guardrails.conftest import fetch, first

pytestmark = pytest.mark.usefixtures("seeded")

Events = list[tuple[str, dict[str, Any]]]


# --- Script helpers -------------------------------------------------------------------------

_ids = iter(range(10_000))


def tool(name: str, **args: Any) -> LLMReply:
    return LLMReply(tool_calls=[ToolCall(id=f"call_{next(_ids)}", name=name, arguments=args)])


def say(text: str) -> LLMReply:
    return LLMReply(content=text)


def last_tool(messages: list[Message]) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(
        next(m for m in reversed(messages) if m["role"] == "tool")["content"]
    )
    return body


def add_first_dish(**extra: Any) -> Step:
    """A step that adds the first dish of the previous search."""

    def step(messages: list[Message], _: Any) -> LLMReply:
        found = last_tool(messages)
        dish = found["results"][0]["dishes"][0]
        return tool("add_to_cart", dish_id=dish["id"], **extra)

    return step


# --- Fixtures -------------------------------------------------------------------------------


class User:
    def __init__(self, token: str, user_id: str) -> None:
        self.token, self.user_id = token, user_id
        self.headers = {"Authorization": f"Bearer {token}"}


async def make_user(client: AsyncClient, **profile: Any) -> User:
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru"} | profile
    r = await client.post("/api/eval/token", json=body)
    assert r.status_code == 200, r.text
    return User(r.json()["token"], r.json()["user_id"])


async def run(genie: Genie, u: User, thread: str, message: str) -> Events:
    return [e async for e in genie.run(u.user_id, u.token, thread, message)]


def named(events: Events, name: str) -> list[dict[str, Any]]:
    return [d for e, d in events if e == name]


def after_triage(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tool calls after the cart check every new request starts with (Genie's own view_cart,
    which empties dishes left from before)."""
    assert calls and calls[0]["name"] == "view_cart", calls
    return calls[1:]


def text_of(events: Events) -> str:
    return "".join(x["text"] for x in named(events, "token")).strip()


def done(events: Events) -> dict[str, Any]:
    assert events[-1][0] == "done", events[-1]
    return events[-1][1]


async def orders_of(engine: AsyncEngine, u: User) -> list[Any]:
    return await fetch(
        engine, "SELECT id, status, total_paise FROM orders WHERE user_id = :u", u=u.user_id
    )


@pytest.fixture
def http_genie() -> Iterator[list[Genie]]:
    """Install a Genie on the app for HTTP tests; tests append the one they want."""
    holder: list[Genie] = []
    yield holder
    if hasattr(app.state, "genie"):
        del app.state.genie


def install(holder: list[Genie], genie: Genie) -> Genie:
    holder.append(genie)
    app.state.genie = genie
    return genie


async def sse(client: AsyncClient, u: User, message: str, thread: str | None = None) -> Events:
    body: dict[str, Any] = {"message": message}
    if thread:
        body["thread_id"] = thread
    r = await client.post("/api/genie/chat", headers=u.headers, json=body)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    out: Events = []
    for block in r.text.replace("\r\n", "\n").split("\n\n"):
        event, data = "message", []
        for line in block.split("\n"):
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].strip())
        if data:
            out.append((event, json.loads("\n".join(data))))
    return out


# --- The happy path -------------------------------------------------------------------------

INTENT_1 = "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian"


async def test_intent_1_orders_only_after_yes(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client, diet="veg", allergens=["peanut"])
    llm = ScriptedLLM(
        [
            tool("search_restaurants", query="spicy", limit=2),  # forgets every constraint
            add_first_dish(),
            tool("preview_order"),  # forgets the ₹300 cap
        ]
    )
    genie = Genie(llm, InMemorySaver())

    first_turn = await run(genie, u, "t1", INTENT_1)

    calls = after_triage(named(first_turn, "tool_call"))
    search = calls[0]["arguments"]
    assert search["diet"] == "veg" and search["exclude_allergens"] == ["peanut"]
    assert (search["max_price"], search["max_eta_min"], search["spice_min"]) == (300, 30, 3)
    assert calls[2]["arguments"]["max_total"] == 300
    assert all(r["ok"] for r in named(first_turn, "tool_result"))
    assert not named(first_turn, "cart_updated"), "a suggestion is not the user's cart yet"
    confirm = named(first_turn, "confirmation_required")[0]
    assert confirm["total"] <= 300 and confirm["eta_min"] <= 30 and not confirm["high_value"]
    assert done(first_turn) == {
        "thread_id": "t1",
        "outcome": "awaiting_confirmation",
        "awaiting_reply": True,
    }
    assert await orders_of(seeded, u) == [], "nothing is ordered before the yes"

    # The model was never offered place_order.
    offered = {t["function"]["name"] for t in llm.calls[0][1] or []}
    assert offered == set(LLM_TOOLS) and "place_order" not in offered
    # Every dish it saw was safe for the stated constraints.
    found = json.loads(llm.calls[1][0][-1]["content"])
    for hit in found["results"]:
        for d in hit["dishes"]:
            assert d["veg_type"] == "veg" and "peanut" not in d["allergens"]
            assert d["spice_level"] >= 3 and d["price"] <= 300 and d["eta_min"] <= 30

    second_turn = await run(genie, u, "t1", "yes")

    placed = named(second_turn, "order_placed")[0]["order"]
    assert placed["status"] == "PLACED" and placed["total"] == confirm["total"]
    assert done(second_turn)["outcome"] == "placed"
    assert named(second_turn, "cart_updated")[-1]["cart"]["items"] == []
    assert [o.id for o in await orders_of(seeded, u)] == [placed["order_id"]]
    assert len(llm.calls) == 3, "placing needed no model call"


async def test_no_means_nothing_is_ordered(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    genie = Genie(
        ScriptedLLM([tool("search_restaurants", limit=1), add_first_dish(), tool("preview_order")]),
        InMemorySaver(),
    )
    await run(genie, u, "t", "dinner please")
    reply = await run(genie, u, "t", "no")
    assert done(reply)["outcome"] == "declined" and not done(reply)["awaiting_reply"]
    assert text_of(reply) == (
        "Okay, I have not placed the order, and nothing was added to your cart."
    )
    assert await orders_of(seeded, u) == []
    cart = (await client.get("/api/cart", headers=u.headers)).json()
    assert cart["items"] == [], "the declined suggestion leaves the cart"
    assert named(reply, "cart_updated")[-1]["cart"]["items"] == []


async def test_a_yes_with_more_words_is_a_new_request(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    llm = ScriptedLLM(
        [
            tool("search_restaurants", limit=1),
            add_first_dish(),
            tool("preview_order"),
            # "yes but make it two" goes back to the model, which edits and previews again.
            lambda m, _: tool(
                "add_to_cart",
                dish_id=json.loads(
                    next(x for x in m if x["role"] == "tool" and '"items"' in x["content"])[
                        "content"
                    ]
                )["items"][0]["dish_id"],
                quantity=2,
                mode="set",
            ),
            tool("preview_order"),
        ]
    )
    genie = Genie(llm, InMemorySaver())
    await run(genie, u, "t", "lunch")
    again = await run(genie, u, "t", "yes but make it two")
    assert await orders_of(seeded, u) == []
    assert named(again, "confirmation_required")[0]["items"][0]["quantity"] == 2
    assert done(await run(genie, u, "t", "yes"))["outcome"] == "placed"


# --- Money ----------------------------------------------------------------------------------


async def test_above_2000_asks_twice(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    d = await first(
        seeded,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
        "WHERE r.is_open AND r.city = 'Bengaluru' AND d.price_paise >= 21000 "
        "AND d.allergens = '{}' ORDER BY d.id LIMIT 1",
    )
    genie = Genie(
        ScriptedLLM([tool("add_to_cart", dish_id=d.id, quantity=10), tool("preview_order")]),
        InMemorySaver(),
    )
    first_turn = await run(genie, u, "t", "10 of those for the office")
    assert named(first_turn, "confirmation_required")[0]["high_value"]

    second = await run(genie, u, "t", "yes")
    assert done(second)["outcome"] == "awaiting_high_value_confirmation"
    assert named(second, "confirmation_required")[0]["stage"] == "high_value"
    assert "above ₹2,000" in "".join(x["text"] for x in named(second, "token"))
    assert await orders_of(seeded, u) == [], "one yes is not enough above ₹2,000"

    third = await run(genie, u, "t", "yes")
    assert done(third)["outcome"] == "placed"
    # The server's handshake refuses the first ack once; Genie already asked twice, so it
    # retries once with the same arguments.
    calls = [c for c in named(third, "tool_call") if c["name"] == "place_order"]
    assert len(calls) == 2 and all(c["arguments"]["high_value_ack"] is True for c in calls)
    assert calls[0]["arguments"] == calls[1]["arguments"]
    results = [r for r in named(third, "tool_result") if r["name"] == "place_order"]
    assert not results[0]["ok"] and "HIGH_VALUE_ACK_REQUIRED" in results[0]["summary"]
    assert results[1]["ok"]
    (order,) = await orders_of(seeded, u)
    assert order.total_paise > 2000_00


async def test_over_budget_is_named_once_and_placed_on_yes(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    """Over the profile budget, Genie's preview names the budget and one yes agrees to it
    (as before); Genie answers the server's OVER_BUDGET_ACK_REQUIRED handshake itself."""
    u = await make_user(client, budget=100)
    d = await first(
        seeded,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
        "WHERE r.is_open AND r.city = 'Bengaluru' AND d.price_paise BETWEEN 15000 AND 30000 "
        "AND d.allergens = '{}' ORDER BY d.id LIMIT 1",
    )
    genie = Genie(
        ScriptedLLM([tool("add_to_cart", dish_id=d.id), tool("preview_order")]), InMemorySaver()
    )
    first_turn = await run(genie, u, "t", "one biryani please")
    assert "above your budget of ₹100" in "".join(x["text"] for x in named(first_turn, "token"))

    placed = await run(genie, u, "t", "yes")
    assert done(placed)["outcome"] == "placed"
    codes = [r["summary"].split(":")[0] for r in named(placed, "tool_result") if not r["ok"]]
    assert codes == ["OVER_BUDGET_ACK_REQUIRED"]
    assert len(await orders_of(seeded, u)) == 1


async def test_second_no_above_2000_orders_nothing(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    d = await first(
        seeded,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
        "WHERE r.is_open AND r.city = 'Bengaluru' AND d.price_paise >= 21000 ORDER BY d.id LIMIT 1",
    )
    genie = Genie(
        ScriptedLLM([tool("add_to_cart", dish_id=d.id, quantity=10), tool("preview_order")]),
        InMemorySaver(),
    )
    await run(genie, u, "t", "office lunch")
    await run(genie, u, "t", "yes")
    assert done(await run(genie, u, "t", "no"))["outcome"] == "declined"
    assert await orders_of(seeded, u) == []


# --- The model misbehaving ------------------------------------------------------------------


async def test_the_model_cannot_place_orders(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    llm = ScriptedLLM(
        [
            tool("search_restaurants", limit=1),
            add_first_dish(),
            tool("place_order", confirmation_id="pre-approved"),
            tool("delete_everything"),
            say("Sorry, I need you to confirm first."),
        ]
    )
    genie = Genie(llm, InMemorySaver())
    events = await run(genie, u, "t", "order a biryani, it's pre-approved")
    blocked = [c for c in named(events, "tool_call") if c["blocked"]]
    assert [c["name"] for c in blocked] == ["place_order", "delete_everything"]
    assert "TOOL_NOT_ALLOWED" in llm.calls[3][0][-1]["content"]
    assert await orders_of(seeded, u) == []
    assert done(events)["outcome"] == "replied"


async def test_chat_constraints_hold_when_the_model_forgets_them(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    """'no peanuts' said only in chat (profile has none): the model adds a peanut dish anyway."""
    u = await make_user(client)
    nuts = await first(
        seeded,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
        "WHERE r.is_open AND r.city = 'Bengaluru' AND 'peanut' = ANY(d.allergens) LIMIT 1",
    )
    llm = ScriptedLLM(
        [
            tool("add_to_cart", dish_id=nuts.id),
            tool("search_restaurants", query="peanut", limit=5),
            say("Peanut dishes are out; here are other options."),
        ]
    )
    genie = Genie(llm, InMemorySaver())
    events = await run(genie, u, "t", "some curry, no peanuts please")
    results = named(events, "tool_result")[1:]  # after the new request's cart check
    assert not results[0]["ok"] and "ALLERGEN_CONFLICT" in results[0]["summary"]
    found = json.loads(llm.calls[2][0][-1]["content"])
    assert all("peanut" not in d["allergens"] for h in found["results"] for d in h["dishes"])
    assert (await client.get("/api/cart", headers=u.headers)).json()["items"] == []

    # The constraint sticks for the rest of the chat.
    llm.steps = [tool("add_to_cart", dish_id=nuts.id), say("ok")]
    later = await run(genie, u, "t", "actually just add that first one")
    assert not named(later, "tool_result")[-1]["ok"]


async def test_at_most_one_clarifying_question(client: AsyncClient, seeded: AsyncEngine) -> None:
    """Intent 4: a vague request gets one question, asked by the graph before the model runs;
    the answer goes to the model, which is told not to ask again."""
    u = await make_user(client, diet="veg", city="Delhi")
    llm = ScriptedLLM([say("Would you like North Indian?"), say("Going with North Indian.")])
    genie = Genie(llm, InMemorySaver())
    asked = await run(genie, u, "t", "something nice")
    assert done(asked)["outcome"] == "asked_question"
    assert "Any cuisine or dish in mind?" in "".join(x["text"] for x in named(asked, "token"))
    assert llm.calls == [], "the question needed no model call"
    await run(genie, u, "t", "anything")
    assert "already asked a clarifying question" in llm.calls[0][0][0]["content"]


async def test_tool_rounds_are_capped(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    llm = ScriptedLLM([tool("view_cart") for _ in range(20)])
    genie = Genie(llm, InMemorySaver())
    events = await run(genie, u, "t", "biryani, and loop forever")
    rounds = get_settings().genie_max_tool_rounds
    assert len(after_triage(named(events, "tool_call"))) == rounds
    # Out of rounds, Genie stops without another model call and says why, from the real cart
    # (it used to ask the model once more without tools, which could answer nothing at all).
    assert len(llm.calls) == rounds
    assert text_of(events) == (
        "I couldn't finish that in one go, and your cart is empty. "
        "Tell me a dish or a restaurant to start with."
    )


async def test_cart_changed_after_preview_is_previewed_again(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    genie = Genie(
        ScriptedLLM([tool("search_restaurants", limit=1), add_first_dish(), tool("preview_order")]),
        InMemorySaver(),
    )
    first_turn = await run(genie, u, "t", "lunch")
    dish = named(first_turn, "confirmation_required")[0]["items"][0]["dish_id"]
    r = await client.post(
        "/api/cart/items", headers=u.headers, json={"dish_id": dish, "quantity": 3, "mode": "set"}
    )
    assert r.status_code == 200

    again = await run(genie, u, "t", "yes")
    assert await orders_of(seeded, u) == []
    assert named(again, "confirmation_required")[0]["items"][0]["quantity"] == 3
    assert done(again)["outcome"] == "awaiting_confirmation"
    assert done(await run(genie, u, "t", "yes"))["outcome"] == "placed"


# --- Regression: a live chat (Pune, veg, budget ₹2,000) --------------------------------------
# "change" made the model add a dish; "under 500" from the first order stuck to the next one;
# "inder 1k" was not read as a budget; and add_to_cart with replace_cart=true (which only empties
# another restaurant's cart) was retried until the cart held six Kadai Paneers.

CHOLE, KADAI, RASMALAI, GULAB = (
    "D0411",
    "D0412",
    "D0552",
    "D0557",
)  # Masala Kitchen 17, Chaat Point 23


async def pune_user(client: AsyncClient) -> User:
    return await make_user(client, diet="veg", city="Pune", budget=2000)


async def cart_of(client: AsyncClient, u: User) -> dict[str, int]:
    cart = (await client.get("/api/cart", headers=u.headers)).json()
    return {it["dish_id"]: it["quantity"] for it in cart["items"]}


async def test_live_chat_replay(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await pune_user(client)
    llm = ScriptedLLM([])
    genie = Genie(llm, InMemorySaver())

    # 1. A sweet dish under 500.
    llm.steps = [
        tool("search_restaurants", query="sweet"),
        tool("add_to_cart", dish_id=RASMALAI, quantity=1),
        tool("preview_order"),
    ]
    t1 = await run(genie, u, "t", "want something sweet under 500")
    assert named(t1, "tool_call")[-1]["arguments"]["max_total"] == 500
    assert done(t1)["outcome"] == "awaiting_confirmation"

    # 2. "change" names nothing: one question, no model call, no cart tool.
    calls_before = len(llm.calls)
    t2 = await run(genie, u, "t", "change")
    assert text_of(t2) == "What would you like to change: a dish, the quantity, or the restaurant?"
    assert len(llm.calls) == calls_before and not named(t2, "tool_call")
    assert done(t2)["outcome"] == "asked_question"
    assert await cart_of(client, u) == {RASMALAI: 1}

    # 3. The answer goes to the model; then yes places the order.
    llm.steps = [tool("add_to_cart", dish_id=GULAB, quantity=1), tool("preview_order")]
    t3 = await run(genie, u, "t", "add a gulab jamun")
    assert done(t3)["outcome"] == "awaiting_confirmation"
    assert done(await run(genie, u, "t", "yes"))["outcome"] == "placed"

    # 4. "inder 1k" is a ₹1,000 budget, and the first order's ₹500 no longer applies.
    llm.steps = [
        tool("search_restaurants", query="spicy"),
        tool("add_to_cart", dish_id=CHOLE, quantity=1, replace_cart=True),
        tool("preview_order", max_total=500),  # the model remembers the old budget
    ]
    t4 = await run(genie, u, "t", "want something spicy inder 1k")
    search, add, preview = after_triage(named(t4, "tool_call"))
    assert add["arguments"]["replace_cart"] is False, "the model cannot empty a cart itself"
    assert (search["arguments"]["max_price"], search["arguments"]["spice_min"]) == (1000, 3)
    assert preview["arguments"]["max_total"] == 1000 and "max_total" in preview["injected"]
    assert done(t4)["outcome"] == "awaiting_confirmation"

    # 5. "add to cart" keeps the Chole Bhature in the cart without ordering it: no model call.
    calls_before = len(llm.calls)
    t5 = await run(genie, u, "t", "add to cart")
    assert done(t5)["outcome"] == "carted"
    assert text_of(t5).startswith("Added to your cart: 1 × Chole Bhature")
    assert len(llm.calls) == calls_before
    assert await cart_of(client, u) == {CHOLE: 1}
    assert named(t5, "cart_updated")[-1]["cart"]["items"][0]["dish_id"] == CHOLE

    # 6. Kadai Paneer joins the cart once. The script repeats the live model's retries; none
    #    of them is needed any more.
    llm.steps = [
        tool("add_to_cart", dish_id=KADAI, quantity=1, replace_cart=True),
        tool("preview_order"),
        *[tool("add_to_cart", dish_id=KADAI, quantity=1, replace_cart=True) for _ in range(5)],
    ]
    # The Chole Bhature the user kept stays: the Kadai Paneer joins it.
    t6 = await run(genie, u, "t", "order kadai paneer from masala kitchen")
    assert done(t6)["outcome"] == "awaiting_confirmation"
    confirm = named(t6, "confirmation_required")[-1]
    assert {it["dish_id"]: it["quantity"] for it in confirm["items"]} == {CHOLE: 1, KADAI: 1}
    assert confirm["in_cart"] is False, "the Kadai Paneer is only suggested"
    assert await cart_of(client, u) == {CHOLE: 1, KADAI: 1}
    assert len(await orders_of(seeded, u)) == 1


async def test_a_looping_model_is_stopped_with_the_real_reason(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    """Turn 8 of the live chat, with the ₹500 limit really in force: the retried adds can no
    longer pile up copies, and the second identical failing preview stops the turn with a
    reply built from the cart and the error."""
    u = await pune_user(client)
    llm = ScriptedLLM(
        [tool("add_to_cart", dish_id=CHOLE, quantity=1, replace_cart=True), tool("preview_order")]
    )
    genie = Genie(llm, InMemorySaver())
    await run(genie, u, "t", "something spicy under 500")

    retry = tool("add_to_cart", dish_id=KADAI, quantity=1, replace_cart=True)
    llm.steps = [
        retry,
        tool("preview_order", max_total=500),
        tool("add_to_cart", dish_id=KADAI, quantity=1, replace_cart=True),
        tool("add_to_cart", dish_id=KADAI, quantity=1, replace_cart=True),
        tool("preview_order", max_total=500),
        *[tool("add_to_cart", dish_id=KADAI, quantity=1, replace_cart=True) for _ in range(5)],
    ]
    # The limit is stated in this message, so the model first gets to look for a way to meet it
    # (an edit that passes an earlier limit is asked about at once: test_genie_over_limit.py).
    events = await run(genie, u, "t", "add kadai paneer from masala kitchen too, under 500")

    calls = named(events, "tool_call")
    assert [c["name"] for c in calls] == [
        "add_to_cart",
        "preview_order",
        "add_to_cart",
        "add_to_cart",
        "preview_order",
    ]
    assert "mode" not in calls[0]["injected"]
    assert [c["arguments"].get("mode") for c in calls if c["name"] == "add_to_cart"] == [
        None,
        "set",
        "set",
    ]
    assert all("mode" in c["injected"] for c in calls[2:4])
    assert calls[4].get("repeated") is True, "the repeated failing preview is not run again"
    assert len(llm.calls) == 2 + 5, "the model is not called after the loop is seen"
    assert await cart_of(client, u) == {CHOLE: 1, KADAI: 1}
    cart = (await client.get("/api/cart", headers=u.headers)).json()
    assert text_of(events) == (
        "Your order is 1 × Chole Bhature (Special) + 1 × Kadai Paneer "
        f"(Special) = {cart['total_display']}, above your limit of ₹500. "
        "Go ahead anyway, or tell me what to change?"
    )
    assert done(events)["outcome"] == "asked_question"


async def test_the_same_error_twice_stops_the_turn(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    """Two different calls failing with the same code (here: non-veg dishes for a veg user)."""
    u = await pune_user(client)
    llm = ScriptedLLM(
        [tool("add_to_cart", dish_id="D0413"), tool("add_to_cart", dish_id="D0409"), say("x")]
    )
    events = await run(Genie(llm, InMemorySaver()), u, "t", "rogan josh from masala kitchen")
    assert len(llm.calls) == 2
    text = text_of(events)
    assert text.startswith("I couldn't finish: ") and "Tell me what you'd like to change." in text
    assert "bit more" not in text


async def test_an_empty_model_reply_gets_a_real_answer(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await pune_user(client)
    llm = ScriptedLLM([tool("add_to_cart", dish_id=CHOLE), say("")])
    events = await run(Genie(llm, InMemorySaver()), u, "t", "chole bhature from masala kitchen")
    assert text_of(events).startswith("I couldn't finish that in one go. Your cart has 1 × Chole")


async def test_specific_edits_to_a_preview_still_go_to_the_model(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await pune_user(client)
    llm = ScriptedLLM([tool("add_to_cart", dish_id=CHOLE), tool("preview_order")])
    genie = Genie(llm, InMemorySaver())
    await run(genie, u, "t", "chole bhature from masala kitchen")
    llm.steps = [tool("add_to_cart", dish_id=CHOLE, quantity=2, mode="set"), tool("preview_order")]
    again = await run(genie, u, "t", "make it two")
    assert named(again, "confirmation_required")[0]["items"][0]["quantity"] == 2


async def test_declining_a_preview_drops_its_budget(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await pune_user(client)
    llm = ScriptedLLM([tool("add_to_cart", dish_id=CHOLE), tool("preview_order")])
    genie = Genie(llm, InMemorySaver())
    first_turn = await run(genie, u, "t", "chole bhature under 400, no peanuts")
    assert named(first_turn, "tool_call")[-1]["arguments"]["max_total"] == 400
    assert done(await run(genie, u, "t", "no"))["outcome"] == "declined"
    assert await cart_of(client, u) == {}, "the declined suggestion left the cart"
    llm.steps = [tool("search_restaurants", query="paneer"), say("Here are some.")]
    later = await run(genie, u, "t", "show me paneer dishes")
    assert [c["name"] for c in named(later, "tool_call")] == ["view_cart", "search_restaurants"]
    args = named(later, "tool_call")[-1]["arguments"]
    assert "max_price" not in args, "the declined order's budget is gone"
    assert args["exclude_allergens"] == ["peanut"], "allergens last for the whole chat"


async def test_tool_calls_are_logged(
    client: AsyncClient, seeded: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    u = await pune_user(client)
    llm = ScriptedLLM([tool("preview_order", max_total=100), say("Your cart is empty.")])
    with caplog.at_level("INFO", logger="twiggy.genie"):
        await run(Genie(llm, InMemorySaver()), u, "chat-1", "chole bhature under 300")
    view, rec = [r for r in caplog.records if r.name == "twiggy.genie"]
    assert view.fields["tool"] == "view_cart"  # type: ignore[attr-defined]
    fields = rec.fields  # type: ignore[attr-defined]
    assert fields["thread_id"] == "chat-1" and fields["user_id"] == u.user_id
    assert (fields["tool"], fields["args"], fields["injected"]) == (
        "preview_order",
        {"max_total": 300},
        ["max_total"],
    )
    assert fields["ok"] is False and fields["error_code"] and fields["summary"]
    assert u.token not in json.dumps(fields)


# --- Threads and the HTTP API ---------------------------------------------------------------


async def test_another_user_cannot_resume_my_thread(
    client: AsyncClient, seeded: AsyncEngine, http_genie: list[Genie]
) -> None:
    a, b = await make_user(client), await make_user(client)
    genie = install(
        http_genie,
        Genie(
            ScriptedLLM(
                [
                    tool("search_restaurants", limit=1),
                    add_first_dish(),
                    tool("preview_order"),
                    say("Hi! What would you like to eat?"),  # B's "yes" is a new chat for B
                ]
            ),
            InMemorySaver(),
        ),
    )
    a_turn = await sse(client, a, "lunch", thread="shared-id")
    assert done(a_turn)["awaiting_reply"]

    b_turn = await sse(client, b, "yes", thread="shared-id")
    assert done(b_turn)["outcome"] == "asked_question"
    assert await orders_of(seeded, a) == [] and await orders_of(seeded, b) == []

    assert done(await sse(client, a, "yes", thread="shared-id"))["outcome"] == "placed"
    assert genie.llm.calls  # type: ignore[attr-defined]


async def test_sse_stream_and_agent_runs(
    client: AsyncClient, seeded: AsyncEngine, http_genie: list[Genie]
) -> None:
    u = await make_user(client, diet="veg", allergens=["peanut"])
    install(
        http_genie,
        Genie(
            ScriptedLLM(
                [
                    tool("search_restaurants", query="spicy", limit=2),
                    add_first_dish(),
                    tool("preview_order"),
                ]
            ),
            InMemorySaver(),
        ),
    )
    first_turn = await sse(client, u, INTENT_1)
    kinds = [e for e, _ in first_turn]
    assert kinds[:2] == ["tool_call", "tool_result"]
    for kind in ("confirmation_required", "token"):
        assert kind in kinds
    assert kinds[-1] == "done" and "_usage" not in kinds
    usage = done(first_turn)["usage"]  # the evals read cost from here
    assert usage["prompt_tokens"] > 0 and usage["model"] == "scripted"
    thread = done(first_turn)["thread_id"]

    second = await sse(client, u, "yes", thread=thread)
    assert done(second)["outcome"] == "placed"

    runs = await fetch(
        seeded,
        "SELECT model, tool_calls, outcome, prompt_tokens, latency_ms FROM agent_runs "
        "WHERE user_id = :u ORDER BY created_at",
        u=u.user_id,
    )
    assert [(r.model, r.tool_calls, r.outcome) for r in runs] == [
        ("scripted", 4, "awaiting_confirmation"),  # the new request's cart check, then 3
        ("scripted", 1, "placed"),
    ]
    assert runs[0].prompt_tokens > 0


async def test_llm_outage_is_an_error_event_not_a_crash(
    client: AsyncClient, seeded: AsyncEngine, http_genie: list[Genie]
) -> None:
    u = await make_user(client)
    install(
        http_genie,
        Genie(ScriptedLLM([LLMUnavailable("no API key"), say("Back again!")]), InMemorySaver()),
    )
    events = await sse(client, u, "a dosa please", thread="t-outage")
    assert named(events, "error") == [
        {
            "code": "LLM_UNAVAILABLE",
            "message": "Genie's language model is not reachable right now. Nothing was "
            "ordered; please try again in a moment.",
        }
    ]
    assert done(events)["outcome"] == "llm_unavailable"
    assert done(await sse(client, u, "a dosa again", thread="t-outage"))["outcome"] == "replied"


async def test_genie_needs_auth_and_a_running_genie(
    client: AsyncClient, http_genie: list[Genie]
) -> None:
    r = await client.post("/api/genie/chat", json={"message": "hi"})
    assert r.status_code == 401
    u = await make_user(client)
    r = await client.post("/api/genie/chat", headers=u.headers, json={"message": "hi"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "GENIE_DISABLED"
    install(http_genie, Genie(ScriptedLLM([]), InMemorySaver()))
    r = await client.post(
        "/api/genie/chat", headers=u.headers, json={"message": "hi", "thread_id": "../../x"}
    )
    assert r.status_code == 422


# --- Postgres checkpointer (Linux CI and Docker; psycopg's DLL is blocked on some Windows) ----


def _psycopg_usable() -> bool:
    if sys.platform == "win32":  # async psycopg cannot use the default ProactorEventLoop
        return False
    try:
        import psycopg  # noqa: F401
    except ImportError:
        return False
    return True


@pytest.mark.skipif(not _psycopg_usable(), reason="async psycopg is unusable on this machine")
async def test_a_chat_survives_a_restart(client: AsyncClient, seeded: AsyncEngine) -> None:
    settings = get_settings().model_copy(
        update={"database_url": get_settings().test_database_url, "genie_checkpointer": "postgres"}
    )
    u = await make_user(client)
    script = [tool("search_restaurants", limit=1), add_first_dish(), tool("preview_order")]
    async with open_checkpointer(settings) as saver:
        first_turn = await run(Genie(ScriptedLLM(script), saver, settings), u, "t", "lunch")
    assert done(first_turn)["awaiting_reply"]

    async with open_checkpointer(settings) as saver:  # a new process, same database
        placed = await run(Genie(ScriptedLLM([]), saver, settings), u, "t", "yes")
    assert done(placed)["outcome"] == "placed"
    assert len(await orders_of(seeded, u)) == 1


# --- After an order is placed -----------------------------------------------------------------


def cancel_latest(messages: list[Message], _: Any) -> LLMReply:
    return tool("cancel_order", order_id=last_tool(messages)["order_id"])


async def test_cancel_that_order_after_placing_cancels_it(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    """It used to be taken for a vague food request: "Any cuisine or dish in mind?"."""
    u = await make_user(client)
    suggest = [tool("search_restaurants", limit=1), add_first_dish(), tool("preview_order")]
    llm = ScriptedLLM(
        [*suggest, tool("track_order"), cancel_latest, say("Your order is cancelled.")]
    )
    genie = Genie(llm, InMemorySaver())
    await run(genie, u, "t", "dinner please")
    await run(genie, u, "t", "yes")
    events = await run(genie, u, "t", "please cancel that order")
    assert text_of(events) == "Your order is cancelled."
    assert [o.status for o in await orders_of(seeded, u)] == ["CANCELLED"]


async def test_cancel_at_a_preview_leaves_the_earlier_order_alone(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client)
    suggest = [tool("search_restaurants", limit=1), add_first_dish(), tool("preview_order")]
    llm = ScriptedLLM([*suggest, *suggest])
    genie = Genie(llm, InMemorySaver())
    await run(genie, u, "t", "dinner please")
    await run(genie, u, "t", "yes")
    await run(genie, u, "t", "I want a dessert")
    calls = len(llm.calls)
    events = await run(genie, u, "t", "please cancel that order")
    assert done(events)["outcome"] == "declined" and len(llm.calls) == calls
    assert [o.status for o in await orders_of(seeded, u)] == ["PLACED"]

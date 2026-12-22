"""Genie and dishes already in the cart, chat-stated restrictions at preview, and per-order
limits. The real graph, /mcp server and Postgres; only the LLM is scripted.

Regression (a live Pune chat): the cart still held Pani Puri and Dabeli (peanut) from earlier.
"Something spicy under ₹300 that arrives in 30 minutes, no peanuts" found nothing; then "want
something tangy under 300" carried the old 30 minutes and spice into its searches, the model
loosened them itself (₹500, 120 min, include_unsafe), and the preview showed the leftover
Dabeli although the user had excluded peanuts.
"""

from typing import Any

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine

from app.genie.llm import ScriptedLLM
from app.genie.service import Genie
from tests.test_genie import (
    CHOLE,
    KADAI,
    RASMALAI,
    User,
    cart_of,
    done,
    named,
    orders_of,
    pune_user,
    run,
    say,
    text_of,
    tool,
)

pytestmark = pytest.mark.usefixtures("seeded")

PANI_PURI, DABELI = "D1920", "D1924"  # Green Cafe 77, Pune; Dabeli contains peanut and gluten


async def put(client: AsyncClient, u: User, *dish_ids: str) -> None:
    """Dishes added outside this chat (the web app, an earlier chat)."""
    for d in dish_ids:
        r = await client.post("/api/cart/items", headers=u.headers, json={"dish_id": d})
        assert r.status_code == 200, r.text


def names(events: Any) -> list[str]:
    return [c["name"] for c in named(events, "tool_call")]


async def test_tangy_chat_replay(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await pune_user(client)
    await put(client, u, PANI_PURI, DABELI)
    llm = ScriptedLLM([])
    genie = Genie(llm, InMemorySaver())

    # 1. A new request: the leftover dishes are cleared first, and the reply says so.
    llm.steps = [
        tool("search_restaurants", query="spicy"),
        say(
            "I couldn't find any spicy dishes under ₹300 that arrive within 30 minutes. "
            "Would you like a slightly longer delivery time, or something else?"
        ),
    ]
    first_message = "Something spicy under ₹300 that arrives in 30 minutes, no peanuts"
    t1 = await run(genie, u, "t", first_message)
    assert names(t1) == ["view_cart", "add_to_cart", "add_to_cart", "search_restaurants"]
    assert text_of(t1).startswith(
        "I cleared 1 × Pani Puri (Special), 1 × Dabeli (Special) left in your cart from before."
    )
    assert await cart_of(client, u) == {}
    search = named(t1, "tool_call")[-1]["arguments"]
    assert (search["max_price"], search["max_eta_min"], search["spice_min"]) == (300, 30, 3)
    assert done(t1)["outcome"] == "asked_question"

    # The live state at turn 2: the same two dishes in the cart.
    await put(client, u, PANI_PURI, DABELI)

    # 2. "want something tangy under 300" is a new request (no preview was pending): the cart
    #    is emptied again, the old 30 minutes and spice are gone, ₹300 and "no peanuts" hold,
    #    and the model cannot loosen them.
    llm.steps = [
        tool(
            "search_restaurants",
            query="tangy",
            max_price=500,
            max_eta_min=120,
            include_unsafe=True,
        ),
        tool("add_to_cart", dish_id=PANI_PURI),
        tool("add_to_cart", dish_id=PANI_PURI, mode="set", quantity=1),
        tool("preview_order", max_total=300),
    ]
    t2 = await run(genie, u, "t", "want something tangy under 300")
    assert names(t2)[:3] == ["view_cart", "add_to_cart", "add_to_cart"]
    assert text_of(t2).startswith(
        "I cleared 1 × Pani Puri (Special), 1 × Dabeli (Special) left in your cart from before."
    )
    calls = named(t2, "tool_call")
    search = calls[3]
    assert search["name"] == "search_restaurants"
    args = search["arguments"]
    assert args["max_price"] == 300, "the model's ₹500 is clamped to the stated ₹300"
    assert args["include_unsafe"] is False
    assert args["max_eta_min"] == 120, "no time limit was stated for this request"
    assert "spice_min" not in args, "turn 1's 'spicy' belonged to turn 1's request"
    assert args["exclude_allergens"] == ["peanut"], "chat allergens last for the whole chat"
    assert {"max_price", "include_unsafe"} <= set(search["injected"])
    preview = calls[-1]
    assert preview["name"] == "preview_order"
    assert preview["arguments"] == {"max_total": 300, "exclude_allergens": ["peanut"]}
    confirm = named(t2, "confirmation_required")[0]
    assert {it["dish_id"]: it["quantity"] for it in confirm["items"]} == {PANI_PURI: 1}
    assert all("Dabeli" not in it["name"] for it in confirm["items"])
    assert done(t2)["outcome"] == "awaiting_confirmation"
    assert await orders_of(seeded, u) == []


async def test_a_peanut_line_kept_by_additive_wording_is_refused_at_preview(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    """'also' keeps the old cart for the model, but the server still rechecks every line
    against the chat's "no peanuts" at preview: no confirmation for the Dabeli."""
    u = await pune_user(client)
    await put(client, u, DABELI)
    llm = ScriptedLLM([tool("add_to_cart", dish_id=PANI_PURI), tool("preview_order"), say("x")])
    events = await run(Genie(llm, InMemorySaver()), u, "t", "also add a pani puri, no peanuts")
    assert names(events)[0] == "view_cart" and "add_to_cart" in names(events)
    assert not text_of(events).startswith("I cleared")
    assert await cart_of(client, u) == {DABELI: 1, PANI_PURI: 1}, "additive wording keeps it"
    pv = [r for r in named(events, "tool_result") if r["name"] == "preview_order"]
    assert not pv[0]["ok"] and pv[0]["summary"].startswith("ALLERGEN_CONFLICT")
    assert not named(events, "confirmation_required")
    assert "from before" in llm.calls[0][0][0]["content"], "the model is told what was kept"


async def test_an_edit_keeps_the_cart(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await pune_user(client)
    llm = ScriptedLLM([tool("add_to_cart", dish_id=CHOLE), tool("preview_order")])
    genie = Genie(llm, InMemorySaver())
    await run(genie, u, "t", "spicy chole bhature from masala kitchen under 600")
    llm.steps = [tool("add_to_cart", dish_id=KADAI), tool("preview_order")]
    edit = await run(genie, u, "t", "with a kadai paneer, under 700 instead")
    assert names(edit) == ["add_to_cart", "preview_order"], "no cart check, nothing cleared"
    assert named(edit, "tool_call")[-1]["arguments"]["max_total"] == 700, "the latest limit wins"
    confirm = named(edit, "confirmation_required")[0]
    assert {it["dish_id"] for it in confirm["items"]} == {CHOLE, KADAI}


async def test_edit_wording_without_a_preview_keeps_the_cart(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await pune_user(client)
    await put(client, u, CHOLE)
    llm = ScriptedLLM([tool("add_to_cart", dish_id=CHOLE, quantity=0, mode="set"), say("Done.")])
    events = await run(Genie(llm, InMemorySaver()), u, "t", "remove the chole bhature")
    assert names(events) == ["view_cart", "add_to_cart"]
    assert "from before" in llm.calls[0][0][0]["content"]


async def test_another_restaurant_during_an_edit_asks_and_yes_replaces(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await pune_user(client)
    llm = ScriptedLLM([tool("add_to_cart", dish_id=CHOLE), tool("preview_order")])
    genie = Genie(llm, InMemorySaver())
    await run(genie, u, "t", "chole bhature from masala kitchen")

    # The model tries to empty the cart itself; Genie strips replace_cart and asks the user.
    llm.steps = [
        tool("add_to_cart", dish_id=RASMALAI, replace_cart=True),
        tool("preview_order"),
        say("unused"),
    ]
    asked = await run(genie, u, "t", "swap it for a rasmalai")
    add = named(asked, "tool_call")[0]
    assert add["arguments"]["replace_cart"] is False and "replace_cart" in add["injected"]
    assert text_of(asked) == (
        "That dish (Rasmalai) is from Chaat Point 23; your cart is from Masala Kitchen 17. "
        "Replace your cart with it?"
    )
    assert done(asked)["outcome"] == "asked_question"
    assert await cart_of(client, u) == {CHOLE: 1}
    calls_before = len(llm.calls)

    replaced = await run(genie, u, "t", "yes")
    assert len(llm.calls) == calls_before, "the yes needs no model call"
    add, preview = named(replaced, "tool_call")
    assert add["arguments"]["replace_cart"] is True and add["arguments"]["dish_id"] == RASMALAI
    assert preview["name"] == "preview_order"
    assert await cart_of(client, u) == {RASMALAI: 1}
    assert done(replaced)["outcome"] == "awaiting_confirmation"
    assert done(await run(genie, u, "t", "yes"))["outcome"] == "placed"


async def test_a_no_to_replacing_goes_back_to_the_model(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await pune_user(client)
    llm = ScriptedLLM([tool("add_to_cart", dish_id=CHOLE), tool("preview_order")])
    genie = Genie(llm, InMemorySaver())
    await run(genie, u, "t", "chole bhature from masala kitchen")
    llm.steps = [tool("add_to_cart", dish_id=RASMALAI)]
    await run(genie, u, "t", "swap it for a rasmalai")
    llm.steps = [tool("preview_order")]
    kept = await run(genie, u, "t", "no, keep masala kitchen")
    assert names(kept) == ["preview_order"], "an answer, not a new request: nothing cleared"
    assert await cart_of(client, u) == {CHOLE: 1}
    assert done(kept)["outcome"] == "awaiting_confirmation"

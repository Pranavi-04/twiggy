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
    llm = ScriptedLLM([])
    genie = Genie(llm, InMemorySaver())

    # 0. Genie suggests Pani Puri and Dabeli; the user never keeps or orders them.
    llm.steps = [
        tool("add_to_cart", dish_id=PANI_PURI),
        tool("add_to_cart", dish_id=DABELI),
        tool("preview_order"),
    ]
    t0 = await run(genie, u, "t", "pani puri and dabeli from green cafe")
    assert done(t0)["outcome"] == "awaiting_confirmation"

    # 1. A new request: Genie's unkept suggestion is taken back first.
    llm.steps = [
        tool("search_restaurants", query="spicy"),
        say(
            "I couldn't find any spicy dishes under ₹300 that arrive within 30 minutes. "
            "Would you like a slightly longer delivery time, or something else?"
        ),
    ]
    first_message = "Want something spicy under ₹300 that arrives in 30 minutes, no peanuts"
    t1 = await run(genie, u, "t", first_message)
    assert names(t1) == ["view_cart", "add_to_cart", "add_to_cart", "search_restaurants"]
    assert await cart_of(client, u) == {}
    search = named(t1, "tool_call")[-1]["arguments"]
    assert (search["max_price"], search["max_eta_min"], search["spice_min"]) == (300, 30, 3)
    assert done(t1)["outcome"] == "asked_question"

    # 2. "want something tangy under 300" is a new request: the old 30 minutes and spice are
    #    gone, ₹300 and "no peanuts" hold, and the model cannot loosen them.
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
    assert names(t2)[:2] == ["view_cart", "search_restaurants"]
    calls = named(t2, "tool_call")
    search = calls[1]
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
    """A dish the user put in the cart themselves stays, but the server still rechecks every
    line against the chat's "no peanuts" at preview: no confirmation for the Dabeli."""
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
        "Your cart has 1 dish from Masala Kitchen 17. Replace it with Rasmalai from Chaat Point 23?"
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


# --- Confirm / Add to cart / Change: a suggestion is in the cart only once the user says so ---


async def test_add_to_cart_keeps_the_suggestion_across_chats(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await pune_user(client)
    llm = ScriptedLLM([tool("add_to_cart", dish_id=CHOLE), tool("preview_order")])
    genie = Genie(llm, InMemorySaver())
    shown = await run(genie, u, "t1", "chole bhature from masala kitchen")
    confirm = named(shown, "confirmation_required")[0]
    assert confirm["in_cart"] is False, "the web app offers Add to cart"
    assert '"add to cart" to keep it for later' in text_of(shown)

    calls_before = len(llm.calls)
    kept = await run(genie, u, "t1", "add to cart")  # the button sends these words
    assert len(llm.calls) == calls_before, "no model call"
    assert done(kept)["outcome"] == "carted" and not done(kept)["awaiting_reply"]
    assert text_of(kept) == (
        "Added to your cart: 1 × Chole Bhature (Special) = ₹286. "
        'Anything else? Say "checkout" when you want to order it.'
    )
    assert named(kept, "cart_updated")[-1]["cart"]["items"][0]["dish_id"] == CHOLE
    assert await orders_of(seeded, u) == []

    # A new chat: the kept dish is the user's, so nothing is taken back.
    llm.steps = [tool("search_restaurants", query="dessert"), say("Here are some.")]
    later = await run(genie, u, "t2", "want a dessert")
    assert names(later) == ["view_cart", "search_restaurants"]
    assert await cart_of(client, u) == {CHOLE: 1}
    assert "Chole Bhature" in llm.calls[-2][0][0]["content"], "the model knows the cart"

    # "checkout" orders the kept cart: the card shows it is all in the cart already.
    llm.steps = [tool("preview_order")]
    out = await run(genie, u, "t2", "checkout")
    confirm = named(out, "confirmation_required")[0]
    assert confirm["in_cart"] is True
    assert done(await run(genie, u, "t2", "yes"))["outcome"] == "placed"
    assert await cart_of(client, u) == {}


async def test_a_suggestion_left_in_another_chat_is_taken_back(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await pune_user(client)
    llm = ScriptedLLM([tool("add_to_cart", dish_id=CHOLE), tool("preview_order")])
    genie = Genie(llm, InMemorySaver())
    await run(genie, u, "t1", "chole bhature from masala kitchen")
    assert await cart_of(client, u) == {CHOLE: 1}

    # The user opens a new chat without answering: the old suggestion is not theirs.
    llm.steps = [tool("search_restaurants", query="dessert"), say("Here are some.")]
    later = await run(genie, u, "t2", "want a dessert")
    assert names(later) == ["view_cart", "add_to_cart", "search_restaurants"]
    assert await cart_of(client, u) == {}
    assert named(later, "cart_updated")[-1]["cart"]["items"] == []


async def test_only_genies_suggestion_is_taken_back(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    """Dishes the user adds elsewhere (the web app, another MCP client) are never removed:
    declining takes back exactly what Genie added."""
    u = await pune_user(client)
    await put(client, u, CHOLE)  # the user's own
    llm = ScriptedLLM([tool("add_to_cart", dish_id=CHOLE), tool("preview_order")])
    genie = Genie(llm, InMemorySaver())
    await run(genie, u, "t", "one more chole bhature")
    assert await cart_of(client, u) == {CHOLE: 2}
    await put(client, u, KADAI)  # added in the web app while the suggestion is shown
    declined = await run(genie, u, "t", "no")
    assert text_of(declined) == (
        "Okay, I have not placed the order. Your cart still has "
        "1 × Chole Bhature (Special) + 1 × Kadai Paneer (Special) = ₹514."
    )
    assert await cart_of(client, u) == {CHOLE: 1, KADAI: 1}


async def test_asking_for_the_cart_in_words_adds_without_asking_to_confirm(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await pune_user(client)
    llm = ScriptedLLM([tool("add_to_cart", dish_id=KADAI), tool("preview_order")])
    genie = Genie(llm, InMemorySaver())
    events = await run(genie, u, "t", "add a kadai paneer from masala kitchen to my cart")
    assert "preview_order" in names(events), "the server still checked every line"
    assert not named(events, "confirmation_required")
    assert done(events)["outcome"] == "carted"
    assert text_of(events).startswith("Added to your cart: 1 × Kadai Paneer")
    assert await cart_of(client, u) == {KADAI: 1}

    # A later decline of another suggestion keeps it.
    llm.steps = [tool("add_to_cart", dish_id=CHOLE), tool("preview_order")]
    await run(genie, u, "t", "and a chole bhature")
    assert await cart_of(client, u) == {KADAI: 1, CHOLE: 1}
    await run(genie, u, "t", "no")
    assert await cart_of(client, u) == {KADAI: 1}


async def test_add_to_cart_at_the_second_confirmation(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await pune_user(client)
    llm = ScriptedLLM(
        [tool("add_to_cart", dish_id=KADAI, quantity=10, mode="set"), tool("preview_order")]
    )
    genie = Genie(llm, InMemorySaver())
    await run(genie, u, "t", "10 kadai paneer from masala kitchen")
    second = await run(genie, u, "t", "yes")
    assert done(second)["outcome"] == "awaiting_high_value_confirmation"
    kept = await run(genie, u, "t", "just put it in my cart for now")
    assert done(kept)["outcome"] == "carted"
    assert await cart_of(client, u) == {KADAI: 10}
    assert await orders_of(seeded, u) == []


async def test_something_nice_with_a_cart_still_gets_one_question(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    """Regression (a live chat): with a dish left in the cart, "something nice" was taken for an
    edit and the model answered with a list of dishes."""
    u = await pune_user(client)
    await put(client, u, CHOLE)
    llm = ScriptedLLM([])
    for i, vague in enumerate(("i want something nice", "something nice", "I'm hungry")):
        events = await run(Genie(llm, InMemorySaver()), u, f"t{i}", vague)
        assert text_of(events) == "Any cuisine or dish in mind?"
        assert done(events)["outcome"] == "asked_question"
    assert llm.calls == [] and await cart_of(client, u) == {CHOLE: 1}
    # The same right after "add to cart", in one chat.
    genie = Genie(llm, InMemorySaver())
    llm.steps = [tool("add_to_cart", dish_id=CHOLE, mode="set", quantity=1), tool("preview_order")]
    assert done(await run(genie, u, "c", "add chole bhature to my cart"))["outcome"] == "carted"
    assert text_of(await run(genie, u, "c", "i want something nice")) == (
        "Any cuisine or dish in mind?"
    )
    # An edit of the cart still goes to the model.
    llm.steps = [tool("add_to_cart", dish_id=CHOLE, mode="set", quantity=2), tool("preview_order")]
    edited = await run(Genie(llm, InMemorySaver()), u, "t9", "make it two")
    assert named(edited, "confirmation_required")[0]["items"][0]["quantity"] == 2

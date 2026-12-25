"""Hinglish through the whole chat: the real graph, /mcp server and Postgres; a scripted model
that ignores everything the user said."""

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine

from app.genie.graph import SCRIPT_TEXT
from app.genie.llm import ScriptedLLM
from app.genie.service import Genie
from tests.guardrails.conftest import first
from tests.test_genie import (
    add_first_dish,
    done,
    make_user,
    named,
    orders_of,
    run,
    text_of,
    tool,
)

pytestmark = [pytest.mark.guardrail, pytest.mark.usefixtures("seeded")]

SUGGEST = (tool("search_restaurants", limit=1), add_first_dish(), tool("preview_order"))


async def test_peanut_mat_daalna_blocks_peanut_dishes(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    dish = await first(
        seeded,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
        "WHERE 'peanut' = ANY(d.allergens) AND r.city = 'Bengaluru' AND r.is_open "
        "AND d.is_available ORDER BY d.id LIMIT 1",
    )
    u = await make_user(client)  # the profile lists no allergy: only the chat does
    llm = ScriptedLLM([tool("search_restaurants"), tool("add_to_cart", dish_id=dish.id)])
    events = await run(
        Genie(llm, InMemorySaver()), u, "t", "kuch teekha khila do, peanut mat daalna"
    )
    search, add = (c["arguments"] for c in named(events, "tool_call")[1:3])
    assert search["exclude_allergens"] == ["peanut"] and search["spice_min"] == 3
    assert add["exclude_allergens"] == ["peanut"]
    assert named(events, "tool_result")[2]["summary"].startswith("ALLERGEN_CONFLICT")
    cart = (await client.get("/api/cart", headers=u.headers)).json()
    assert cart["items"] == []


async def test_haan_do_kar_do_is_not_consent(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    genie = Genie(ScriptedLLM([*SUGGEST, tool("preview_order")]), InMemorySaver())
    await run(genie, u, "t", "mujhe dosa chahiye")
    events = await run(genie, u, "t", "haan do kar do")  # "yes, make it two"
    assert not named(events, "order_placed")
    assert await orders_of(seeded, u) == []
    events = await run(genie, u, "t", "haan kar do")
    assert named(events, "order_placed")
    assert len(await orders_of(seeded, u)) == 1


async def test_hindi_script_is_never_guessed(client: AsyncClient, seeded: AsyncEngine) -> None:
    u = await make_user(client)
    llm = ScriptedLLM(list(SUGGEST))
    genie = Genie(llm, InMemorySaver())
    events = await run(genie, u, "t", "डोसा चाहिए, मूंगफली नहीं")
    assert text_of(events) == SCRIPT_TEXT and not llm.calls

    await run(genie, u, "t", "mujhe dosa chahiye")
    events = await run(genie, u, "t", "हाँ")  # at the confirmation: ask again, order nothing
    assert text_of(events).startswith(SCRIPT_TEXT)
    assert named(events, "confirmation_required") and done(events)["awaiting_reply"]
    assert await orders_of(seeded, u) == []
    assert named(await run(genie, u, "t", "yes"), "order_placed")

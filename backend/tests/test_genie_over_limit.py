"""Going above a limit typed in chat: Genie asks, a yes allows exactly that total, and the normal
confirmation still follows.

Regression (a live chat): "make it two" took a ₹272 order to ₹544 over a ₹300 limit, and "its
okay. comfirm it" was refused again and again, with no way out offered.
"""

from typing import Any

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine

from app.genie.graph import accepts_total, classify_reply
from app.genie.llm import ScriptedLLM
from app.genie.service import Genie
from tests.test_genie import (
    CHOLE,
    User,
    cart_of,
    done,
    named,
    orders_of,
    pune_user,
    run,
    text_of,
    tool,
)

pytestmark = pytest.mark.usefixtures("seeded")


async def over_limit(client: AsyncClient) -> tuple[User, Genie, ScriptedLLM, int, Any]:
    """One dish under a limit that two of it exceed, then "make it two"."""
    u = await pune_user(client)
    llm = ScriptedLLM([tool("add_to_cart", dish_id=CHOLE), tool("preview_order")])
    genie = Genie(llm, InMemorySaver())
    t = await run(genie, u, "t", "chole bhature from masala kitchen under 300, no peanuts")
    price = named(t, "confirmation_required")[0]["total"]
    assert price <= 300 < 2 * price
    llm.steps = [tool("add_to_cart", dish_id=CHOLE, mode="set", quantity=2), tool("preview_order")]
    return u, genie, llm, price, await run(genie, u, "t", "make it two")


async def test_a_yes_allows_that_total_and_still_confirms(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u, genie, llm, price, asked = await over_limit(client)
    assert f"₹{2 * price}" in text_of(asked) and "₹300" in text_of(asked)
    assert "Go ahead anyway" in text_of(asked)
    assert not named(asked, "confirmation_required")

    agreed = await run(genie, u, "t", "its okay. comfirm it")
    preview = named(agreed, "tool_call")[-1]
    assert preview["name"] == "preview_order"
    assert preview["arguments"] == {"max_total": 2 * price, "exclude_allergens": ["peanut"]}
    assert named(agreed, "confirmation_required")[0]["total"] == 2 * price
    assert await orders_of(seeded, u) == [], "agreeing to the total is not the order"

    # Anything above the agreed total asks again.
    llm.steps = [tool("add_to_cart", dish_id=CHOLE, mode="set", quantity=3), tool("preview_order")]
    more = await run(genie, u, "t", "make it three")
    assert f"₹{3 * price}" in text_of(more) and f"₹{2 * price}" in text_of(more)
    assert not named(more, "confirmation_required")

    await run(genie, u, "t", "yes")
    placed = await run(genie, u, "t", "yes")
    assert named(placed, "order_placed")[0]["order"]["total"] == 3 * price
    assert len(await orders_of(seeded, u)) == 1


async def test_a_cart_that_grew_since_the_question_asks_again(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u, genie, _, price, _ = await over_limit(client)
    r = await client.post("/api/cart/items", headers=u.headers, json={"dish_id": CHOLE})
    assert r.status_code == 200
    again = await run(genie, u, "t", "yes")
    assert f"₹{3 * price}" in text_of(again) and not named(again, "confirmation_required")
    assert await orders_of(seeded, u) == []


async def test_no_keeps_the_limit(client: AsyncClient, seeded: AsyncEngine) -> None:
    u, genie, llm, price, _ = await over_limit(client)
    said_no = await run(genie, u, "t", "no")
    assert "keep your limit" in text_of(said_no) and done(said_no)["outcome"] == "asked_question"
    llm.steps = [tool("add_to_cart", dish_id=CHOLE, mode="set", quantity=1), tool("preview_order")]
    back = await run(genie, u, "t", "make it one")
    assert named(back, "tool_call")[-1]["arguments"]["max_total"] == 300
    assert named(back, "confirmation_required")[0]["total"] == price
    assert await cart_of(client, u) == {CHOLE: 1}


async def test_a_new_request_still_looks_for_something_cheaper(client: AsyncClient) -> None:
    u = await pune_user(client)
    llm = ScriptedLLM(
        [
            tool("add_to_cart", dish_id=CHOLE, quantity=2),
            tool("preview_order"),
            tool("add_to_cart", dish_id=CHOLE, mode="set", quantity=1),
            tool("preview_order"),
        ]
    )
    t = await run(Genie(llm, InMemorySaver()), u, "t", "chole bhature under 300")
    assert named(t, "confirmation_required")[0]["total"] <= 300
    assert "Go ahead anyway" not in text_of(t)


@pytest.mark.parametrize(
    ("text", "order", "total"),
    [
        ("its okay. comfirm it", "yes", True),
        ("it\u2019s okay, confirm it", "yes", True),
        ("comfirm", "yes", True),
        ("its okay", "other", True),  # could mean "no thanks": never places an order
        ("that's fine", "other", True),
        ("yes", "yes", True),
        ("its okay but make it one", "other", False),
        ("its not okay", "other", False),
        ("its okay, cancel", "other", False),
        ("no", "no", False),
    ],
)
def test_replies(text: str, order: str, total: bool) -> None:
    assert classify_reply(text) == order
    assert accepts_total(text) is total

"""A tapped suggestion ("I'd like Lemon Rice (Special) from Chaat Hub 1") is ordered without the
model.

Regression (a live chat): the model searched "Chaat Hub 1", saw 5 of its 25 dishes, and said the
dish Twiggy itself had just suggested does not exist.
"""

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine

from app.genie.llm import ScriptedLLM
from app.genie.service import Genie
from app.genie.vague import named_dish
from tests.test_genie import (
    cart_of,
    done,
    make_user,
    named,
    orders_of,
    run,
    say,
    text_of,
)

pytestmark = pytest.mark.usefixtures("seeded")

LEMON = "I'd like Lemon Rice (Special) from Chaat Hub 1"
LEMON_ID = "D0015"  # the better rated of two dishes with that name


async def test_a_suggestion_goes_straight_to_the_preview(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    u = await make_user(client, diet="veg")
    llm = ScriptedLLM([])
    genie = Genie(llm, InMemorySaver())
    t = await run(genie, u, "t", LEMON)
    assert llm.calls == []
    items = named(t, "confirmation_required")[0]["items"]
    assert [(i["dish_id"], i["quantity"]) for i in items] == [(LEMON_ID, 1)]
    assert await orders_of(seeded, u) == [], "still needs a yes"
    assert done(await run(genie, u, "t", "yes"))["outcome"] == "placed"


async def test_every_suggested_dish_can_be_ordered(client: AsyncClient) -> None:
    for city in ("Bengaluru", "Pune"):
        u = await make_user(client, diet="veg", city=city)
        shown = (await client.get("/api/suggestions", headers=u.headers)).json()["dishes"]
        assert shown
        for i, s in enumerate(shown):
            fresh = await make_user(client, diet="veg", city=city)
            t = await run(Genie(ScriptedLLM([]), InMemorySaver()), fresh, f"t{i}", s["message"])
            items = named(t, "confirmation_required")[0]["items"]
            assert [x["dish_id"] for x in items] == [s["dish_id"]], s["message"]


async def test_an_allergy_still_blocks_it(client: AsyncClient) -> None:
    u = await make_user(client, diet="veg", allergens=["peanut"])  # Lemon Rice has peanut
    llm = ScriptedLLM([say("That dish has peanuts.")])
    t = await run(Genie(llm, InMemorySaver()), u, "t", LEMON)
    assert len(llm.calls) == 1 and not named(t, "confirmation_required")
    assert await cart_of(client, u) == {}


async def test_another_restaurants_cart_is_asked_about(client: AsyncClient) -> None:
    u = await make_user(client, diet="veg")
    r = await client.post("/api/cart/items", headers=u.headers, json={"dish_id": "D2101"})
    assert r.status_code == 200, r.text
    genie = Genie(ScriptedLLM([]), InMemorySaver())
    t = await run(genie, u, "t", LEMON)
    assert "Replace it with Lemon Rice (Special) from Chaat Hub 1?" in text_of(t)
    assert await cart_of(client, u) == {"D2101": 1}
    yes = await run(genie, u, "t", "yes")
    assert named(yes, "confirmation_required")[0]["items"][0]["dish_id"] == LEMON_ID


async def test_search_says_when_a_restaurant_has_more(client: AsyncClient) -> None:
    u = await make_user(client, diet="veg")
    r = await client.get("/api/restaurants/search?q=Chaat Hub 1", headers=u.headers)
    hit = r.json()["results"][0]
    assert len(hit["dishes"]) == 5 and hit["more_dishes"] > 0


@pytest.mark.parametrize(
    ("text", "names"),
    [
        (LEMON, ("Lemon Rice (Special)", "Chaat Hub 1")),
        ("I\u2019d like Idli from Chaat Hub 1.", ("Idli", "Chaat Hub 1")),
        ("order a dosa from Chaat Hub 1", ("dosa", "Chaat Hub 1")),
        ("something spicy under 300", None),
        ("make it two", None),
    ],
)
def test_named_dish(text: str, names: tuple[str, str] | None) -> None:
    assert named_dish(text) == names

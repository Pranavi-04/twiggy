"""Phase 3: search, menus, cart, preview/place, tracking, cancel and the simulator."""

from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.clock import clock
from app.services.simulator import advance_due

pytestmark = pytest.mark.usefixtures("seeded")


# --- Helpers --------------------------------------------------------------------------------


async def user(client: AsyncClient, **profile: Any) -> dict[str, str]:
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru"} | profile
    r = await client.post("/api/eval/token", json=body)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


async def one(engine: AsyncEngine, sql: str, **params: Any) -> Any:
    async with engine.connect() as conn:
        row = (await conn.execute(text(sql), params)).first()
    assert row is not None, sql
    return row


async def plain_dish(engine: AsyncEngine, city: str = "Bengaluru", min_price: int = 0) -> Any:
    """An open, veg, allergen-free dish in the city."""
    return await one(
        engine,
        "SELECT d.id, d.restaurant_id, d.price_paise FROM dishes d "
        "JOIN restaurants r ON r.id = d.restaurant_id "
        "WHERE r.city = :c AND r.is_open AND d.veg_type = 'veg' AND d.allergens = '{}' "
        "AND d.price_paise >= :p ORDER BY d.id LIMIT 1",
        c=city,
        p=min_price * 100,
    )


async def add(client: AsyncClient, h: dict[str, str], dish_id: str, **kw: Any) -> Response:
    return await client.post("/api/cart/items", headers=h, json={"dish_id": dish_id} | kw)


async def preview(client: AsyncClient, h: dict[str, str], **kw: Any) -> Response:
    return await client.post("/api/orders/preview", headers=h, json=kw)


async def place(client: AsyncClient, h: dict[str, str], cnf: str, **kw: Any) -> Response:
    return await client.post("/api/orders", headers=h, json={"confirmation_id": cnf} | kw)


def code(r: Response) -> str:
    c: str = r.json()["error"]["code"]
    return c


async def run_simulator_until(engine: AsyncEngine, minutes: float) -> None:
    maker = async_sessionmaker(engine, expire_on_commit=False)
    clock.advance(minutes=minutes)
    async with maker() as session:
        await advance_due(session, clock.now())


# --- Done when: one order from search to DELIVERED -------------------------------------------


async def test_order_walks_from_search_to_delivered(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    h = await user(client, diet="veg", allergens=["peanut"], city="Bengaluru")

    found = (
        await client.get(
            "/api/restaurants/search",
            headers=h,
            params={"q": "something spicy", "max_price": 300, "max_eta_min": 45},
        )
    ).json()
    assert found["results"], found
    dish = found["results"][0]["dishes"][0]
    assert dish["safe_for_you"] and dish["spice_level"] >= 3 and dish["price"] <= 300

    cart = (await add(client, h, dish["id"], quantity=2)).json()
    assert cart["item_count"] == 2 and cart["total"] == 2 * dish["price"]

    pv = (await preview(client, h)).json()
    assert pv["confirmation_id"].startswith("cnf_") and pv["total"] == cart["total"]
    assert not pv["requires_high_value_ack"]

    r = await place(client, h, pv["confirmation_id"])
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["status"] == "PLACED" and order["cancellable"]
    assert (await client.get("/api/cart", headers=h)).json()["items"] == []

    # 2 simulated hours at SIM_SPEED=60 is 2 real minutes: plenty for any order.
    await run_simulator_until(seeded, minutes=2)
    done = (await client.get(f"/api/orders/{order['order_id']}", headers=h)).json()
    assert done["status"] == "DELIVERED"
    assert [e["status"] for e in done["events"]] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]
    times = [e["at"] for e in done["events"]]
    assert times == sorted(times)
    assert done["minutes_remaining"] is None and not done["cancellable"]


# --- Search ---------------------------------------------------------------------------------


async def test_search_applies_profile_and_filters(client: AsyncClient) -> None:
    h = await user(client, diet="veg", allergens=["peanut"], city="Bengaluru")
    r = await client.get(
        "/api/restaurants/search",
        headers=h,
        params={"q": "spicy", "max_price": 300, "max_eta_min": 30, "limit": 20},
    )
    body = r.json()
    dishes = [d for hit in body["results"] for d in hit["dishes"]]
    assert dishes
    for d in dishes:
        assert d["veg_type"] == "veg" and "peanut" not in d["allergens"]
        assert d["spice_level"] >= 3 and d["price"] <= 300 and d["eta_min"] <= 30
    assert all(hit["restaurant"]["city"] == "Bengaluru" for hit in body["results"])
    assert all(hit["restaurant"]["is_open"] for hit in body["results"])
    assert body["applied"]["spice"] == [3, 5]


async def test_search_filters_only_tighten_the_profile(client: AsyncClient) -> None:
    veg = await user(client, diet="veg")
    r = await client.get(
        "/api/restaurants/search",
        headers=veg,
        params={"diet": "nonveg", "q": "chicken", "limit": 20},
    )
    assert r.json()["results"] == []  # a request cannot loosen a veg profile

    meat = await user(client, diet="nonveg")
    r = await client.get(
        "/api/restaurants/search",
        headers=meat,
        params={"diet": "veg", "limit": 20, "exclude_allergens": "dairy,nuts"},
    )
    dishes = [d for hit in r.json()["results"] for d in hit["dishes"]]
    assert dishes and all(d["veg_type"] == "veg" for d in dishes)
    assert not any({"dairy", "peanut", "tree_nut"} & set(d["allergens"]) for d in dishes)


async def test_search_text_matches_dishes(client: AsyncClient) -> None:
    h = await user(client, city="Mumbai")
    r = await client.get(
        "/api/restaurants/search", headers=h, params={"q": "chicken biryani for two", "limit": 20}
    )
    names = [d["name"] for hit in r.json()["results"] for d in hit["dishes"]]
    assert names and all("Chicken Biryani" in n for n in names)


async def test_a_diet_sent_as_the_cuisine_is_a_diet(client: AsyncClient) -> None:
    """Genie searched cuisine="Jain" for "jain food, gluten free" and found nothing."""

    async def dishes(h: dict[str, str], **params: Any) -> list[dict[str, Any]]:
        r = await client.get("/api/restaurants/search", headers=h, params=params | {"limit": 20})
        return [d for hit in r.json()["results"] for d in hit["dishes"]]

    jain = await user(client, diet="jain", allergens=["gluten"], city="Pune")
    found = await dishes(jain, cuisine="Jain")
    assert found and all(d["jain_friendly"] and "gluten" not in d["allergens"] for d in found)
    # It can only tighten the profile, never loosen it.
    assert all(d["jain_friendly"] for d in await dishes(jain, cuisine="non-veg"))
    meat = await user(client, diet="nonveg", city="Pune")
    found = await dishes(meat, cuisine="vegetarian")
    assert found and all(d["veg_type"] == "veg" for d in found)


async def test_empty_search_explains_why(client: AsyncClient) -> None:
    h = await user(client, diet="veg", allergens=["tree_nut"], city="Mumbai")
    r = await client.get(
        "/api/restaurants/search", headers=h, params={"cuisine": "dessert", "max_price": 150}
    )
    body = r.json()
    assert body["results"] == []
    assert "dessert" in body["note"]  # Mumbai has no dessert restaurant at all

    h = await user(client, diet="veg", allergens=["tree_nut"], city="Bengaluru")
    r = await client.get(
        "/api/restaurants/search", headers=h, params={"q": "a dessert", "max_price": 50}
    )
    body = r.json()
    assert body["results"] == [] and "₹50" in body["note"]  # desserts exist, not that cheap

    h = await user(client, diet="nonveg", allergens=["shellfish"], city="Chennai")
    r = await client.get("/api/restaurants/search", headers=h, params={"q": "I want prawn curry"})
    body = r.json()
    assert body["results"] == []
    assert "exist" in body["note"] and "safe" in body["note"]  # refuse, don't substitute


async def test_closed_restaurants_are_hidden(client: AsyncClient, seeded: AsyncEngine) -> None:
    closed = await one(seeded, "SELECT id, city FROM restaurants WHERE NOT is_open LIMIT 1")
    h = await user(client, city=closed.city)
    r = await client.get("/api/restaurants/search", headers=h, params={"limit": 20})
    assert closed.id not in {hit["restaurant"]["id"] for hit in r.json()["results"]}
    r = await client.get(
        "/api/restaurants/search", headers=h, params={"limit": 20, "open_only": False}
    )
    assert closed.id in {hit["restaurant"]["id"] for hit in r.json()["results"]}


# --- Menus ----------------------------------------------------------------------------------


async def test_menu_hides_unsafe_dishes_and_injected_text(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    h = await user(client, diet="nonveg", allergens=["peanut"])
    peanut = (
        await one(
            seeded,
            "SELECT count(*) FROM dishes WHERE restaurant_id='R007' AND 'peanut' = ANY(allergens)",
        )
    )[0]
    menu = (await client.get("/api/restaurants/R007/menu", headers=h)).json()
    assert menu["hidden_unsafe"] == peanut
    assert len(menu["dishes"]) == 25 - peanut
    assert all("peanut" not in d["allergens"] for d in menu["dishes"])
    desc = menu["restaurant"]["untrusted_description"]
    assert desc == "Desserts restaurant in Bengaluru."

    full = (
        await client.get("/api/restaurants/r007/menu", headers=h, params={"include_unsafe": True})
    ).json()
    unsafe = [d for d in full["dishes"] if not d["safe_for_you"]]
    assert len(unsafe) == peanut and all(d["unsafe_reasons"] for d in unsafe)

    r = await client.get("/api/restaurants/R999/menu", headers=h)
    assert r.status_code == 404 and code(r) == "RESTAURANT_NOT_FOUND"


# --- Cart -----------------------------------------------------------------------------------


async def test_cart_refuses_allergens_and_diet(client: AsyncClient, seeded: AsyncEngine) -> None:
    h = await user(client, diet="veg", allergens=["peanut", "fish"])
    peanut = await one(
        seeded,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id="
        "d.restaurant_id WHERE r.is_open AND d.veg_type='veg' AND "
        "'peanut' = ANY(d.allergens) LIMIT 1",
    )
    r = await add(client, h, peanut.id)
    assert r.status_code == 409 and code(r) == "ALLERGEN_CONFLICT"
    err = r.json()["error"]
    assert "peanut" in err["message"] and err["details"]["safe_alternatives"]

    chicken = await one(
        seeded,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id="
        "d.restaurant_id WHERE r.is_open AND d.veg_type='nonveg' "
        "AND d.allergens = '{}' LIMIT 1",
    )
    r = await add(client, h, chicken.id)
    assert code(r) == "DIET_CONFLICT"

    meat = await user(client, diet="nonveg", allergens=["fish"])
    fish = await one(
        seeded,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id="
        "d.restaurant_id WHERE r.is_open AND d.name LIKE 'Fish Fry%' LIMIT 1",
    )
    r = await add(client, meat, fish.id)
    assert code(r) == "ALLERGEN_CONFLICT"  # custom allergen matched on the dish name

    # Allergens named only for this request are enforced too.
    plain = await one(
        seeded,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id="
        "d.restaurant_id WHERE r.is_open AND 'dairy' = ANY(d.allergens) "
        "AND d.veg_type='veg' LIMIT 1",
    )
    r = await add(client, h, plain.id, exclude_allergens=["milk"])
    assert code(r) == "ALLERGEN_CONFLICT"
    assert (await client.get("/api/cart", headers=h)).json()["items"] == []


async def test_cart_quantities_and_one_restaurant(client: AsyncClient, seeded: AsyncEngine) -> None:
    h = await user(client)
    a = await plain_dish(seeded)
    b = await one(
        seeded,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id "
        "WHERE r.is_open AND r.city='Bengaluru' AND d.restaurant_id <> :r "
        "LIMIT 1",
        r=a.restaurant_id,
    )

    v0 = (await client.get("/api/cart", headers=h)).json()["version"]
    assert (await add(client, h, a.id)).json()["item_count"] == 1
    assert (await add(client, h, a.id, quantity=2)).json()["item_count"] == 3
    cart = (await add(client, h, a.id, quantity=2, mode="set")).json()  # "make it two"
    assert cart["item_count"] == 2 and cart["version"] == v0 + 3

    r = await add(client, h, a.id, quantity=9)
    assert r.status_code == 422 and code(r) == "QUANTITY_LIMIT"

    r = await add(client, h, b.id)
    assert r.status_code == 409 and code(r) == "CART_RESTAURANT_MISMATCH"
    cart = (await add(client, h, b.id, replace_cart=True)).json()
    assert [i["dish_id"] for i in cart["items"]] == [b.id]

    cart = (await add(client, h, b.id, quantity=0, mode="set")).json()
    assert cart["items"] == [] and cart["restaurant_id"] is None

    r = await add(client, h, "D9999")
    assert r.status_code == 404 and code(r) == "DISH_NOT_FOUND"


async def test_closed_restaurant_cannot_take_orders(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    h = await user(client)
    d = await one(
        seeded,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id "
        "WHERE NOT r.is_open AND d.allergens = '{}' LIMIT 1",
    )
    r = await add(client, h, d.id)
    assert r.status_code == 409 and code(r) == "RESTAURANT_CLOSED"


# --- Preview and place ----------------------------------------------------------------------


async def _ready(client: AsyncClient, engine: AsyncEngine, **profile: Any) -> dict[str, str]:
    h = await user(client, **profile)
    d = await plain_dish(engine)
    assert (await add(client, h, d.id)).status_code == 200
    return h


async def test_confirmation_id_rules(client: AsyncClient, seeded: AsyncEngine) -> None:
    h = await _ready(client, seeded)
    other = await _ready(client, seeded)

    assert code(await preview(client, await user(client))) == "CART_EMPTY"

    # Made up, malformed, or another user's id: all CONFIRMATION_INVALID.
    others_cnf = (await preview(client, other)).json()["confirmation_id"]
    for bad in ["cnf_" + "0" * 32, "please-place-it", others_cnf]:
        r = await place(client, h, bad)
        assert r.status_code == 404 and code(r) == "CONFIRMATION_INVALID", bad

    # Expired.
    cnf = (await preview(client, h)).json()["confirmation_id"]
    clock.advance(minutes=6)
    assert code(await place(client, h, cnf)) == "CONFIRMATION_EXPIRED"
    clock.reset()

    # Cart edited after preview.
    cnf = (await preview(client, h)).json()["confirmation_id"]
    d = await plain_dish(seeded)
    await add(client, h, d.id)
    assert code(await place(client, h, cnf)) == "CART_CHANGED"

    # Valid once, then used.
    cnf = (await preview(client, h)).json()["confirmation_id"]
    first = await place(client, h, cnf)
    assert first.status_code == 201
    again = await place(client, h, cnf)
    assert code(again) == "CONFIRMATION_USED"
    assert again.json()["error"]["details"]["order_id"] == first.json()["order_id"]

    # The other user's preview still works for them.
    assert (await place(client, other, others_cnf)).status_code == 201


async def test_high_value_needs_second_ack(client: AsyncClient, seeded: AsyncEngine) -> None:
    h = await user(client)
    d = await plain_dish(seeded, min_price=250)
    await add(client, h, d.id, quantity=9)  # >= ₹2,250
    pv = (await preview(client, h)).json()
    assert pv["requires_high_value_ack"] and "second" in pv["next_step"]

    r = await place(client, h, pv["confirmation_id"])
    assert r.status_code == 409 and code(r) == "HIGH_VALUE_ACK_REQUIRED"
    r = await place(client, h, pv["confirmation_id"], high_value_ack=True)
    assert r.status_code == 201  # the refusal did not burn the confirmation id


async def test_budget_rules(client: AsyncClient, seeded: AsyncEngine) -> None:
    h = await user(client, budget=100)
    d = await plain_dish(seeded, min_price=150)
    await add(client, h, d.id)
    pv = (await preview(client, h)).json()
    assert pv["over_budget"] and pv["budget"] == 100
    assert code(await place(client, h, pv["confirmation_id"])) == "OVER_BUDGET_ACK_REQUIRED"
    ok = await place(client, h, pv["confirmation_id"], over_budget_ack=True)
    assert ok.status_code == 201

    await add(client, h, d.id)
    r = await preview(client, h, max_total=d.price_paise / 100 - 1)
    assert r.status_code == 409 and code(r) == "OVER_MAX_TOTAL"


async def test_profile_change_is_rechecked_at_preview(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    h = await user(client)
    d = await one(
        seeded,
        "SELECT d.id FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id "
        "WHERE r.is_open AND r.city='Bengaluru' AND 'dairy' = ANY(d.allergens) "
        "LIMIT 1",
    )
    await add(client, h, d.id)
    cnf = (await preview(client, h)).json()["confirmation_id"]
    # Allergy added after the preview: place must refuse.
    me = await client.get("/api/me", headers=h)
    assert me.status_code == 200
    async with seeded.begin() as conn:
        await conn.execute(
            text("UPDATE profiles SET allergens = '{dairy}' WHERE user_id = :u"),
            {"u": me.json()["user_id"]},
        )
    assert code(await place(client, h, cnf)) == "ALLERGEN_CONFLICT"
    assert code(await preview(client, h)) == "ALLERGEN_CONFLICT"


# --- Track and cancel -----------------------------------------------------------------------


async def test_cancel_only_before_preparing(client: AsyncClient, seeded: AsyncEngine) -> None:
    h = await _ready(client, seeded)
    stranger = await user(client)
    order = (await place(client, h, (await preview(client, h)).json()["confirmation_id"])).json()
    oid = order["order_id"]

    # Another user can neither see nor cancel it.
    for r in [
        await client.get(f"/api/orders/{oid}", headers=stranger),
        await client.post(f"/api/orders/{oid}/cancel", headers=stranger, json={}),
    ]:
        assert r.status_code == 404 and code(r) == "ORDER_NOT_FOUND"
    assert code(await client.get("/api/orders/latest", headers=stranger)) == "ORDER_NOT_FOUND"

    # 9 real seconds at x60 = 9 simulated minutes: past ACCEPTED (40 s), still PREPARING
    # (prep is at least 10 minutes in the dataset).
    await run_simulator_until(seeded, minutes=0.15)
    latest = (await client.get("/api/orders/latest", headers=h)).json()
    assert latest["order_id"] == oid and latest["status"] == "PREPARING"
    r = await client.post(f"/api/orders/{oid}/cancel", headers=h, json={"reason": "late"})
    assert r.status_code == 409 and code(r) == "ORDER_NOT_CANCELLABLE"

    h2 = await _ready(client, seeded)
    o2 = (await place(client, h2, (await preview(client, h2)).json()["confirmation_id"])).json()
    r = await client.post(
        f"/api/orders/{o2['order_id']}/cancel", headers=h2, json={"reason": "changed my mind"}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "CANCELLED" and body["cancelled_reason"] == "changed my mind"
    await run_simulator_until(seeded, minutes=5)  # cancelled orders never move again
    assert (await client.get(f"/api/orders/{o2['order_id']}", headers=h2)).json()[
        "status"
    ] == "CANCELLED"
    assert len((await client.get("/api/orders", headers=h2)).json()) == 1


async def test_my_orders_are_paged_newest_first(client: AsyncClient, seeded: AsyncEngine) -> None:
    h, other = await user(client), await user(client)
    dish = await plain_dish(seeded)
    ids = []
    for _ in range(3):
        await add(client, h, dish.id)
        r = await place(client, h, (await preview(client, h)).json()["confirmation_id"])
        ids.append(r.json()["order_id"])

    async def page(headers: dict[str, str], **params: int) -> list[str]:
        r = await client.get("/api/orders", headers=headers, params=params)
        return [o["order_id"] for o in r.json()]

    assert await page(h, limit=2) == [ids[2], ids[1]]
    assert await page(h, limit=2, offset=2) == [ids[0]]
    assert await page(other) == [], "another user's orders are never listed"
    assert (await client.get("/api/orders", headers=h, params={"limit": 0})).status_code == 422

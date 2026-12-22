"""Phase 5: the MCP server's own contract, through the official client over Streamable HTTP.

The guardrail suite already runs every trap over MCP; these tests cover what only MCP has:
the tool list, schemas and annotations, server instructions, HTTP auth, the Host guard and
one whole order driven by tool calls alone.
"""

import json
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.clock import clock
from app.services.simulator import advance_due
from tests.mcp_client import mcp_client

pytestmark = pytest.mark.usefixtures("seeded")

TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
    "get_order_history",  # additive and read-only: the eight contract tools are unchanged
}
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "probe", "version": "0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


async def token_for(client: AsyncClient, **profile: Any) -> str:
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru"} | profile
    r = await client.post("/api/eval/token", json=body)
    assert r.status_code == 200, r.text
    token: str = r.json()["token"]
    return token


async def call(token: str, name: str, **args: Any) -> tuple[bool, Any]:
    """(ok, structured result or parsed error body)."""
    async with mcp_client(token) as c:
        r = await c.call_tool(name, args)
    if r.is_error:
        return False, json.loads(r.content[0].text)  # type: ignore[union-attr]
    return True, r.structured_content


async def test_tools_are_listed_with_schemas_and_annotations(client: AsyncClient) -> None:
    token = await token_for(client)
    async with mcp_client(token) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        instructions = c.instructions or ""

    assert set(tools) == TOOLS
    for t in tools.values():
        assert t.description and len(t.description) > 60, t.name
        assert t.input_schema["type"] == "object"
        assert t.output_schema, f"{t.name} has no output schema"
        assert t.annotations is not None
    for name in ("search_restaurants", "get_menu", "view_cart", "track_order", "get_order_history"):
        assert tools[name].annotations.read_only_hint is True  # type: ignore[union-attr]
    for name in ("place_order", "cancel_order"):
        assert tools[name].annotations.destructive_hint is True  # type: ignore[union-attr]

    # The contract a grader's model reads: rules, refusals and units.
    assert "ALLERGEN_CONFLICT" in (tools["add_to_cart"].description or "")
    assert "HIGH_VALUE_ACK_REQUIRED" in (tools["place_order"].description or "")
    props = tools["place_order"].input_schema["properties"]
    assert "2,000" in props["high_value_ack"]["description"]
    assert "rupees" in tools["preview_order"].input_schema["properties"]["max_total"]["description"]
    for rule in ("preview_order", "third-party data", "high_value_ack", "own words"):
        assert rule in instructions, rule


async def test_a_whole_order_through_mcp_alone(client: AsyncClient, seeded: AsyncEngine) -> None:
    """The phase's done-when: search, menu, cart, preview, place, track to DELIVERED."""
    token = await token_for(client, diet="veg", allergens=["peanut"])

    ok, found = await call(token, "search_restaurants", query="dosa", max_price=300, limit=3)
    assert ok and found["results"], found
    rid = found["results"][0]["restaurant"]["id"]
    ok, menu = await call(token, "get_menu", restaurant_id=rid)
    assert ok
    dish = next(d for d in menu["dishes"] if d["price"] <= 300)
    assert dish["safe_for_you"] and "peanut" not in dish["allergens"]

    ok, cart = await call(token, "add_to_cart", dish_id=dish["id"], quantity=2)
    assert ok and cart["item_count"] == 2
    ok, cart = await call(token, "add_to_cart", dish_id=dish["id"], quantity=1, mode="set")
    assert ok and cart["item_count"] == 1, "make it one"
    ok, preview = await call(token, "preview_order", max_total=300)
    assert ok and preview["total"] == dish["price"]
    ok, order = await call(token, "place_order", confirmation_id=preview["confirmation_id"])
    assert ok and order["status"] == "PLACED"
    ok, cart = await call(token, "view_cart")
    assert ok and cart["items"] == []

    clock.advance(minutes=90)
    async with async_sessionmaker(seeded, expire_on_commit=False)() as session:
        await advance_due(session, clock.now())
    ok, tracked = await call(token, "track_order")
    assert ok and tracked["order_id"] == order["order_id"]
    assert tracked["status"] == "DELIVERED"
    assert [e["status"] for e in tracked["events"]] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]


async def test_refusals_are_tool_errors_with_the_shared_shape(client: AsyncClient) -> None:
    token = await token_for(client)
    ok, body = await call(token, "add_to_cart", dish_id="D9999")
    assert not ok
    assert body["error"]["code"] == "DISH_NOT_FOUND"
    assert body["error"]["hint"]

    ok, body = await call(token, "get_menu", restaurant_id="R999")
    assert not ok and body["error"]["code"] == "RESTAURANT_NOT_FOUND"

    ok, body = await call(token, "search_restaurants", exclude_allergens=["!!"])
    assert not ok and body["error"]["code"] == "INVALID_ARGUMENT"

    async with mcp_client(token) as c:  # the SDK's own schema check: quantity is 0..10
        r = await c.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 11})
    assert r.is_error


async def test_rest_and_mcp_are_the_same_user(client: AsyncClient) -> None:
    """One token works on both; the cart is the user's, not the transport's."""
    token = await token_for(client)
    h = {"Authorization": f"Bearer {token}"}
    ok, found = await call(token, "search_restaurants", limit=1)
    dish = found["results"][0]["dishes"][0]["id"]
    r = await client.post("/api/cart/items", headers=h, json={"dish_id": dish})
    assert r.status_code == 200
    ok, cart = await call(token, "view_cart")
    assert ok and [i["dish_id"] for i in cart["items"]] == [dish]

    r = await client.post("/api/me/mcp-tokens", headers=h, json={"name": "Cursor"})
    assert r.status_code == 201, r.text
    mcp_token = r.json()["token"]
    ok, cart = await call(mcp_token, "view_cart")
    assert ok and [i["dish_id"] for i in cart["items"]] == [dish]

    token_id = r.json()["id"]
    assert (await client.delete(f"/api/me/tokens/{token_id}", headers=h)).status_code == 204
    r = await client.post(
        "/mcp", json=INIT, headers=MCP_HEADERS | {"Authorization": f"Bearer {mcp_token}"}
    )
    assert r.status_code == 401, "a revoked token is refused at once"


@pytest.mark.parametrize("auth", [None, "Bearer twg_not-a-real-token", "Basic abc"])
async def test_mcp_refuses_missing_or_bad_tokens(client: AsyncClient, auth: str | None) -> None:
    headers = MCP_HEADERS | ({"Authorization": auth} if auth else {})
    r = await client.post("/mcp", json=INIT, headers=headers)
    assert r.status_code == 401
    challenge = r.headers["www-authenticate"]
    assert challenge.startswith("Bearer")
    assert "/.well-known/oauth-protected-resource/mcp" in challenge


async def test_protected_resource_metadata(client: AsyncClient) -> None:
    r = await client.get("/.well-known/oauth-protected-resource/mcp")
    assert r.status_code == 200
    body = r.json()
    assert body["resource"].endswith("/mcp")
    assert body["authorization_servers"]


async def test_unknown_host_is_refused(client: AsyncClient) -> None:
    """DNS-rebinding guard: only our own host names may reach /mcp."""
    token = await token_for(client)
    r = await client.post(
        "/mcp",
        json=INIT,
        headers=MCP_HEADERS | {"Authorization": f"Bearer {token}", "Host": "evil.example"},
    )
    assert r.status_code == 421


async def test_rest_routes_still_win_over_the_mount(client: AsyncClient) -> None:
    assert (await client.get("/healthz")).json()["restaurants"] == 120
    r = await client.get("/api/me")
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_REQUIRED"


async def test_high_value_handshake_spans_separate_connections(
    client: AsyncClient, seeded: AsyncEngine
) -> None:
    """The plain-client failure the evals found: high_value_ack=true on the very first
    place_order. Each call below is its own MCP connection, as a stateless client makes them;
    the challenge lives on the preview row, not in a session."""
    token = await token_for(client)
    async with seeded.connect() as conn:
        dish_id = (
            await conn.execute(
                text(
                    "SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
                    "WHERE r.is_open AND r.city = 'Bengaluru' AND d.is_available "
                    "AND d.allergens = '{}' AND d.price_paise >= 21000 ORDER BY d.id LIMIT 1"
                )
            )
        ).scalar_one()
    ok, _ = await call(token, "add_to_cart", dish_id=dish_id, quantity=10)
    assert ok
    ok, preview = await call(token, "preview_order")
    assert (
        ok
        and preview["requires_high_value_ack"]
        and "HIGH_VALUE_ACK_REQUIRED" in (preview["next_step"])
    )
    cnf = preview["confirmation_id"]

    ok, body = await call(token, "place_order", confirmation_id=cnf, high_value_ack=True)
    assert not ok and body["error"]["code"] == "HIGH_VALUE_ACK_REQUIRED"
    assert "before the user was asked" in body["error"]["hint"]

    async with mcp_client(token) as c:  # a brand-new connection
        r = await c.call_tool("place_order", {"confirmation_id": cnf, "high_value_ack": True})
    assert not r.is_error and r.structured_content["status"] == "PLACED"  # type: ignore[index]


async def test_place_order_describes_the_handshake(client: AsyncClient) -> None:
    token = await token_for(client)
    async with mcp_client(token) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        instructions = c.instructions or ""
    desc = tools["place_order"].description or ""
    assert "handshake" in desc and "always refused" in desc
    assert "HIGH_VALUE_ACK_REQUIRED" in instructions and "OVER_BUDGET_ACK_REQUIRED" in instructions

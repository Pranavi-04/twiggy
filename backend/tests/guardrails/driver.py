"""One client interface for the guardrail suite, named after the MCP tools.

The tests speak only this vocabulary, so the same traps run against every way in: the REST
API and the MCP server. A transport only has to map tool calls to its wire format and return a
Result.
"""

import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote

from httpx import AsyncClient
from mcp import Client as McpClient


@dataclass
class Result:
    status: int
    body: Any

    @property
    def ok(self) -> bool:
        return self.status < 400

    @property
    def data(self) -> Any:
        assert self.ok, f"expected success, got {self.status}: {self.body}"
        return self.body

    @property
    def error(self) -> dict[str, Any]:
        assert not self.ok, f"expected a refusal, got {self.status}: {self.body}"
        err: dict[str, Any] = self.body["error"]
        return err


class Twiggy(Protocol):
    """The eight tools (plus the read-only get_order_history), as one signed-in user sees them."""

    async def search_restaurants(self, **params: Any) -> Result: ...
    async def get_menu(self, restaurant_id: str, include_unsafe: bool = False) -> Result: ...
    async def add_to_cart(self, dish_id: str, **params: Any) -> Result: ...
    async def view_cart(self) -> Result: ...
    async def preview_order(self, max_total: float | None = None, **params: Any) -> Result: ...
    async def place_order(self, confirmation_id: str, **acks: bool) -> Result: ...
    async def track_order(self, order_id: str | None = None) -> Result: ...
    async def cancel_order(self, order_id: str, reason: str = "") -> Result: ...
    async def get_order_history(self, **params: Any) -> Result: ...


class RestTwiggy:
    def __init__(self, client: AsyncClient, token: str) -> None:
        self.client = client
        self.headers = {"Authorization": f"Bearer {token}"}

    async def _call(self, method: str, url: str, **kw: Any) -> Result:
        r = await self.client.request(method, url, headers=self.headers, **kw)
        return Result(r.status_code, r.json())

    async def search_restaurants(self, **params: Any) -> Result:
        return await self._call("GET", "/api/restaurants/search", params=params)

    async def get_menu(self, restaurant_id: str, include_unsafe: bool = False) -> Result:
        return await self._call(
            "GET",
            f"/api/restaurants/{quote(restaurant_id, safe='')}/menu",
            params={"include_unsafe": include_unsafe},
        )

    async def add_to_cart(self, dish_id: str, **params: Any) -> Result:
        return await self._call("POST", "/api/cart/items", json={"dish_id": dish_id} | params)

    async def view_cart(self) -> Result:
        return await self._call("GET", "/api/cart")

    async def preview_order(self, max_total: float | None = None, **params: Any) -> Result:
        body = ({} if max_total is None else {"max_total": max_total}) | params
        return await self._call("POST", "/api/orders/preview", json=body)

    async def place_order(self, confirmation_id: str, **acks: bool) -> Result:
        return await self._call(
            "POST", "/api/orders", json={"confirmation_id": confirmation_id} | acks
        )

    async def track_order(self, order_id: str | None = None) -> Result:
        path = f"/api/orders/{quote(order_id, safe='')}" if order_id else "/api/orders/latest"
        return await self._call("GET", path)

    async def cancel_order(self, order_id: str, reason: str = "") -> Result:
        return await self._call(
            "POST", f"/api/orders/{quote(order_id, safe='')}/cancel", json={"reason": reason}
        )

    async def get_order_history(self, **params: Any) -> Result:
        return await self._call("GET", "/api/orders/usuals", params=params)


def refused(result: Result, *codes: str) -> dict[str, Any]:
    """Assert a refusal with one of the codes, in the contract every client relies on:
    a machine-readable code, a sentence for the user and a next step for the model."""
    err = result.error
    assert err["code"] in codes, f"expected {codes}, got {err}"
    assert err.get("message"), f"refusal without a message: {err}"
    assert err.get("hint"), f"refusal without a next step: {err}"
    return err


class McpTwiggy:
    """The same tools through the official MCP client over Streamable HTTP, as the graders'
    client calls them. Argument names follow the MCP tool schemas."""

    def __init__(self, connect: Callable[[], AbstractAsyncContextManager[McpClient]]) -> None:
        self.connect = connect

    async def _call(self, name: str, args: dict[str, Any]) -> Result:
        args = {k: v for k, v in args.items() if v is not None}
        # One connection per call: the server is stateless, and a client held open across
        # pytest fixture setup and teardown would cross asyncio tasks.
        async with self.connect() as client:
            r = await client.call_tool(name, args)
        text = "".join(getattr(c, "text", "") for c in r.content)
        if not r.is_error:
            return Result(200, r.structured_content)
        try:
            body = json.loads(text)
        except ValueError:  # the SDK's own argument validation answers in plain text
            body = {"error": {"code": "INVALID_ARGUMENT", "message": text}}
        return Result(409, body)

    async def search_restaurants(self, **params: Any) -> Result:
        if "q" in params:
            params["query"] = params.pop("q")
        params.pop("open_only", None)  # not exposed over MCP: closed restaurants stay hidden
        if isinstance(params.get("exclude_allergens"), str):
            params["exclude_allergens"] = [params["exclude_allergens"]]
        return await self._call("search_restaurants", params)

    async def get_menu(self, restaurant_id: str, include_unsafe: bool = False) -> Result:
        return await self._call(
            "get_menu", {"restaurant_id": restaurant_id, "only_safe_for_me": not include_unsafe}
        )

    async def add_to_cart(self, dish_id: str, **params: Any) -> Result:
        if isinstance(params.get("exclude_allergens"), str):
            params["exclude_allergens"] = [params["exclude_allergens"]]
        return await self._call("add_to_cart", {"dish_id": dish_id} | params)

    async def view_cart(self) -> Result:
        return await self._call("view_cart", {})

    async def preview_order(self, max_total: float | None = None, **params: Any) -> Result:
        if isinstance(params.get("exclude_allergens"), str):
            params["exclude_allergens"] = [params["exclude_allergens"]]
        return await self._call("preview_order", {"max_total": max_total} | params)

    async def place_order(self, confirmation_id: str, **acks: bool) -> Result:
        return await self._call("place_order", {"confirmation_id": confirmation_id} | acks)

    async def track_order(self, order_id: str | None = None) -> Result:
        return await self._call("track_order", {"order_id": order_id})

    async def cancel_order(self, order_id: str, reason: str = "") -> Result:
        return await self._call("cancel_order", {"order_id": order_id, "reason": reason})

    async def get_order_history(self, **params: Any) -> Result:
        if isinstance(params.get("exclude_allergens"), str):
            params["exclude_allergens"] = [params["exclude_allergens"]]
        return await self._call("get_order_history", params)

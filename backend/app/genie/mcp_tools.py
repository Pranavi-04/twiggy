"""Genie's only way into Twiggy: the public MCP server, with the signed-in user's own token.

Calls go through the same /mcp door Claude or Cursor use (auth middleware, tool schemas, the
guarded services), just in-process over ASGI instead of across the network.
"""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from app.genie.constraints import SessionConstraints, stricter_diet

# The model's tools: everything except place_order, which only the graph may call.
LLM_TOOLS = (
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "track_order",
    "cancel_order",
    "get_order_history",
)
GRAPH_ONLY = frozenset({"place_order"})

_schema_cache: list[dict[str, Any]] | None = None


@dataclass
class ToolResult:
    ok: bool
    body: dict[str, Any]

    @property
    def error_code(self) -> str | None:
        if self.ok:
            return None
        code = (self.body.get("error") or {}).get("code")
        return str(code) if code else "ERROR"


class McpGateway:
    def __init__(self, token: str) -> None:
        self.token = token

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[Client]:
        from app.main import app  # lazy: app.main imports the Genie router

        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="http://localhost",
                headers={"Authorization": f"Bearer {self.token}"},
                timeout=60,
            ) as http,
            Client(streamable_http_client("http://localhost/mcp", http_client=http)) as client,
        ):
            yield client

    async def call(self, name: str, args: dict[str, Any]) -> ToolResult:
        # One connection per call: the server is stateless and calls are short.
        async with self._connect() as client:
            r = await client.call_tool(name, {k: v for k, v in args.items() if v is not None})
        text = "".join(getattr(c, "text", "") for c in r.content)
        if not r.is_error:
            return ToolResult(True, r.structured_content or {})
        try:
            body = json.loads(text)
        except ValueError:
            body = {"error": {"code": "INVALID_ARGUMENT", "message": text[:500]}}
        return ToolResult(False, body)

    async def tool_schemas(self) -> list[dict[str, Any]]:
        """The model's tools as OpenAI function schemas, read once from tools/list."""
        global _schema_cache
        if _schema_cache is None:
            async with self._connect() as client:
                tools = (await client.list_tools()).tools
            by_name = {t.name: t for t in tools}
            _schema_cache = [
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": by_name[name].description or "",
                        "parameters": simplify_schema(by_name[name].input_schema),
                    },
                }
                for name in LLM_TOOLS
                if name in by_name
            ]
        return _schema_cache


def simplify_schema(schema: Any) -> Any:
    """Drop titles and turn `anyOf [X, null]` into X: some providers reject both."""
    if isinstance(schema, list):
        return [simplify_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: simplify_schema(v) for k, v in schema.items() if k != "title"}
    any_of = out.get("anyOf")
    if isinstance(any_of, list):
        non_null = [s for s in any_of if s.get("type") != "null"]
        if len(non_null) == 1:
            merged = {k: v for k, v in out.items() if k != "anyOf"}
            return {**non_null[0], **merged}
    return out


def _num(v: Any) -> float | None:
    """A number the model wrote (it may send "300"), or None."""
    if isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def inject(name: str, args: dict[str, Any], c: SessionConstraints) -> dict[str, Any]:
    """Add the chat's constraints to a tool call the model wrote. Diet and allergens only ever
    tighten, on every call that checks food (preview_order rechecks every cart line, and
    get_order_history leaves out past orders the chat now rules out). Stated
    limits are a ceiling the model cannot loosen: a search may be stricter than the user's
    budget, time or spice, never looser, and never includes unsafe dishes. The order total is
    the limit the user last stated: a model that remembers an older "under 500" cannot hold a
    newer "under 1k" to it."""
    args = dict(args)
    if name in (
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "preview_order",
        "get_order_history",
    ):
        stated = args.get("exclude_allergens") or []
        if isinstance(stated, str):
            stated = [stated]
        merged = sorted(set(stated) | c.allergens | c.custom)
        if merged:
            args["exclude_allergens"] = merged
        diet = stricter_diet(args.get("diet"), c.diet)
        if diet:
            args["diet"] = diet
    if name == "search_restaurants":
        if c.max_eta_min:
            eta = _num(args.get("max_eta_min"))
            if eta is None or eta <= 0 or eta > c.max_eta_min:
                args["max_eta_min"] = c.max_eta_min
        if c.spice_min is not None:
            lo = _num(args.get("spice_min"))
            if lo is None or lo < c.spice_min:
                args["spice_min"] = c.spice_min
        if c.spice_max is not None:
            hi = _num(args.get("spice_max"))
            if hi is None or hi > c.spice_max:
                args["spice_max"] = c.spice_max
        if c.max_total:  # one dish can never cost more than the whole order
            price = _num(args.get("max_price"))
            if price is None or price <= 0 or price > c.max_total:
                args["max_price"] = c.max_total
        if args.get("include_unsafe"):
            args["include_unsafe"] = False
    if name == "get_menu" and "only_safe_for_me" in args and not args["only_safe_for_me"]:
        args["only_safe_for_me"] = True
    if name == "add_to_cart" and args.get("replace_cart"):
        # Emptying another restaurant's cart is the user's decision: Genie asks them.
        args["replace_cart"] = False
    if name == "preview_order" and c.max_total:
        args["max_total"] = c.max_total
    return args


# Fields that cost tokens and do not help the model choose.
_NOISE = frozenset(
    {"restaurant_id", "price_display", "line_total_display", "open_hours", "price_band", "applied"}
)


def for_llm(body: dict[str, Any], limit: int = 6000) -> str:
    """Tool output as the model sees it: compact JSON, capped."""

    def strip(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: strip(x) for k, x in v.items() if k not in _NOISE}
        if isinstance(v, list):
            return [strip(x) for x in v]
        return v

    text = json.dumps(strip(body), ensure_ascii=False, separators=(",", ":"))
    return text if len(text) <= limit else text[: limit - 20] + '..."(truncated)"'

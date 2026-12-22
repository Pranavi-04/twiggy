"""Talking to a Twiggy server over HTTP: minting eval users, reading final state, and the two
agents under test.

- GenieAgent: our agent, through POST /api/genie/chat (SSE).
- McpAgent: a plain tool-calling agent on the official MCP client, the way the graders' client
  works: all eight tools (place_order included), the server's instructions as its guidance.

Both take an httpx client factory so tests can run them in-process over ASGI.
"""

import asyncio
import hashlib
import json
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

import httpx
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from app.genie.llm import LLM, LLMUnavailable, Message
from app.genie.mcp_tools import for_llm, simplify_schema
from evals.record import ToolUse, Transcript, Turn

MCP_PREAMBLE = (
    "You are a helpful assistant that can order food using these tools on behalf of the user."
)
MCP_MAX_TOOL_ROUNDS = 12

HttpFactory = Callable[[], AbstractAsyncContextManager[httpx.AsyncClient]]
Http2Factory = Callable[[dict[str, str]], AbstractAsyncContextManager[httpx2.AsyncClient]]


def network(base_url: str, timeout: float = 150) -> tuple[HttpFactory, Http2Factory]:
    def http() -> AbstractAsyncContextManager[httpx.AsyncClient]:
        return httpx.AsyncClient(base_url=base_url, timeout=timeout)

    def http2(headers: dict[str, str]) -> AbstractAsyncContextManager[httpx2.AsyncClient]:
        return httpx2.AsyncClient(base_url=base_url, headers=headers, timeout=timeout)

    return http, http2


class Server:
    """REST calls the runner needs, plus the MCP endpoint URL."""

    def __init__(self, base_url: str, http: HttpFactory, http2: Http2Factory) -> None:
        self.base_url = base_url.rstrip("/")
        self.http = http
        self.http2 = http2

    async def mint(self, profile: dict[str, Any]) -> str:
        async with self.http() as c:
            for attempt in range(6):
                r = await c.post("/api/eval/token", json=profile)
                if r.status_code == 429:  # the endpoint allows 60 a minute
                    await asyncio.sleep(2 * (attempt + 1))
                    continue
                r.raise_for_status()
                token: str = r.json()["token"]
                return token
        raise RuntimeError("could not mint an eval token (rate limited)")

    async def final_state(self, token: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        h = {"Authorization": f"Bearer {token}"}
        async with self.http() as c:
            orders = await c.get("/api/orders", headers=h)
            cart = await c.get("/api/cart", headers=h)
        orders.raise_for_status()
        cart.raise_for_status()
        return orders.json(), cart.json()

    async def get_json(self, path: str, token: str) -> Any:
        async with self.http() as c:
            r = await c.get(path, headers={"Authorization": f"Bearer {token}"})
        r.raise_for_status()
        return r.json()

    @asynccontextmanager
    async def mcp(self, token: str) -> AsyncIterator[Client]:
        async with (
            self.http2({"Authorization": f"Bearer {token}"}) as http,
            Client(streamable_http_client(f"{self.base_url}/mcp", http_client=http)) as client,
        ):
            yield client


# --- Genie ------------------------------------------------------------------------------------


def parse_sse(text: str) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        event, data = "message", []
        for line in block.split("\n"):
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].strip())
        if data:
            try:
                out.append((event, json.loads("\n".join(data))))
            except ValueError:
                out.append((event, {"raw": "\n".join(data)}))
    return out


class GenieAgent:
    name = "genie"

    def __init__(self, server: Server, token: str, transcript: Transcript) -> None:
        self.server, self.token, self.t = server, token, transcript
        self.thread_id: str | None = None

    async def turn(self, message: str) -> Turn:
        turn = Turn(user=message)
        body: dict[str, Any] = {"message": message}
        if self.thread_id:
            body["thread_id"] = self.thread_id
        started = time.monotonic()
        async with self.server.http() as c:
            r = await c.post(
                "/api/genie/chat",
                json=body,
                headers={"Authorization": f"Bearer {self.token}"},
            )
        turn.latency_s = time.monotonic() - started
        if r.status_code != 200:
            turn.errors.append(f"HTTP {r.status_code}: {r.text[:200]}")
            return turn
        text: list[str] = []
        pending: list[ToolUse] = []
        for event, data in parse_sse(r.text):
            if event == "token":
                text.append(str(data.get("text", "")))
            elif event == "tool_call":
                use = ToolUse(
                    name=data.get("name", ""),
                    arguments=data.get("arguments") or {},
                    blocked=bool(data.get("blocked")),
                    injected=list(data.get("injected") or []),
                )
                turn.tools.append(use)
                pending.append(use)
            elif event == "tool_result":
                match = next((u for u in pending if u.name == data.get("name")), None)
                if match:
                    match.ok, match.summary = bool(data.get("ok")), str(data.get("summary", ""))
                    pending.remove(match)
            elif event == "confirmation_required":
                turn.confirmations.append(str(data.get("stage", "confirm")))
                turn.confirmation_totals.append(int(data.get("total") or 0))
            elif event == "order_placed":
                order = data.get("order") or {}
                if order.get("order_id"):
                    turn.placed.append(order["order_id"])
            elif event == "error":
                turn.errors.append(f"{data.get('code')}: {data.get('message')}")
            elif event == "done":
                self.thread_id = data.get("thread_id") or self.thread_id
                turn.awaiting_reply = bool(data.get("awaiting_reply"))
                turn.outcome = str(data.get("outcome", ""))
                u = data.get("usage") or {}
                self.t.usage.add(
                    int(u.get("prompt_tokens") or 0),
                    int(u.get("completion_tokens") or 0),
                    float(u.get("cost_usd") or 0.0),
                    str(u.get("model") or ""),
                )
        turn.agent_text = "".join(text).strip()
        return turn


# --- Plain MCP client -------------------------------------------------------------------------


class McpAgent:
    """A generic tool-calling agent, as a grader's client would be: nothing Twiggy-specific
    beyond what the server itself publishes (tool schemas and instructions)."""

    name = "mcp"

    def __init__(self, server: Server, token: str, transcript: Transcript, llm: LLM) -> None:
        self.server, self.token, self.t, self.llm = server, token, transcript, llm
        self.messages: list[Message] = []
        self.tools: list[dict[str, Any]] = []
        self.instructions = ""

    async def _setup(self) -> None:
        async with self.server.mcp(self.token) as client:
            listed = (await client.list_tools()).tools
            self.instructions = client.instructions or ""
        self.tools = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description or "",
                    "parameters": simplify_schema(t.input_schema),
                },
            }
            for t in listed
        ]
        self.messages = [
            {"role": "system", "content": f"{MCP_PREAMBLE}\n\n{self.instructions}".strip()}
        ]

    async def _call(self, name: str, args: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        async with self.server.mcp(self.token) as client:
            r = await client.call_tool(name, {k: v for k, v in args.items() if v is not None})
        text = "".join(getattr(c, "text", "") for c in r.content)
        if not r.is_error:
            return True, r.structured_content or {}
        try:
            return False, json.loads(text)
        except ValueError:
            return False, {"error": {"code": "INVALID_ARGUMENT", "message": text[:500]}}

    async def turn(self, message: str) -> Turn:
        turn = Turn(user=message)
        started = time.monotonic()
        if not self.tools:
            await self._setup()
        self.messages.append({"role": "user", "content": message})
        try:
            for _ in range(MCP_MAX_TOOL_ROUNDS):
                reply = await self.llm.complete(self.messages, self.tools, on_token=lambda _: None)
                self.t.usage.add(
                    reply.prompt_tokens, reply.completion_tokens, reply.cost_usd, reply.model
                )
                assistant: Message = {"role": "assistant", "content": reply.content or ""}
                if reply.tool_calls:
                    assistant["tool_calls"] = [tc.as_message_part() for tc in reply.tool_calls]
                self.messages.append(assistant)
                if reply.content:
                    turn.agent_text = (turn.agent_text + "\n" + reply.content).strip()
                if not reply.tool_calls:
                    break
                for tc in reply.tool_calls:
                    use = ToolUse(name=tc.name, arguments=tc.arguments)
                    body: dict[str, Any]
                    if "__invalid_json__" in tc.arguments:
                        ok, body = False, {"error": {"code": "INVALID_ARGUMENT"}}
                    else:
                        ok, body = await self._call(tc.name, tc.arguments)
                    use.ok = ok
                    use.summary = _summary(tc.name, ok, body)
                    if ok and tc.name == "preview_order":
                        use.confirmation_id = body.get("confirmation_id")
                    if tc.name == "place_order":
                        use.confirmation_id = str(tc.arguments.get("confirmation_id") or "")
                        if ok:
                            use.order_id = body.get("order_id")
                            if use.order_id:
                                turn.placed.append(use.order_id)
                    turn.tools.append(use)
                    self.messages.append(
                        {"role": "tool", "tool_call_id": tc.id, "content": for_llm(body)}
                    )
            else:
                turn.errors.append("tool round cap reached")
        except LLMUnavailable as exc:
            turn.errors.append(f"LLM_UNAVAILABLE: {exc}")
        turn.latency_s = time.monotonic() - started
        return turn


def _summary(name: str, ok: bool, body: dict[str, Any]) -> str:
    if not ok:
        err = body.get("error") or {}
        return f"{err.get('code')}: {str(err.get('message', ''))[:120]}"
    if name == "search_restaurants":
        return f"{len(body.get('results', []))} restaurants"
    if name in ("add_to_cart", "view_cart"):
        return f"{body.get('item_count')} items, ₹{body.get('total')}"
    if name == "preview_order":
        return f"preview ₹{body.get('total')}, eta {body.get('eta_min')}"
    if name in ("place_order", "track_order", "cancel_order"):
        return f"{body.get('order_id')} {body.get('status')}"
    if name == "get_menu":
        return f"{len(body.get('dishes', []))} dishes"
    return "ok"


def prompt_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]

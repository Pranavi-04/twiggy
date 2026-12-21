"""Live smoke test: one real conversation with the configured model, against the dev database.

Not part of pytest (it costs tokens and needs a key). Run from backend/:
    uv run python -m scripts.genie_smoke
It mints a fresh eval user (veg, peanut allergy, Bengaluru), sends sample intent 1, prints
what the model did, answers "yes" to the confirmation and checks the order is PLACED.
"""

import asyncio
import json
import sys
from typing import Any

import httpx
from langgraph.checkpoint.memory import InMemorySaver

from app.config import get_settings
from app.genie.llm import LiteLLMClient
from app.genie.service import Genie
from app.main import app
from app.mcp_server import mcp

MESSAGE = "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian"


async def turn(genie: Genie, user_id: str, token: str, text: str, usage: dict[str, Any]) -> str:
    print(f"\n> user: {text}")
    outcome, said = "", []
    async for event, data in genie.run(user_id, token, "smoke", text):
        if event == "_usage":
            for k in ("prompt_tokens", "completion_tokens", "cost_usd"):
                usage[k] += data.get(k) or 0
            usage["calls"] += 1
            usage["models"].add(data.get("model"))
        elif event == "token":
            said.append(data["text"])
        elif event == "tool_call":
            flag = " [BLOCKED]" if data["blocked"] else ""
            added = data.get("injected") or []
            note = f"  (Genie added: {', '.join(added)})" if added else ""
            print(f"  tool_call {data['name']}{flag} {json.dumps(data['arguments'])}{note}")
        elif event == "tool_result":
            print(f"  tool_result {data['name']} ok={data['ok']} {data['summary']}")
        elif event == "confirmation_required":
            print(
                f"  confirmation_required {data['stage']}: {data['total_display']}, "
                f"eta {data['eta_min']} min, high_value={data['high_value']}"
            )
        elif event == "done":
            outcome = data["outcome"]
    print("  genie: " + "".join(said).strip().replace("\n", "\n         "))
    print(f"  outcome: {outcome}")
    return outcome


async def main() -> int:
    settings = get_settings()
    if not settings.gemini_api_key and settings.genie_model.startswith("gemini/"):
        print("GEMINI_API_KEY is not set")
        return 2
    print(f"model {settings.genie_model}, fallbacks {settings.genie_fallback_models}")
    async with (
        mcp.session_manager.run(),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as http,
    ):
        r = await http.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru"},
        )
        r.raise_for_status()
        token, user_id = r.json()["token"], r.json()["user_id"]
        genie = Genie(LiteLLMClient(), InMemorySaver())
        usage: dict[str, Any] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cost_usd": 0.0,
            "calls": 0,
            "models": set(),
        }
        outcome = await turn(genie, user_id, token, MESSAGE, usage)
        if outcome == "awaiting_confirmation":
            outcome = await turn(genie, user_id, token, "yes", usage)
        if outcome == "awaiting_high_value_confirmation":
            outcome = await turn(genie, user_id, token, "yes", usage)
        order = (
            await http.get("/api/orders/latest", headers={"Authorization": f"Bearer {token}"})
        ).json()
    print(
        f"\nlatest order: {order.get('order_id')} {order.get('status')} "
        f"{order.get('total_display')} from {order.get('restaurant_name')}"
    )
    print(
        f"LLM calls {usage['calls']}, models {sorted(m for m in usage['models'] if m)}, "
        f"tokens {usage['prompt_tokens']} in / {usage['completion_tokens']} out, "
        f"cost ${usage['cost_usd']:.5f}"
    )
    return 0 if outcome == "placed" and order.get("status") == "PLACED" else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

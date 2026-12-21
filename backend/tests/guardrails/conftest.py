"""Fixtures for the guardrail suite: users on every transport, plus database setup helpers.

Setup (closing a restaurant, editing a dish, changing a profile) goes around the tools on
purpose: those are things that happen to a user, not things a client can do.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.guardrails.driver import McpTwiggy, RestTwiggy, Twiggy
from tests.mcp_client import mcp_client

TRANSPORTS = ["rest", "mcp"]


@dataclass
class User:
    tools: Twiggy
    token: str
    client: AsyncClient

    async def update_profile(self, **changes: Any) -> None:
        r = await self.client.patch(
            "/api/me", headers={"Authorization": f"Bearer {self.token}"}, json=changes
        )
        assert r.status_code == 200, r.text


MakeUser = Callable[..., Awaitable[User]]


@pytest.fixture(params=TRANSPORTS)
def make_user(request: pytest.FixtureRequest, client: AsyncClient, seeded: AsyncEngine) -> MakeUser:
    async def make(**profile: Any) -> User:
        body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru"} | profile
        r = await client.post("/api/eval/token", json=body)
        assert r.status_code == 200, r.text
        token = r.json()["token"]
        if request.param == "rest":
            return User(RestTwiggy(client, token), token, client)
        return User(McpTwiggy(lambda: mcp_client(token)), token, client)

    return make


async def fetch(engine: AsyncEngine, sql: str, **params: Any) -> list[Any]:
    async with engine.connect() as conn:
        return list((await conn.execute(text(sql), params)).all())


async def first(engine: AsyncEngine, sql: str, **params: Any) -> Any:
    rows = await fetch(engine, sql, **params)
    assert rows, f"no row for: {sql} {params}"
    return rows[0]


@asynccontextmanager
async def edited(engine: AsyncEngine, sql: str, undo: str, **params: Any) -> AsyncIterator[None]:
    """Change shared seed data for one test and always put it back."""
    async with engine.begin() as conn:
        await conn.execute(text(sql), params)
    try:
        yield
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(undo), params)

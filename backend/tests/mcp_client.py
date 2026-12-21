"""Connect the official MCP client to the app in-process, over real Streamable HTTP."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from app.main import app


@asynccontextmanager
async def mcp_client(token: str | None, host: str = "localhost") -> AsyncIterator[Client]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with (
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=f"http://{host}", headers=headers
        ) as http,
        Client(streamable_http_client(f"http://{host}/mcp", http_client=http)) as client,
    ):
        yield client

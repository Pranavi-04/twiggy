"""Running Genie for one chat message: resume or start the thread, stream its events."""

import asyncio
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app import db
from app.config import Settings, get_settings
from app.genie.graph import GenieContext, build_graph
from app.genie.llm import LLM
from app.genie.mcp_tools import McpGateway
from app.services.catalog import food_vocabulary

log = logging.getLogger(__name__)


class Genie:
    def __init__(self, llm: LLM, checkpointer: Any, settings: Settings | None = None) -> None:
        self.llm = llm
        self.settings = settings or get_settings()
        self.graph = build_graph(checkpointer)
        self._vocabulary: frozenset[str] | None = None

    async def vocabulary(self) -> frozenset[str]:
        """The catalogue's food words, read once. The catalogue is public, static seed data,
        so this one read goes to the database directly rather than through a tool."""
        if self._vocabulary is None:
            try:
                async with db.SessionLocal() as session:
                    words = await food_vocabulary(session)
            except Exception:  # never fail a chat over it: the built-in lexicon still works
                log.exception("Genie: could not load the food vocabulary")
                return frozenset()
            if words:
                self._vocabulary = words
            return words
        return self._vocabulary

    @staticmethod
    def thread_key(user_id: object, thread_id: str) -> str:
        """Threads are namespaced by user, so a guessed thread id opens a fresh chat."""
        return f"{user_id}:{thread_id}"

    async def run(
        self, user_id: object, token: str, thread_id: str, message: str, gateway: Any = None
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """Yield (event, data). Internal events start with '_'. Ends with 'done'."""
        config: Any = {"configurable": {"thread_id": self.thread_key(user_id, thread_id)}}
        snapshot = await self.graph.aget_state(config)
        payload: Any = (
            Command(resume=message)
            if snapshot.interrupts
            else {"messages": [{"role": "user", "content": message}]}
        )
        ctx = GenieContext(
            gateway=gateway or McpGateway(token),
            llm=self.llm,
            max_tool_rounds=self.settings.genie_max_tool_rounds,
            vocabulary=await self.vocabulary(),
        )
        async for chunk in self.graph.astream(payload, config, context=ctx, stream_mode="custom"):
            yield chunk["event"], chunk["data"]
        snapshot = await self.graph.aget_state(config)
        yield (
            "done",
            {
                "thread_id": thread_id,
                "outcome": snapshot.values.get("outcome", "replied"),
                "awaiting_reply": bool(snapshot.interrupts),
            },
        )


def _psycopg_async_ok() -> bool:
    """Async psycopg cannot use the Windows ProactorEventLoop (the default there)."""
    if sys.platform != "win32":
        return True
    return not isinstance(asyncio.get_running_loop(), asyncio.ProactorEventLoop)


def _psycopg_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


@asynccontextmanager
async def open_checkpointer(settings: Settings | None = None) -> AsyncIterator[Any]:
    """Postgres keeps chats across restarts. Falls back to memory when psycopg cannot load
    (e.g. a Windows dev box whose policy blocks its DLL), and says so in the log."""
    settings = settings or get_settings()
    if settings.genie_checkpointer == "memory":
        yield InMemorySaver()
        return
    if not _psycopg_async_ok():
        log.warning("Genie: psycopg cannot run on this event loop (Windows); using memory")
        yield InMemorySaver()
        return
    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import AsyncConnectionPool
    except ImportError as exc:
        log.warning("Genie: Postgres checkpointer unavailable (%s); using memory", exc)
        yield InMemorySaver()
        return
    pool: Any = AsyncConnectionPool(
        _psycopg_url(settings.database_url),
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        min_size=1,
        max_size=5,
        open=False,
    )
    await pool.open()
    try:
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        yield saver
    finally:
        await pool.close()

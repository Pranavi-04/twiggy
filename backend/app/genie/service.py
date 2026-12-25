"""Running Genie for one chat message: resume or start the thread, stream its events."""

import asyncio
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from app import db
from app.config import Settings, get_settings
from app.genie.graph import GenieContext, build_graph
from app.genie.llm import LLM
from app.genie.mcp_tools import McpGateway
from app.services.catalog import food_vocabulary

log = logging.getLogger(__name__)


class Genie:
    def __init__(
        self,
        llm: LLM,
        checkpointer: Any,
        settings: Settings | None = None,
        store: Any = None,
    ) -> None:
        self.llm = llm
        self.settings = settings or get_settings()
        # The store keeps what lasts across a user's chats (the cart lines they kept).
        self.graph = build_graph(checkpointer, store if store is not None else InMemoryStore())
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
async def _postgres_pool(settings: Settings, what: str) -> AsyncIterator[Any]:
    """A psycopg pool for LangGraph's Postgres classes, or None when psycopg cannot run here
    (e.g. a Windows dev box whose policy blocks its DLL), said in the log."""
    if settings.genie_checkpointer == "memory":
        yield None
        return
    if not _psycopg_async_ok():
        log.warning("Genie: psycopg cannot run on this event loop (Windows); %s in memory", what)
        yield None
        return
    try:
        from psycopg.rows import dict_row
        from psycopg_pool import AsyncConnectionPool
    except ImportError as exc:
        log.warning("Genie: Postgres %s unavailable (%s); using memory", what, exc)
        yield None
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
        yield pool
    finally:
        await pool.close()


@asynccontextmanager
async def open_checkpointer(settings: Settings | None = None) -> AsyncIterator[Any]:
    """Postgres keeps chats across restarts; memory when Postgres cannot be used."""
    async with _postgres_pool(settings or get_settings(), "checkpointer") as pool:
        if pool is None:
            yield InMemorySaver()
            return
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        yield saver


@asynccontextmanager
async def open_store(settings: Settings | None = None) -> AsyncIterator[Any]:
    """What Genie remembers across a user's chats (the cart lines they kept), in Postgres;
    memory when Postgres cannot be used."""
    async with _postgres_pool(settings or get_settings(), "store") as pool:
        if pool is None:
            yield InMemoryStore()
            return
        from langgraph.store.postgres.aio import AsyncPostgresStore

        store = AsyncPostgresStore(pool)
        await store.setup()
        yield store

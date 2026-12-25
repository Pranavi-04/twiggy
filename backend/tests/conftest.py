import asyncio
from collections.abc import AsyncIterator, Iterator

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app import db
from app.clock import clock
from app.config import BACKEND_DIR, get_settings
from app.db import get_session, make_engine
from app.main import app
from app.mcp_server import mcp
from app.ratelimit import ALL_LIMITERS
from app.seed.load_dataset import load


@pytest.fixture(scope="session")
def migrated_db_url() -> Iterator[str]:
    """A fresh schema in the test database, rebuilt once per test session."""
    url = get_settings().test_database_url
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.attributes["dburl"] = url
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield url


@pytest.fixture(scope="session")
async def engine(migrated_db_url: str) -> AsyncIterator[AsyncEngine]:
    eng = make_engine(migrated_db_url)
    async with eng.connect() as conn:
        await conn.execute(text("SELECT 1"))
    yield eng
    await eng.dispose()


@pytest.fixture(scope="session")
async def client(engine: AsyncEngine) -> AsyncIterator[AsyncClient]:
    """The real app, with its database sessions pointed at the test database."""
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    # The MCP server opens its own sessions (it is not a FastAPI route), so point it here too,
    # and start its session manager: ASGITransport does not run the app's lifespan.
    original_maker = db.SessionLocal
    db.SessionLocal = maker
    started, stop = asyncio.Event(), asyncio.Event()

    async def _serve_mcp() -> None:
        # anyio cancel scopes must be entered and left by one task, and pytest-asyncio tears
        # session fixtures down in another, so the manager lives in a task of its own.
        async with mcp.session_manager.run():
            started.set()
            await stop.wait()

    mcp_task = asyncio.create_task(_serve_mcp())
    await started.wait()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as c:
        yield c
    stop.set()
    await mcp_task
    db.SessionLocal = original_maker
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _reset_rate_limits() -> None:
    for limiter in ALL_LIMITERS:
        limiter.reset()


@pytest.fixture(autouse=True)
def _no_weather_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never reach the real weather service."""
    monkeypatch.setattr(get_settings(), "weather_enabled", False)


@pytest.fixture(autouse=True)
def _reset_clock() -> Iterator[None]:
    clock.reset()
    yield
    clock.reset()


@pytest.fixture(scope="session")
async def seeded(engine: AsyncEngine) -> AsyncEngine:
    """The dataset loaded into the test database (once per session)."""
    await load(get_settings().dataset_dir, engine)
    return engine

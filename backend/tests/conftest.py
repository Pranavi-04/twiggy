from collections.abc import AsyncIterator, Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import BACKEND_DIR, get_settings
from app.db import make_engine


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

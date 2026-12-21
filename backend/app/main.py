import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import api_router
from app.config import get_settings
from app.db import SessionLocal, get_session
from app.errors import install_error_handlers
from app.services.simulator import run_simulator


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    stop = asyncio.Event()
    task = None
    if get_settings().simulator_enabled:
        task = asyncio.create_task(run_simulator(SessionLocal, stop))
    yield
    stop.set()
    if task:
        with contextlib.suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="Twiggy", version="0.3.0", lifespan=lifespan)
install_error_handlers(app)
app.include_router(api_router, prefix="/api")


@app.get("/healthz", tags=["meta"])
async def healthz(session: Annotated[AsyncSession, Depends(get_session)]) -> dict[str, object]:
    restaurants = await session.scalar(text("SELECT count(*) FROM restaurants"))
    dishes = await session.scalar(text("SELECT count(*) FROM dishes"))
    return {"status": "ok", "restaurants": restaurants, "dishes": dishes}

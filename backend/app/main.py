import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import api_router
from app.config import get_settings
from app.db import SessionLocal, get_session
from app.errors import http_error, install_error_handlers
from app.genie.llm import LiteLLMClient
from app.genie.service import Genie, open_checkpointer, open_store
from app.logs import RequestIdMiddleware, configure_logging
from app.mcp_server import mcp, mcp_app
from app.services.dish_tags import run_tagger
from app.services.live import hub as live_hub
from app.services.simulator import run_simulator
from app.web import router as web_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    stop = asyncio.Event()
    async with contextlib.AsyncExitStack() as stack:
        await stack.enter_async_context(mcp.session_manager.run())  # or every /mcp call fails
        if settings.genie_enabled:
            checkpointer = await stack.enter_async_context(open_checkpointer(settings))
            store = await stack.enter_async_context(open_store(settings))
            app.state.genie = Genie(LiteLLMClient(), checkpointer, settings, store)
        tasks = []
        if settings.simulator_enabled:
            tasks.append(asyncio.create_task(run_simulator(SessionLocal, stop)))
        # Gemini needs its key here; any other provider reads its own env var.
        has_model = bool(settings.gemini_api_key) or not settings.genie_model.startswith("gemini/")
        if settings.dish_tagging_enabled and has_model:
            tasks.append(asyncio.create_task(run_tagger(SessionLocal, LiteLLMClient(), stop)))
        if settings.live_events_enabled:
            tasks.append(asyncio.create_task(live_hub.run(settings.database_url, stop)))
        yield
        stop.set()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task


configure_logging(get_settings().log_format, get_settings().log_level)
app = FastAPI(title="Twiggy", version="1.0.0", lifespan=lifespan)
app.add_middleware(RequestIdMiddleware)
install_error_handlers(app)
app.include_router(api_router, prefix="/api")


@app.get("/healthz", tags=["meta"])
async def healthz(session: Annotated[AsyncSession, Depends(get_session)]) -> dict[str, object]:
    restaurants = await session.scalar(text("SELECT count(*) FROM restaurants"))
    dishes = await session.scalar(text("SELECT count(*) FROM dishes"))
    return {"status": "ok", "restaurants": restaurants, "dishes": dishes}


app.include_router(web_router)  # "/" and "/assets/*" only


# Mounted last so /api, /healthz and the web app win. Serves POST /mcp and the OAuth
# protected-resource metadata at /.well-known/oauth-protected-resource/mcp.
mcp_app.add_exception_handler(StarletteHTTPException, http_error)  # type: ignore[arg-type]
app.mount("/", mcp_app)

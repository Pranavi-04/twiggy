from typing import Annotated

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import api_router
from app.db import get_session
from app.errors import install_error_handlers

app = FastAPI(title="Twiggy", version="0.2.0")
install_error_handlers(app)
app.include_router(api_router, prefix="/api")


@app.get("/healthz", tags=["meta"])
async def healthz(session: Annotated[AsyncSession, Depends(get_session)]) -> dict[str, object]:
    restaurants = await session.scalar(text("SELECT count(*) FROM restaurants"))
    dishes = await session.scalar(text("SELECT count(*) FROM dishes"))
    return {"status": "ok", "restaurants": restaurants, "dishes": dishes}

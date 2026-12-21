from typing import Annotated

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session

app = FastAPI(title="Twiggy")


@app.get("/healthz")
async def healthz(session: Annotated[AsyncSession, Depends(get_session)]) -> dict[str, object]:
    restaurants = await session.scalar(text("SELECT count(*) FROM restaurants"))
    dishes = await session.scalar(text("SELECT count(*) FROM dishes"))
    return {"status": "ok", "restaurants": restaurants, "dishes": dishes}

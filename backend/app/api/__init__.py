from fastapi import APIRouter

from app.api import auth, commerce, eval, genie, groups, me, meta, tracking

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(me.router)
api_router.include_router(eval.router)
api_router.include_router(meta.router)
api_router.include_router(commerce.router)
api_router.include_router(groups.router)
api_router.include_router(tracking.router)
api_router.include_router(genie.router)

from fastapi import APIRouter, Request

from app.api.deps import Session
from app.config import get_settings
from app.errors import AppError
from app.ratelimit import client_ip, eval_limiter
from app.schemas import EvalTokenIn, EvalTokenOut
from app.services import accounts

router = APIRouter(prefix="/eval", tags=["eval"])


@router.post("/token")
async def eval_token(body: EvalTokenIn, request: Request, session: Session) -> EvalTokenOut:
    """Create a fresh test user with this profile and return a bearer token for REST and MCP.

    Body: {"diet": "veg|egg|jain|nonveg", "allergens": [...], "city": "...", "budget": rupees}.
    """
    if not get_settings().eval_endpoint_enabled:
        raise AppError("NOT_FOUND", "Not found.", status=404)
    eval_limiter.check(client_ip(request))
    user, profile, raw = await accounts.create_eval_user(session, body)
    await session.commit()
    return EvalTokenOut(token=raw, user_id=user.id, profile=accounts.profile_out(user, profile))

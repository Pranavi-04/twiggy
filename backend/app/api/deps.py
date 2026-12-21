from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.services.accounts import Principal, authenticate

_bearer = HTTPBearer(auto_error=False, description="Twiggy token (twg_...)")
_CHALLENGE = {"WWW-Authenticate": "Bearer"}

Session = Annotated[AsyncSession, Depends(get_session)]


async def current_principal(
    session: Session,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    if creds is None:
        raise AppError(
            "AUTH_REQUIRED",
            "Send a token in the Authorization header.",
            status=401,
            hint="Authorization: Bearer <token>. Get one from /api/auth/login or /api/eval/token.",
            headers=_CHALLENGE,
        )
    principal = await authenticate(session, creds.credentials)
    if principal is None:
        raise AppError(
            "TOKEN_INVALID",
            "This token is unknown, expired or revoked.",
            status=401,
            headers=_CHALLENGE,
        )
    return principal


CurrentUser = Annotated[Principal, Depends(current_principal)]

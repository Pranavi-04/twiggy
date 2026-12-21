from fastapi import APIRouter, Request, status

from app.api.deps import CurrentUser, Session
from app.ratelimit import client_ip, login_limiter, signup_limiter
from app.schemas import LoginIn, SignupIn, TokenOut
from app.services import accounts

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/signup", status_code=status.HTTP_201_CREATED)
async def signup(body: SignupIn, request: Request, session: Session) -> TokenOut:
    signup_limiter.check(client_ip(request))
    user, raw, token = await accounts.signup(session, body.email, body.password, body)
    await session.commit()
    return TokenOut(token=raw, user_id=user.id, expires_at=token.expires_at)


@router.post("/login")
async def login(body: LoginIn, request: Request, session: Session) -> TokenOut:
    login_limiter.check(f"{client_ip(request)}:{body.email.lower()}")
    user, raw, token = await accounts.login(session, body.email, body.password)
    await session.commit()
    return TokenOut(token=raw, user_id=user.id, expires_at=token.expires_at)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(principal: CurrentUser, session: Session) -> None:
    await accounts.revoke_token(session, principal.user_id, principal.token_id)
    await session.commit()

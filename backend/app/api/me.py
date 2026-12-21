import uuid

from fastapi import APIRouter, status

from app.api.deps import CurrentUser, Session
from app.models import AuthToken
from app.schemas import McpTokenCreated, McpTokenIn, ProfileOut, ProfilePatch, TokenInfo
from app.services import accounts

router = APIRouter(prefix="/me", tags=["me"])


def _info(t: AuthToken, current_id: uuid.UUID) -> TokenInfo:
    return TokenInfo(
        id=t.id,
        kind=t.kind,
        label=t.label,
        created_at=t.created_at,
        expires_at=t.expires_at,
        last_used_at=t.last_used_at,
        current=t.id == current_id,
    )


@router.get("")
async def read_me(principal: CurrentUser, session: Session) -> ProfileOut:
    user, profile = await accounts.get_profile(session, principal.user_id)
    return accounts.profile_out(user, profile)


@router.patch("")
async def patch_me(body: ProfilePatch, principal: CurrentUser, session: Session) -> ProfileOut:
    user, profile = await accounts.update_profile(session, principal.user_id, body)
    await session.commit()
    return accounts.profile_out(user, profile)


@router.get("/tokens")
async def list_tokens(principal: CurrentUser, session: Session) -> list[TokenInfo]:
    tokens = await accounts.list_tokens(session, principal.user_id)
    return [_info(t, principal.token_id) for t in tokens]


@router.post("/mcp-tokens", status_code=status.HTTP_201_CREATED)
async def create_mcp_token(
    body: McpTokenIn, principal: CurrentUser, session: Session
) -> McpTokenCreated:
    raw, token = await accounts.issue_token(session, principal.user_id, "mcp", body.label)
    await session.commit()
    return McpTokenCreated(token=raw, **_info(token, principal.token_id).model_dump())


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_token(token_id: uuid.UUID, principal: CurrentUser, session: Session) -> None:
    await accounts.revoke_token(session, principal.user_id, token_id)
    await session.commit()

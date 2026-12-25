"""Group orders: a shared link where friends add their own dishes and the host orders."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Path, status

from app.api.deps import Ctx, Session
from app.schemas_commerce import GroupCreateIn, GroupItemIn, GroupOut, PreviewOut
from app.services import groups

router = APIRouter(prefix="/groups", tags=["groups"])

Code = Annotated[str, Path(max_length=40)]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_group(body: GroupCreateIn, ctx: Ctx, session: Session) -> GroupOut:
    """Start a group order at one restaurant, optionally with the host's first dishes. The
    host's own cart is not touched. Share the code: anyone signed in who has it can join."""
    out = await groups.create(session, ctx, body)
    await session.commit()
    return out


@router.get("/{code}")
async def view_group(code: Code, ctx: Ctx, session: Session) -> GroupOut:
    """The group order. Until the caller joins, only the host's name, restaurant and status."""
    return await groups.view(session, ctx, code)


@router.post("/{code}/join")
async def join_group(code: Code, ctx: Ctx, session: Session) -> GroupOut:
    out = await groups.join(session, ctx, code)
    await session.commit()
    return out


@router.put("/{code}/items")
async def set_my_item(code: Code, body: GroupItemIn, ctx: Ctx, session: Session) -> GroupOut:
    """Set how many of a dish the caller wants (0 removes it). Checked against the caller's
    own diet and allergens."""
    out = await groups.set_item(session, ctx, code, body)
    await session.commit()
    return out


@router.delete("/{code}/members/{member_id}")
async def remove_member(code: Code, member_id: uuid.UUID, ctx: Ctx, session: Session) -> GroupOut:
    """The host removes someone, or a member leaves."""
    out = await groups.remove_member(session, ctx, code, member_id)
    await session.commit()
    return out


@router.post("/{code}/preview")
async def preview_group(code: Code, ctx: Ctx, session: Session) -> PreviewOut:
    """Host only. Locks the group and returns a confirmation id; place it with POST
    /api/orders. Reopening the group makes the id useless."""
    out = await groups.preview(session, ctx, code)
    await session.commit()
    return out


@router.post("/{code}/reopen")
async def reopen_group(code: Code, ctx: Ctx, session: Session) -> GroupOut:
    out = await groups.reopen(session, ctx, code)
    await session.commit()
    return out


@router.post("/{code}/cancel")
async def cancel_group(code: Code, ctx: Ctx, session: Session) -> GroupOut:
    out = await groups.cancel(session, ctx, code)
    await session.commit()
    return out

"""Group orders: friends add dishes from one restaurant through a shared link, the host orders.

Rules enforced here:
- Only someone with the link's code can join, and only members see who ordered what.
- Members change their own dishes, only while the group is OPEN. Each dish is checked against
  the profile of the person adding it, then again at preview and at place (group_basket.py).
- Only the host previews (which locks the group), reopens, cancels or places the order.
- Every change locks the group row and bumps its version, so a confirmation id is valid only
  for exactly what the host saw.
"""

import secrets
import uuid
from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import clock
from app.config import get_settings
from app.errors import AppError
from app.models import Dish, GroupItem, GroupMember, GroupOrder, Order, Profile
from app.schemas import format_rupees
from app.schemas_commerce import (
    GroupCreateIn,
    GroupItemIn,
    GroupMemberOut,
    GroupOrderStatus,
    GroupOut,
    PreviewOut,
)
from app.services import cart as carts
from app.services import group_basket, orders
from app.services.catalog import get_restaurant, restaurant_is_open, violations_for
from app.services.context import UserContext, load_context


def status_of(g: GroupOrder) -> str:
    if g.status in ("OPEN", "LOCKED") and g.expires_at <= clock.now():
        return "EXPIRED"
    return g.status


async def _load(session: AsyncSession, code: str, lock: bool = False) -> GroupOrder:
    q = select(GroupOrder).where(GroupOrder.code == code)
    if lock:
        q = q.with_for_update()
    g = await session.scalar(q.execution_options(populate_existing=True))
    if g is None:
        raise AppError(
            "GROUP_NOT_FOUND",
            "This group order does not exist.",
            status=404,
            hint="Ask your friend to send the link again.",
        )
    return g


async def _membership(
    session: AsyncSession, g: GroupOrder, user_id: uuid.UUID
) -> GroupMember | None:
    return await session.scalar(
        select(GroupMember).where(GroupMember.group_id == g.id, GroupMember.user_id == user_id)
    )


async def _require_member(session: AsyncSession, g: GroupOrder, ctx: UserContext) -> GroupMember:
    m = await _membership(session, g, ctx.user_id)
    if m is None or m.removed_at is not None:
        raise AppError(
            "GROUP_NOT_JOINED",
            "You are not part of this group order.",
            status=403,
            hint="Join it first.",
        )
    return m


def _require_host(g: GroupOrder, ctx: UserContext) -> None:
    if g.host_id != ctx.user_id:
        raise AppError(
            "GROUP_HOST_ONLY",
            "Only the person who started this group order can do that.",
            status=403,
            hint="Ask the host.",
        )


def _require_status(g: GroupOrder, *allowed: str) -> None:
    status = status_of(g)
    if status in allowed:
        return
    message, hint = {
        "OPEN": ("The group order is still open.", "Review the order first."),
        "LOCKED": (
            "The host is reviewing the order, so it cannot be changed.",
            "Ask the host to reopen it.",
        ),
        "ORDERED": ("This group order was already placed.", "Start a new one for more dishes."),
        "CANCELLED": ("This group order was cancelled.", "Start a new one."),
        "EXPIRED": ("This group order has expired.", "Start a new one."),
    }[status]
    raise AppError(
        "GROUP_LOCKED" if status == "LOCKED" else "GROUP_CLOSED",
        message,
        status=409,
        hint=hint,
        details={"status": status},
    )


async def _set_item(
    session: AsyncSession, ctx: UserContext, g: GroupOrder, m: GroupMember, body: GroupItemIn
) -> None:
    dish_id = body.dish_id.upper()
    existing = await session.get(GroupItem, (m.id, dish_id))
    if body.quantity == 0:  # removal is always allowed
        if existing is not None:
            await session.delete(existing)
        return
    dish = await session.get(Dish, dish_id)
    if dish is None or dish.restaurant_id != g.restaurant_id:
        raise AppError(
            "DISH_NOT_FOUND",
            "That dish is not on this restaurant's menu.",
            status=404,
            hint="A group order has one restaurant. Pick a dish from its menu.",
        )
    if not dish.is_available:
        raise AppError(
            "DISH_UNAVAILABLE",
            f"{dish.name} is not available right now.",
            status=409,
            hint="Pick another dish.",
            details={"dish_id": dish.id},
        )
    violations = violations_for(dish, ctx.restrictions)
    if violations:
        allergen = [v for v in violations if v.code == "ALLERGEN_CONFLICT"]
        raise AppError(
            (allergen or violations)[0].code,
            " ".join(v.message for v in violations) + " It was not added.",
            status=409,
            hint="Pick another dish; the menu shows only what suits your profile.",
            details={"dish_id": dish.id},
        )
    if existing is None:
        session.add(GroupItem(member_id=m.id, dish_id=dish.id, quantity=body.quantity))
    else:
        existing.quantity = body.quantity


# --- Reading --------------------------------------------------------------------------------


async def _out(session: AsyncSession, ctx: UserContext, g: GroupOrder) -> GroupOut:
    await session.flush()
    r = await get_restaurant(session, g.restaurant_id)
    me = await _membership(session, g, ctx.user_id)
    joined = me is not None and me.removed_at is None
    host = await session.get(Profile, g.host_id)
    assert host is not None
    out = GroupOut(
        code=g.code,
        status=status_of(g),
        joined=joined,
        is_host=g.host_id == ctx.user_id,
        host_name=host.name or group_basket.NO_NAME,
        restaurant_id=r.id,
        restaurant_name=r.name,
        expires_at=g.expires_at,
    )
    if not joined:  # with the link alone: enough to decide whether to join
        return out

    items = await group_basket.parts(session, g)
    rows = await session.execute(
        select(GroupMember, Profile.name)
        .join(Profile, Profile.user_id == GroupMember.user_id)
        .where(GroupMember.group_id == g.id, GroupMember.removed_at.is_(None))
        .order_by(GroupMember.joined_at, GroupMember.id)
    )
    for m, name in rows.all():
        lines = group_basket.merged([p for p in items if p.member.id == m.id])
        subtotal = sum(i.unit_price_paise * i.quantity for i, _ in lines)
        out.members.append(
            GroupMemberOut(
                member_id=m.id,
                name=name or group_basket.NO_NAME,
                is_you=m.user_id == ctx.user_id,
                is_host=m.user_id == g.host_id,
                items=[carts.line_out(i, d) for i, d in lines],
                subtotal_display=format_rupees(subtotal),
            )
        )
    lines = group_basket.merged(items)
    _, _, total, eta = carts.totals(lines, r, await load_context(session, g.host_id))
    out.item_count = sum(i.quantity for i, _ in lines)
    out.total, out.total_display, out.eta_min = total // 100, format_rupees(total), eta

    order = await session.scalar(select(Order).where(Order.group_id == g.id))
    if order is not None:
        # Prices as ordered: the menu may have changed since.
        out.total, out.total_display = order.total_paise // 100, format_rupees(order.total_paise)
        o = await orders.order_out(session, order, r)
        out.order = GroupOrderStatus(status=o.status, minutes_remaining=o.minutes_remaining)
    return out


async def view(session: AsyncSession, ctx: UserContext, code: str) -> GroupOut:
    return await _out(session, ctx, await _load(session, code))


# --- Changes --------------------------------------------------------------------------------


async def create(session: AsyncSession, ctx: UserContext, body: GroupCreateIn) -> GroupOut:
    r = await get_restaurant(session, body.restaurant_id)
    if not restaurant_is_open(r):
        raise AppError(
            "RESTAURANT_CLOSED",
            f"{r.name} is closed and cannot take orders.",
            status=409,
            hint="Choose an open restaurant.",
        )
    now = clock.now()
    g = GroupOrder(
        code=secrets.token_urlsafe(16),
        host_id=ctx.user_id,
        restaurant_id=r.id,
        status="OPEN",
        version=0,
        created_at=now,
        expires_at=now + timedelta(minutes=get_settings().group_ttl_minutes),
    )
    session.add(g)
    await session.flush()
    m = GroupMember(group_id=g.id, user_id=ctx.user_id, joined_at=now)
    session.add(m)
    await session.flush()
    for item in body.items:
        await _set_item(session, ctx, g, m, item)
        await session.flush()
    return await _out(session, ctx, g)


async def join(session: AsyncSession, ctx: UserContext, code: str) -> GroupOut:
    g = await _load(session, code, lock=True)
    m = await _membership(session, g, ctx.user_id)
    if m is not None and m.removed_at is None:
        return await _out(session, ctx, g)
    if m is not None:
        raise AppError(
            "GROUP_REMOVED",
            "The host removed you from this group order.",
            status=403,
            hint="Ask the host, or start your own order.",
        )
    _require_status(g, "OPEN")
    limit = get_settings().group_max_members
    count = await session.scalar(
        select(func.count())
        .select_from(GroupMember)
        .where(GroupMember.group_id == g.id, GroupMember.removed_at.is_(None))
    )
    if (count or 0) >= limit:
        raise AppError(
            "GROUP_FULL",
            f"This group order already has {limit} people.",
            status=409,
            hint="Start another group order.",
        )
    session.add(GroupMember(group_id=g.id, user_id=ctx.user_id, joined_at=clock.now()))
    g.version += 1
    return await _out(session, ctx, g)


async def set_item(
    session: AsyncSession, ctx: UserContext, code: str, body: GroupItemIn
) -> GroupOut:
    g = await _load(session, code, lock=True)
    m = await _require_member(session, g, ctx)
    _require_status(g, "OPEN")
    await _set_item(session, ctx, g, m, body)
    g.version += 1
    return await _out(session, ctx, g)


async def remove_member(
    session: AsyncSession, ctx: UserContext, code: str, member_id: uuid.UUID
) -> GroupOut:
    """The host removes someone (who cannot rejoin), or a member leaves (and can)."""
    g = await _load(session, code, lock=True)
    me = await _require_member(session, g, ctx)
    if member_id != me.id:
        _require_host(g, ctx)
    elif g.host_id == ctx.user_id:
        raise AppError(
            "GROUP_HOST_CANNOT_LEAVE",
            "The host cannot leave the group order.",
            status=409,
            hint="Cancel the group order instead.",
        )
    _require_status(g, "OPEN")
    m = await session.get(GroupMember, member_id)
    if m is None or m.group_id != g.id or m.removed_at is not None:
        raise AppError(
            "GROUP_MEMBER_NOT_FOUND",
            "That person is not in this group order.",
            status=404,
            hint="Reload the group order.",
        )
    await session.execute(delete(GroupItem).where(GroupItem.member_id == m.id))
    if m.id == me.id:
        await session.delete(m)
    else:
        m.removed_at = clock.now()
    g.version += 1
    return await _out(session, ctx, g)


async def reopen(session: AsyncSession, ctx: UserContext, code: str) -> GroupOut:
    g = await _load(session, code, lock=True)
    _require_host(g, ctx)
    _require_status(g, "OPEN", "LOCKED")
    g.status = "OPEN"
    g.version += 1  # the confirmation id for the locked order stops working
    return await _out(session, ctx, g)


async def cancel(session: AsyncSession, ctx: UserContext, code: str) -> GroupOut:
    g = await _load(session, code, lock=True)
    _require_host(g, ctx)
    _require_status(g, "OPEN", "LOCKED")
    g.status = "CANCELLED"
    g.version += 1
    return await _out(session, ctx, g)


async def preview(session: AsyncSession, ctx: UserContext, code: str) -> PreviewOut:
    """Lock the group and issue a confirmation id for exactly what it holds. The host then
    places it with POST /api/orders, like any order."""
    g = await _load(session, code, lock=True)
    _require_host(g, ctx)
    _require_status(g, "OPEN", "LOCKED")
    items = await group_basket.parts(session, g)
    if not items:
        raise AppError(
            "CART_EMPTY",
            "Nobody has added a dish yet.",
            status=409,
            hint="Add at least one dish first.",
        )
    r = await get_restaurant(session, g.restaurant_id)
    if not restaurant_is_open(r):
        raise AppError(
            "RESTAURANT_CLOSED",
            f"{r.name} is closed and cannot take orders.",
            status=409,
            hint="Cancel this group order and start one at an open restaurant.",
        )
    gone = [p for p in items if not p.dish.is_available]
    if gone:
        raise AppError(
            "DISH_UNAVAILABLE",
            " ".join(f"{p.name}'s {p.dish.name} is no longer available." for p in gone),
            status=409,
            hint="Ask them to choose another dish.",
        )
    if conflict := await group_basket.conflict(session, items):
        raise conflict
    g.status = "LOCKED"
    g.version += 1
    await session.flush()
    lines = group_basket.merged(items)
    return await orders.issue_preview(session, ctx, r, lines, g.version, group_id=g.id)

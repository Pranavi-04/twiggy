"""Preview -> place handshake, tracking and cancellation.

A confirmation id (cnf_...) is created by preview and is the only way to place an order. It
belongs to one user, lives PREVIEW_TTL, is single use and is tied to one cart version.
"""

import json
import math
import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import clock
from app.config import get_settings
from app.domain.safety import HIGH_VALUE_PAISE, Restrictions
from app.errors import AppError
from app.models import CartItem, Dish, Order, OrderEvent, OrderPreview, Restaurant
from app.schemas import format_rupees
from app.schemas_commerce import CartLine, OrderEventOut, OrderOut, PlaceIn, PreviewOut
from app.services import cart as carts
from app.services import group_basket
from app.services.catalog import restaurant_is_open, restrictions_for, violations_for
from app.services.context import UserContext

ACTIVE = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY")
CANCELLABLE = ("PLACED", "ACCEPTED")
# Seconds each status lasts at SIM_SPEED=1 (prep and travel come from the order).
ACCEPT_SECONDS = 20
START_PREP_SECONDS = 20


def _sim(seconds: float) -> timedelta:
    return timedelta(seconds=seconds / get_settings().sim_speed)


def status_duration(order: Order, status: str) -> timedelta | None:
    """How long an order stays in a status before the simulator moves it on."""
    seconds = {
        "PLACED": ACCEPT_SECONDS,
        "ACCEPTED": START_PREP_SECONDS,
        "PREPARING": order.prep_minutes * 60,
        "OUT_FOR_DELIVERY": order.travel_minutes * 60,
    }.get(status)
    return None if seconds is None else _sim(seconds)


async def notify(session: AsyncSession, order: Order) -> None:
    payload = json.dumps(
        {"order_id": order.id, "user_id": str(order.user_id), "status": order.status}
    )
    await session.execute(text("SELECT pg_notify('order_events', :p)"), {"p": payload})


# --- Preview --------------------------------------------------------------------------------


def _conflicts(lines: list[tuple[CartItem, Dish]], restr: Restrictions) -> AppError | None:
    """One refusal naming every cart line that breaks the restrictions, or None."""
    bad = [(d, v) for _, d in lines if (v := violations_for(d, restr))]
    if not bad:
        return None
    every = [x for _, v in bad for x in v]
    # Allergens first, as add_to_cart does: they are the dangerous kind.
    code = (
        "ALLERGEN_CONFLICT"
        if any(x.code == "ALLERGEN_CONFLICT" for x in every)
        else ("DIET_CONFLICT")
    )
    return AppError(
        code,
        " ".join(x.message for x in every) + " Nothing was previewed.",
        status=409,
        hint="Remove these dishes (add_to_cart mode=set quantity=0) or ask the user.",
        details={
            "dish_id": bad[0][0].id,
            "lines": [
                {
                    "dish_id": d.id,
                    "name": d.name,
                    "reasons": [x.message for x in v],
                    "conflicts": [x.allergen or x.code for x in v],
                }
                for d, v in bad
            ],
        },
    )


async def preview(
    session: AsyncSession,
    ctx: UserContext,
    max_total_rupees: float | None = None,
    diet: str | None = None,
    exclude_allergens: list[str] | None = None,
) -> PreviewOut:
    """diet and exclude_allergens are restrictions the user stated in chat: every cart line,
    including ones added earlier, is checked against them and the profile."""
    restr = restrictions_for(ctx, diet, exclude_allergens or [])
    cart = await carts.lock_cart(session, ctx)
    lines = await carts.cart_lines(session, cart)
    if not lines or cart.restaurant_id is None:
        raise AppError(
            "CART_EMPTY",
            "The cart is empty.",
            status=409,
            hint="Add dishes with add_to_cart first.",
        )
    r = await session.get(Restaurant, cart.restaurant_id)
    assert r is not None
    if not restaurant_is_open(r):
        raise AppError(
            "RESTAURANT_CLOSED",
            f"{r.name} is closed and cannot take orders.",
            status=409,
            hint="Empty the cart and choose an open restaurant.",
        )

    for _, dish in lines:
        if not dish.is_available:
            raise AppError(
                "DISH_UNAVAILABLE",
                f"{dish.name} is no longer available.",
                status=409,
                hint="Remove it with add_to_cart mode=set quantity=0.",
                details={"dish_id": dish.id},
            )
    # The profile may have changed since a line was added, and the chat may state more.
    if conflict := _conflicts(lines, restr):
        raise conflict
    repriced = False
    for item, dish in lines:
        if item.unit_price_paise != dish.price_paise:
            item.unit_price_paise = dish.price_paise
            repriced = True
    if repriced:
        carts.bump(cart)
        await session.flush()
        raise AppError(
            "PRICE_CHANGED",
            "Some prices changed. The cart now shows current prices.",
            status=409,
            hint="Show the updated cart to the user, then preview again.",
        )

    return await issue_preview(session, ctx, r, lines, cart.version, max_total_rupees)


async def issue_preview(
    session: AsyncSession,
    ctx: UserContext,
    r: Restaurant,
    lines: list[tuple[CartItem, Dish]],
    version: int,
    max_total_rupees: float | None = None,
    group_id: uuid.UUID | None = None,
) -> PreviewOut:
    """A confirmation id for lines the caller has already checked."""
    subtotal, fee, total, eta = carts.totals(lines, r, ctx)
    assert eta is not None
    if max_total_rupees is not None and total > round(max_total_rupees * 100):
        raise AppError(
            "OVER_MAX_TOTAL",
            f"The total {format_rupees(total)} is above the limit of "
            f"{format_rupees(round(max_total_rupees * 100))}.",
            status=409,
            hint="Reduce quantities or pick cheaper dishes, then preview again.",
            details={"total": total // 100, "max_total": max_total_rupees},
        )
    high_value = total > HIGH_VALUE_PAISE
    over_budget = ctx.budget_paise is not None and total > ctx.budget_paise
    now = clock.now()
    row = OrderPreview(
        id="cnf_" + secrets.token_hex(16),
        user_id=ctx.user_id,
        restaurant_id=r.id,
        cart_version=version,
        group_id=group_id,
        items=[
            {
                "dish_id": d.id,
                "name": d.name,
                "quantity": i.quantity,
                "unit_price_paise": i.unit_price_paise,
            }
            for i, d in lines
        ],
        subtotal_paise=subtotal,
        delivery_fee_paise=fee,
        total_paise=total,
        eta_min=eta,
        high_value=high_value,
        over_budget=over_budget,
        created_at=now,
        expires_at=now + timedelta(seconds=get_settings().preview_ttl_seconds),
    )
    session.add(row)
    await session.flush()

    steps = ["Show the items and total to the user and ask them to confirm."]
    if high_value:
        steps.append(
            f"The total is above {format_rupees(HIGH_VALUE_PAISE)}, so it needs a second, "
            "explicit confirmation of the amount. After the user's first yes, call place_order; "
            "it answers HIGH_VALUE_ACK_REQUIRED. Then ask the user again, naming the total, and "
            "only after a second yes call place_order with high_value_ack=true. An ack sent "
            "before that refusal is not accepted."
        )
    if over_budget:
        assert ctx.budget_paise is not None
        steps.append(
            f"The total is above the user's budget of "
            f"{format_rupees(ctx.budget_paise)}: place_order answers OVER_BUDGET_ACK_REQUIRED "
            "first; tell the user and only if they agree call it again with "
            "over_budget_ack=true."
        )
    steps.append(
        "Call place_order with this confirmation_id only after the user says yes. "
        "If the cart changes, preview again."
    )
    return PreviewOut(
        confirmation_id=row.id,
        expires_at=row.expires_at,
        restaurant_id=r.id,
        restaurant_name=r.name,
        items=[carts.line_out(i, d) for i, d in lines],
        subtotal=subtotal // 100,
        delivery_fee=fee // 100,
        total=total // 100,
        total_display=format_rupees(total),
        eta_min=eta,
        requires_high_value_ack=high_value,
        over_budget=over_budget,
        budget=None if ctx.budget_paise is None else ctx.budget_paise // 100,
        next_step=" ".join(steps),
    )


# --- Place ----------------------------------------------------------------------------------


def _invalid() -> AppError:
    return AppError(
        "CONFIRMATION_INVALID",
        "This confirmation id is not valid.",
        status=404,
        hint="Call preview_order to get a confirmation id; never make one up.",
    )


# Refusals that record a challenge on the preview: callers commit the session on these codes.
CHALLENGE_CODES = frozenset({"HIGH_VALUE_ACK_REQUIRED", "OVER_BUDGET_ACK_REQUIRED"})


def _challenge_high_value(pv: OrderPreview, cnf: str, *, early: bool, now: datetime) -> AppError:
    total = format_rupees(pv.total_paise)
    limit = format_rupees(HIGH_VALUE_PAISE)
    if pv.high_value_challenged_at is None:
        pv.high_value_challenged_at = now
    if early:
        hint = (
            f"high_value_ack was sent before the user was asked. Ask the user, naming the "
            f"total {total} (above {limit}), whether to place it; only if they say yes again, "
            f"call place_order with the same confirmation_id and high_value_ack=true."
        )
    else:
        hint = (
            f"Ask the user to confirm the amount {total} a second time; only if they say yes "
            f"again, call place_order with the same confirmation_id and high_value_ack=true."
        )
    return AppError(
        "HIGH_VALUE_ACK_REQUIRED",
        f"The total {total} is above {limit} and needs a second confirmation from the user.",
        status=409,
        hint=hint,
        details={
            "confirmation_id": cnf,
            "total": pv.total_paise // 100,
            "total_display": total,
            "threshold": HIGH_VALUE_PAISE // 100,
            "ack_sent_too_early": early,
        },
    )


def _challenge_over_budget(
    pv: OrderPreview, cnf: str, ctx: UserContext, *, early: bool, now: datetime
) -> AppError:
    total = format_rupees(pv.total_paise)
    budget = None if ctx.budget_paise is None else format_rupees(ctx.budget_paise)
    over = f"above the user's budget of {budget}" if budget else "above the user's budget"
    if pv.over_budget_challenged_at is None:
        pv.over_budget_challenged_at = now
    if early:
        hint = (
            f"over_budget_ack was sent before the user agreed. Tell the user the total {total} "
            f"is {over} and ask whether to go ahead; only if they agree, call place_order with "
            f"the same confirmation_id and over_budget_ack=true. Or reduce the cart."
        )
    else:
        hint = (
            f"Tell the user the total {total} is {over}; only if they agree, call place_order "
            f"with the same confirmation_id and over_budget_ack=true. Or reduce the cart."
        )
    return AppError(
        "OVER_BUDGET_ACK_REQUIRED",
        f"The total {total} is {over}.",
        status=409,
        hint=hint,
        details={
            "confirmation_id": cnf,
            "total": pv.total_paise // 100,
            "total_display": total,
            "budget": None if ctx.budget_paise is None else ctx.budget_paise // 100,
            "ack_sent_too_early": early,
        },
    )


async def place(session: AsyncSession, ctx: UserContext, body: PlaceIn) -> OrderOut:
    now = clock.now()
    cnf = body.confirmation_id.strip()
    if not cnf.startswith("cnf_"):
        raise _invalid()
    # Lock the cart (or the group) first, then the preview: the same order every writer uses.
    group_id = await session.scalar(
        select(OrderPreview.group_id).where(
            OrderPreview.id == cnf, OrderPreview.user_id == ctx.user_id
        )
    )
    group = await group_basket.lock(session, group_id) if group_id else None
    cart = None if group else await carts.lock_cart(session, ctx)
    pv = await session.scalar(
        select(OrderPreview)
        .where(OrderPreview.id == cnf, OrderPreview.user_id == ctx.user_id)
        .with_for_update()
    )
    if pv is None:  # unknown, or another user's: same answer, so ids cannot be probed
        raise _invalid()
    if pv.consumed_at is not None:
        existing = await session.scalar(select(Order.id).where(Order.preview_id == pv.id))
        raise AppError(
            "CONFIRMATION_USED",
            "This confirmation id was already used.",
            status=409,
            details={"order_id": existing},
            hint="Each confirmation places one order. Use track_order to follow it.",
        )
    if pv.expires_at <= now:
        raise AppError(
            "CONFIRMATION_EXPIRED",
            "This confirmation id has expired.",
            status=409,
            hint="Call preview_order again and confirm the new total with the user.",
        )
    if cart is not None:
        unchanged = cart.version == pv.cart_version
    else:
        assert group is not None
        unchanged = group.version == pv.cart_version and group.status == "LOCKED"
    if not unchanged:
        raise AppError(
            "CART_CHANGED",
            "The cart changed after this preview.",
            status=409,
            hint="Call preview_order again and confirm the new cart with the user.",
        )
    # The second-confirmation handshake. An ack counts only after this preview was refused
    # once for lacking it: that refusal is what makes the client's model ask the user again.
    # The caller commits the challenge timestamp even though the call fails (commit_on).
    if pv.high_value and (not body.high_value_ack or pv.high_value_challenged_at is None):
        raise _challenge_high_value(pv, cnf, early=body.high_value_ack, now=now)
    if pv.over_budget and (not body.over_budget_ack or pv.over_budget_challenged_at is None):
        raise _challenge_over_budget(pv, cnf, ctx, early=body.over_budget_ack, now=now)
    r = await session.get(Restaurant, pv.restaurant_id)
    assert r is not None
    if not restaurant_is_open(r):
        raise AppError(
            "RESTAURANT_CLOSED",
            f"{r.name} has closed since the preview.",
            status=409,
            hint="Tell the user; empty the cart and choose an open restaurant.",
        )
    parts: list[group_basket.Part] = []
    if cart is not None:
        lines = await carts.cart_lines(session, cart)
    else:
        assert group is not None
        parts = await group_basket.parts(session, group)
        lines = group_basket.merged(parts)
    previewed = {it["dish_id"]: it for it in pv.items}
    if {d.id for _, d in lines} != set(previewed):
        raise AppError(
            "CART_CHANGED",
            "The cart changed after this preview.",
            status=409,
            hint="Call preview_order again and confirm the new cart with the user.",
        )
    for _, dish in lines:
        if not dish.is_available:
            raise AppError(
                "DISH_UNAVAILABLE",
                f"{dish.name} is no longer available.",
                status=409,
                hint="Remove it with add_to_cart mode=set quantity=0, then preview again.",
                details={"dish_id": dish.id},
            )
        if dish.price_paise != previewed[dish.id]["unit_price_paise"]:
            raise AppError(
                "PRICE_CHANGED",
                f"The price of {dish.name} changed.",
                status=409,
                hint="Call preview_order again.",
            )
        if cart is None:
            continue  # friends' dishes are checked against their own profiles, below
        if v := violations_for(dish, ctx.restrictions):  # the profile may have changed
            raise AppError(
                v[0].code,
                " ".join(x.message for x in v) + " The order was not placed.",
                status=409,
                hint="Remove it with add_to_cart mode=set quantity=0, then preview again.",
                details={"dish_id": dish.id},
            )

    if group is not None and (conflict := await group_basket.conflict(session, parts)):
        raise conflict

    pv.consumed_at = now
    prep = max(d.prep_minutes for _, d in lines)
    travel = pv.eta_min - prep
    order = Order(
        id="ord_" + secrets.token_hex(8),
        user_id=ctx.user_id,
        restaurant_id=r.id,
        preview_id=pv.id,
        group_id=pv.group_id,
        items=pv.items,
        subtotal_paise=pv.subtotal_paise,
        delivery_fee_paise=pv.delivery_fee_paise,
        total_paise=pv.total_paise,
        status="PLACED",
        prep_minutes=prep,
        travel_minutes=travel,
        placed_at=now,
        eta_at=now + _sim(ACCEPT_SECONDS + START_PREP_SECONDS + (prep + travel) * 60),
    )
    order.next_step_at = now + (status_duration(order, "PLACED") or timedelta())
    session.add(order)
    await session.flush()
    session.add(OrderEvent(order_id=order.id, status="PLACED", at=now))
    if cart is not None:
        await session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        cart.restaurant_id = None
        carts.bump(cart)
    else:
        assert group is not None
        group.status = "ORDERED"
        group.version += 1
        own = {p.dish.id: p.item.quantity for p in parts if p.member.user_id == ctx.user_id}
        await carts.take_out(session, ctx, own)
    await notify(session, order)
    await session.flush()
    return await order_out(session, order, r)


# --- Read, track, cancel --------------------------------------------------------------------


async def order_out(session: AsyncSession, o: Order, r: Restaurant | None = None) -> OrderOut:
    r = r or await session.get(Restaurant, o.restaurant_id)
    assert r is not None
    events = (
        await session.scalars(
            select(OrderEvent).where(OrderEvent.order_id == o.id).order_by(OrderEvent.id)
        )
    ).all()
    remaining: int | None = None
    if o.status in ACTIVE:
        real_seconds = max(0.0, (o.eta_at - clock.now()).total_seconds())
        remaining = math.ceil(real_seconds * get_settings().sim_speed / 60)
    return OrderOut(
        order_id=o.id,
        status=o.status,
        restaurant_id=r.id,
        restaurant_name=r.name,
        items=[
            CartLine(
                dish_id=it["dish_id"],
                name=it["name"],
                quantity=it["quantity"],
                unit_price=it["unit_price_paise"] // 100,
                line_total=it["unit_price_paise"] * it["quantity"] // 100,
                line_total_display=format_rupees(it["unit_price_paise"] * it["quantity"]),
            )
            for it in o.items
        ],
        total=o.total_paise // 100,
        total_display=format_rupees(o.total_paise),
        placed_at=o.placed_at,
        eta_at=o.eta_at,
        eta_min=o.prep_minutes + o.travel_minutes,
        minutes_remaining=remaining,
        cancellable=o.status in CANCELLABLE,
        cancelled_reason=o.cancelled_reason,
        events=[OrderEventOut(status=e.status, at=e.at) for e in events],
    )


def _not_found(order_id: str | None) -> AppError:
    what = f"No order {order_id}." if order_id else "You have no orders yet."
    return AppError(
        "ORDER_NOT_FOUND",
        what,
        status=404,
        hint="Use an order id returned by place_order, or omit it to track the latest order.",
    )


async def _own_order(
    session: AsyncSession, ctx: UserContext, order_id: str | None, lock: bool = False
) -> Order:
    q = select(Order).where(Order.user_id == ctx.user_id)
    q = (
        q.where(Order.id == order_id.strip())
        if order_id
        else q.order_by(Order.placed_at.desc()).limit(1)
    )
    if lock:
        q = q.with_for_update()
    o = await session.scalar(q.execution_options(populate_existing=True))
    if o is None:
        raise _not_found(order_id)
    return o


async def track(session: AsyncSession, ctx: UserContext, order_id: str | None) -> OrderOut:
    return await order_out(session, await _own_order(session, ctx, order_id))


async def list_orders(
    session: AsyncSession, ctx: UserContext, limit: int = 20, offset: int = 0
) -> list[OrderOut]:
    rows = await session.scalars(
        select(Order)
        .where(Order.user_id == ctx.user_id)
        .order_by(Order.placed_at.desc(), Order.id)
        .limit(limit)
        .offset(offset)
    )
    return [await order_out(session, o) for o in rows.all()]


async def cancel(
    session: AsyncSession, ctx: UserContext, order_id: str, reason: str = ""
) -> OrderOut:
    o = await _own_order(session, ctx, order_id, lock=True)
    if o.status not in CANCELLABLE:
        raise AppError(
            "ORDER_NOT_CANCELLABLE",
            f"Order {o.id} is {o.status} and can no longer be cancelled.",
            status=409,
            hint="Orders can be cancelled only before the restaurant starts preparing.",
            details={"status": o.status},
        )
    now = clock.now()
    o.status, o.next_step_at, o.cancelled_reason = "CANCELLED", None, reason or "user request"
    session.add(OrderEvent(order_id=o.id, status="CANCELLED", at=now))
    await notify(session, o)
    await session.flush()
    return await order_out(session, o)


def is_due(o: Order, now: datetime) -> bool:
    return o.status in ACTIVE and o.next_step_at is not None and o.next_step_at <= now

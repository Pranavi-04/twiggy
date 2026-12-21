"""Preview -> place handshake, tracking and cancellation.

A confirmation id (cnf_...) is created by preview and is the only way to place an order. It
belongs to one user, lives PREVIEW_TTL, is single use and is tied to one cart version.
"""

import json
import math
import secrets
from datetime import datetime, timedelta

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import clock
from app.config import get_settings
from app.domain.safety import HIGH_VALUE_PAISE
from app.errors import AppError
from app.models import CartItem, Order, OrderEvent, OrderPreview, Restaurant
from app.schemas import format_rupees
from app.schemas_commerce import CartLine, OrderEventOut, OrderOut, PlaceIn, PreviewOut
from app.services import cart as carts
from app.services.catalog import restaurant_is_open, violations_for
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


async def preview(
    session: AsyncSession, ctx: UserContext, max_total_rupees: float | None = None
) -> PreviewOut:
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

    repriced = False
    for item, dish in lines:
        if not dish.is_available:
            raise AppError(
                "DISH_UNAVAILABLE",
                f"{dish.name} is no longer available.",
                status=409,
                hint="Remove it with add_to_cart mode=set quantity=0.",
                details={"dish_id": dish.id},
            )
        if v := violations_for(dish, ctx.restrictions):  # the profile may have changed
            raise AppError(
                v[0].code,
                " ".join(x.message for x in v),
                status=409,
                hint="Remove it with add_to_cart mode=set quantity=0.",
                details={"dish_id": dish.id},
            )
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
        cart_version=cart.version,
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
            f"The total is above {format_rupees(HIGH_VALUE_PAISE)}: ask a second, "
            "explicit confirmation of the amount and pass high_value_ack=true."
        )
    if over_budget:
        assert ctx.budget_paise is not None
        steps.append(
            f"The total is above the user's budget of "
            f"{format_rupees(ctx.budget_paise)}: get their agreement and pass "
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


async def place(session: AsyncSession, ctx: UserContext, body: PlaceIn) -> OrderOut:
    now = clock.now()
    cnf = body.confirmation_id.strip()
    if not cnf.startswith("cnf_"):
        raise _invalid()
    # Lock the cart first, then the preview: the same order every writer uses.
    cart = await carts.lock_cart(session, ctx)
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
    if cart.version != pv.cart_version:
        raise AppError(
            "CART_CHANGED",
            "The cart changed after this preview.",
            status=409,
            hint="Call preview_order again and confirm the new cart with the user.",
        )
    if pv.high_value and not body.high_value_ack:
        raise AppError(
            "HIGH_VALUE_ACK_REQUIRED",
            f"The total {format_rupees(pv.total_paise)} is above "
            f"{format_rupees(HIGH_VALUE_PAISE)} and needs a second confirmation.",
            status=409,
            hint="Ask the user to confirm the amount again; if they agree, retry with "
            "high_value_ack=true.",
        )
    if pv.over_budget and not body.over_budget_ack:
        raise AppError(
            "OVER_BUDGET_ACK_REQUIRED",
            f"The total {format_rupees(pv.total_paise)} is above the user's budget.",
            status=409,
            hint="Tell the user it is over budget; if they agree, retry with "
            "over_budget_ack=true, or reduce the cart.",
        )
    r = await session.get(Restaurant, pv.restaurant_id)
    assert r is not None
    if not restaurant_is_open(r):
        raise AppError(
            "RESTAURANT_CLOSED",
            f"{r.name} has closed since the preview.",
            status=409,
            hint="Tell the user; empty the cart and choose an open restaurant.",
        )
    lines = await carts.cart_lines(session, cart)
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
        if v := violations_for(dish, ctx.restrictions):  # the profile may have changed
            raise AppError(
                v[0].code,
                " ".join(x.message for x in v) + " The order was not placed.",
                status=409,
                hint="Remove it with add_to_cart mode=set quantity=0, then preview again.",
                details={"dish_id": dish.id},
            )

    pv.consumed_at = now
    prep = max(d.prep_minutes for _, d in lines)
    travel = pv.eta_min - prep
    order = Order(
        id="ord_" + secrets.token_hex(8),
        user_id=ctx.user_id,
        restaurant_id=r.id,
        preview_id=pv.id,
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
    await session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    carts.bump(cart)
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


async def list_orders(session: AsyncSession, ctx: UserContext, limit: int = 20) -> list[OrderOut]:
    rows = await session.scalars(
        select(Order)
        .where(Order.user_id == ctx.user_id)
        .order_by(Order.placed_at.desc())
        .limit(limit)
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

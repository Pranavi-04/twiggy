"""One cart per user, one restaurant per cart. Every change bumps cart.version, which ties a
confirmation id to the exact cart the user saw."""

from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import clock
from app.config import get_settings
from app.domain.allergens import parse_allergens
from app.domain.eta import delivery_fee_paise, distance_km, eta_minutes
from app.domain.safety import Restrictions
from app.errors import AppError
from app.models import Cart, CartItem, Dish, Order, Restaurant, SavedCart
from app.schemas import format_rupees
from app.schemas_commerce import (
    CartAddIn,
    CartLine,
    CartOut,
    RecentCart,
    RecentLine,
    RecentOut,
    RestoreOut,
    SkippedLine,
)
from app.services.catalog import restaurant_is_open, safe_alternatives, violations_for
from app.services.context import UserContext

MAX_QTY = 10


async def lock_cart(session: AsyncSession, ctx: UserContext) -> Cart:
    """The caller's cart, row-locked for this transaction (created on first use)."""
    await session.execute(
        insert(Cart)
        .values(user_id=ctx.user_id, version=0)
        .on_conflict_do_nothing(index_elements=["user_id"])
    )
    cart = await session.scalar(
        select(Cart)
        .where(Cart.user_id == ctx.user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert cart is not None
    return cart


async def cart_lines(session: AsyncSession, cart: Cart) -> list[tuple[CartItem, Dish]]:
    rows = await session.execute(
        select(CartItem, Dish)
        .join(Dish, Dish.id == CartItem.dish_id)
        .where(CartItem.cart_id == cart.id)
        .order_by(Dish.id)
    )
    return [(i, d) for i, d in rows.all()]


def line_out(item: CartItem, dish: Dish) -> CartLine:
    total = item.unit_price_paise * item.quantity
    return CartLine(
        dish_id=dish.id,
        name=dish.name,
        quantity=item.quantity,
        unit_price=item.unit_price_paise // 100,
        line_total=total // 100,
        line_total_display=format_rupees(total),
    )


def totals(
    lines: list[tuple[CartItem, Dish]], r: Restaurant | None, ctx: UserContext
) -> tuple[int, int, int, int | None]:
    """(subtotal, fee, total) in paise and ETA minutes (None for an empty cart)."""
    if not lines or r is None:
        return 0, 0, 0, None
    subtotal = sum(i.unit_price_paise * i.quantity for i, _ in lines)
    dist = distance_km(ctx.lat, ctx.lng, r.lat, r.lng)
    fee = delivery_fee_paise(dist)
    eta = eta_minutes(max(d.prep_minutes for _, d in lines), dist)
    return subtotal, fee, subtotal + fee, eta


async def cart_out(session: AsyncSession, ctx: UserContext, cart: Cart) -> CartOut:
    lines = await cart_lines(session, cart)
    r = await session.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    subtotal, fee, total, eta = totals(lines, r, ctx)
    return CartOut(
        restaurant_id=r.id if r else None,
        restaurant_name=r.name if r else None,
        items=[line_out(i, d) for i, d in lines],
        item_count=sum(i.quantity for i, _ in lines),
        subtotal=subtotal // 100,
        delivery_fee=fee // 100,
        total=total // 100,
        total_display=format_rupees(total),
        eta_min=eta,
        version=cart.version,
    )


async def view(session: AsyncSession, ctx: UserContext) -> CartOut:
    cart = await lock_cart(session, ctx)
    return await cart_out(session, ctx, cart)


def bump(cart: Cart) -> None:
    cart.version += 1
    cart.updated_at = clock.now()


async def clear(session: AsyncSession, ctx: UserContext) -> CartOut:
    """Empty the cart. It is kept as the recent cart, so "Restore previous cart" undoes this."""
    cart = await lock_cart(session, ctx)
    lines = await cart_lines(session, cart)
    if cart.restaurant_id and lines:
        await _save_replaced(session, ctx, cart.restaurant_id, lines)
    await session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    bump(cart)
    await session.flush()
    return await cart_out(session, ctx, cart)


async def take_out(session: AsyncSession, ctx: UserContext, dishes: dict[str, int]) -> None:
    """Take these quantities out of the cart (dishes just ordered another way, e.g. in a group
    order started from this cart). Anything else in it stays."""
    cart = await lock_cart(session, ctx)
    lines = await cart_lines(session, cart)
    left = len(lines)
    for item, dish in lines:
        if not (ordered := dishes.get(dish.id)):
            continue
        if item.quantity > ordered:
            item.quantity -= ordered
        else:
            await session.delete(item)
            left -= 1
    if left == 0:
        cart.restaurant_id = None
    bump(cart)
    await session.flush()


REPLACE_CHALLENGE_CODE = "CART_RESTAURANT_MISMATCH"


def _replace_challenged(cart: Cart, restaurant_id: str) -> bool:
    """The user was asked about switching to this restaurant, and the cart has not changed."""
    at = cart.replace_challenged_at
    ttl = timedelta(seconds=get_settings().cart_replace_ttl_seconds)
    return (
        cart.replace_challenge_restaurant_id == restaurant_id
        and cart.replace_challenge_version == cart.version
        and at is not None
        and clock.now() - at <= ttl
    )


async def _challenge_replace(
    session: AsyncSession,
    cart: Cart,
    held_lines: list[tuple[CartItem, Dish]],
    dish: Dish,
    r: Restaurant,
    early: bool,
) -> AppError:
    """Record that the user must now be asked, and say what to ask. The caller commits the
    challenge even though the call fails, like the high-value handshake."""
    cart.replace_challenge_restaurant_id = r.id
    cart.replace_challenge_version = cart.version
    cart.replace_challenged_at = clock.now()
    held = await session.get(Restaurant, cart.restaurant_id)
    held_name = held.name if held else cart.restaurant_id
    count = sum(i.quantity for i, _ in held_lines)
    question = (
        f"Your cart has {count} {'dish' if count == 1 else 'dishes'} from {held_name}. "
        f"Replace {'it' if count == 1 else 'them'} with {dish.name} from {r.name}?"
    )
    if early:
        hint = (
            "replace_cart=true was sent before the user was asked. Ask them exactly this: "
            f'"{question}" Only if they say yes, call add_to_cart again with the same dish and '
            "replace_cart=true."
        )
    else:
        hint = (
            f'A cart holds one restaurant. Ask the user: "{question}" Only if they say yes, '
            "call add_to_cart again with the same dish and replace_cart=true."
        )
    return AppError(
        REPLACE_CHALLENGE_CODE,
        f"Your cart has dishes from {held_name}. A cart can hold one restaurant.",
        status=409,
        hint=hint,
        details={
            "dish_id": dish.id,
            "dish_name": dish.name,
            "restaurant_id": r.id,
            "restaurant_name": r.name,
            "cart_restaurant_id": cart.restaurant_id,
            "cart_restaurant_name": held_name,
            "cart_item_count": count,
            "question": question,
            "replace_cart_sent_too_early": early,
        },
    )


async def _save_replaced(
    session: AsyncSession,
    ctx: UserContext,
    restaurant_id: str,
    lines: list[tuple[CartItem, Dish]],
) -> None:
    """Keep the cart being replaced as the user's recent cart (one per user, newest wins)."""
    items = [{"dish_id": d.id, "quantity": i.quantity} for i, d in lines]
    await session.execute(
        insert(SavedCart)
        .values(user_id=ctx.user_id, restaurant_id=restaurant_id, items=items, saved_at=clock.now())
        .on_conflict_do_update(
            index_elements=["user_id"],
            set_={"restaurant_id": restaurant_id, "items": items, "saved_at": clock.now()},
        )
    )


async def add_item(session: AsyncSession, ctx: UserContext, body: CartAddIn) -> CartOut:
    dish_id = body.dish_id.upper()
    cart = await lock_cart(session, ctx)
    dish = await session.get(Dish, dish_id)
    if dish is None:
        raise AppError(
            "DISH_NOT_FOUND",
            f"No dish with id {dish_id}.",
            status=404,
            hint="Use a dish id from get_menu or search_restaurants, like D0001.",
        )
    existing = await session.get(CartItem, (cart.id, dish.id))
    current_qty = existing.quantity if existing else 0

    if body.mode == "add" and body.quantity < 1:
        raise AppError(
            "INVALID_QUANTITY",
            "quantity must be at least 1 when mode is add.",
            hint="Use mode=set with quantity=0 to remove a dish.",
            status=422,
        )
    new_qty = current_qty + body.quantity if body.mode == "add" else body.quantity

    if new_qty == 0:  # removal is always allowed, even for an unavailable dish
        if existing is not None:
            await session.delete(existing)
            await session.flush()
            if not await cart_lines(session, cart):
                cart.restaurant_id = None
            bump(cart)
            await session.flush()
        return await cart_out(session, ctx, cart)

    if new_qty > MAX_QTY:
        raise AppError(
            "QUANTITY_LIMIT",
            f"At most {MAX_QTY} of one dish per order.",
            details={"dish_id": dish.id, "in_cart": current_qty, "max": MAX_QTY},
            status=422,
            hint=f"Use mode=set with a quantity up to {MAX_QTY}.",
        )

    r = await session.get(Restaurant, dish.restaurant_id)
    assert r is not None
    if not restaurant_is_open(r):
        raise AppError(
            "RESTAURANT_CLOSED",
            f"{r.name} is closed and cannot take orders.",
            status=409,
            hint="Search again; closed restaurants are hidden by default.",
        )
    if not dish.is_available:
        raise AppError(
            "DISH_UNAVAILABLE",
            f"{dish.name} is not available right now.",
            status=409,
            hint="Pick another dish from get_menu.",
            details={"dish_id": dish.id},
        )

    known, custom = parse_allergens(body.exclude_allergens)
    restr: Restrictions = ctx.restrictions.tightened(diet=body.diet, allergens=known, custom=custom)
    violations = violations_for(dish, restr)
    if violations and new_qty > current_qty:
        allergen = [v for v in violations if v.code == "ALLERGEN_CONFLICT"]
        first = allergen[0] if allergen else violations[0]
        alts = await safe_alternatives(session, ctx, r.id, restr)
        raise AppError(
            first.code,
            " ".join(v.message for v in violations) + " It was not added.",
            status=409,
            hint=("Safe dishes here: " + "; ".join(alts))
            if alts
            else "Nothing on this menu is safe for you; search other restaurants.",
            details={
                "dish_id": dish.id,
                "conflicts": [v.allergen or v.code for v in violations],
                "safe_alternatives": alts,
            },
        )

    held_lines = await cart_lines(session, cart) if cart.restaurant_id != r.id else []
    if cart.restaurant_id and held_lines:
        # Ask before switching: emptying the cart is the user's call, so the first try is
        # always refused (and recorded), even with replace_cart=true. Only a later
        # replace_cart=true for the same restaurant, on the same unchanged cart, empties it.
        if not (body.replace_cart and _replace_challenged(cart, r.id)):
            raise await _challenge_replace(session, cart, held_lines, dish, r, body.replace_cart)
        await _save_replaced(session, ctx, cart.restaurant_id, held_lines)
        await session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        existing = None

    if existing is None:
        session.add(
            CartItem(
                cart_id=cart.id,
                dish_id=dish.id,
                quantity=new_qty,
                unit_price_paise=dish.price_paise,
            )
        )
    else:
        existing.quantity = new_qty
        existing.unit_price_paise = dish.price_paise
    cart.restaurant_id = r.id
    bump(cart)
    await session.flush()
    return await cart_out(session, ctx, cart)


# --- Recent cart: the newest of the last replaced cart and the last order --------------------


async def _recent(session: AsyncSession, ctx: UserContext) -> RecentCart | None:
    saved = await session.get(SavedCart, ctx.user_id, populate_existing=True)
    order = await session.scalar(
        select(Order)
        .where(Order.user_id == ctx.user_id, Order.group_id.is_(None))  # friends' dishes
        .order_by(Order.placed_at.desc(), Order.id.desc())
        .limit(1)
    )
    if saved is None and order is None:
        return None
    use_saved = saved is not None and (order is None or saved.saved_at >= order.placed_at)
    if use_saved:
        assert saved is not None
        key, at, rid, raw = (
            f"cart:{saved.saved_at.isoformat()}",
            saved.saved_at,
            saved.restaurant_id,
            saved.items,
        )
    else:
        assert order is not None
        key, at, rid, raw = f"order:{order.id}", order.placed_at, order.restaurant_id, order.items

    r = await session.get(Restaurant, rid)
    assert r is not None
    ids = [str(it["dish_id"]) for it in raw]
    dishes = {d.id: d for d in await session.scalars(select(Dish).where(Dish.id.in_(ids)))}
    is_open = restaurant_is_open(r)
    lines: list[RecentLine] = []
    for it in raw:
        dish = dishes.get(str(it["dish_id"]))
        qty = min(int(it["quantity"]), MAX_QTY)
        if dish is None:
            continue  # gone from the catalog: nothing to show or restore
        reason: str | None = None
        if not is_open:
            reason = f"{r.name} is closed right now."
        elif not dish.is_available:
            reason = "Not available right now."
        else:
            violations = violations_for(dish, ctx.restrictions)
            if violations:  # today's profile wins over history
                reason = " ".join(v.message for v in violations)
        total = dish.price_paise * qty
        lines.append(
            RecentLine(
                dish_id=dish.id,
                name=dish.name,
                quantity=qty,
                unit_price=dish.price_paise // 100,
                line_total=total // 100,
                line_total_display=format_rupees(total),
                restorable=reason is None,
                reason=reason,
            )
        )
    ok_total = sum(dishes[ln.dish_id].price_paise * ln.quantity for ln in lines if ln.restorable)
    return RecentCart(
        key=key,
        source="replaced_cart" if use_saved else "order",
        at=at,
        order_id=None if use_saved or order is None else order.id,
        order_status=None if use_saved or order is None else order.status,
        restaurant_id=r.id,
        restaurant_name=r.name,
        items=lines,
        restorable_count=sum(ln.restorable for ln in lines),
        total=ok_total // 100,
        total_display=format_rupees(ok_total),
    )


async def recent(session: AsyncSession, ctx: UserContext) -> RecentOut:
    return RecentOut(recent=await _recent(session, ctx))


async def restore_recent(session: AsyncSession, ctx: UserContext, key: str) -> RestoreOut:
    """Put the recent cart (exactly the one the user was shown, by key) into the cart. The
    user's tap is the consent; the cart that was there becomes the recent cart, so the same
    button can switch back. Lines the profile no longer allows, or that are unavailable, are
    skipped and reported."""
    cart = await lock_cart(session, ctx)
    rec = await _recent(session, ctx)
    if rec is None:
        raise AppError(
            "NOTHING_TO_RESTORE",
            "There is no replaced cart or past order to restore.",
            status=404,
            hint="Ask Genie for something to eat.",
        )
    if rec.key != key:
        raise AppError(
            "RECENT_CHANGED",
            "Your recent cart changed since it was shown.",
            status=409,
            hint="Load GET /api/cart/recent again and restore what it shows.",
        )
    ok = [ln for ln in rec.items if ln.restorable]
    skipped = [
        SkippedLine(dish_id=ln.dish_id, name=ln.name, reason=ln.reason or "")
        for ln in rec.items
        if not ln.restorable
    ]
    if not ok:
        raise AppError(
            "NOTHING_TO_RESTORE",
            "None of those dishes can be ordered right now.",
            status=409,
            hint="Ask Genie for something similar.",
            details={"skipped": [s.model_dump() for s in skipped]},
        )

    previous = await cart_lines(session, cart)
    if rec.source == "replaced_cart":
        await session.execute(delete(SavedCart).where(SavedCart.user_id == ctx.user_id))
    if previous and cart.restaurant_id:
        await _save_replaced(session, ctx, cart.restaurant_id, previous)
    await session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    prices = {
        d.id: d.price_paise
        for d in await session.scalars(select(Dish).where(Dish.id.in_([ln.dish_id for ln in ok])))
    }
    for ln in ok:
        session.add(
            CartItem(
                cart_id=cart.id,
                dish_id=ln.dish_id,
                quantity=ln.quantity,
                unit_price_paise=prices[ln.dish_id],
            )
        )
    cart.restaurant_id = rec.restaurant_id
    bump(cart)
    await session.flush()
    return RestoreOut(
        cart=await cart_out(session, ctx, cart),
        restored=len(ok),
        skipped=skipped,
        saved_previous=bool(previous),
    )

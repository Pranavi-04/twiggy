"""One cart per user, one restaurant per cart. Every change bumps cart.version, which ties a
confirmation id to the exact cart the user saw."""

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import clock
from app.domain.allergens import parse_allergens
from app.domain.eta import delivery_fee_paise, distance_km, eta_minutes
from app.domain.safety import Restrictions
from app.errors import AppError
from app.models import Cart, CartItem, Dish, Restaurant
from app.schemas import format_rupees
from app.schemas_commerce import CartAddIn, CartLine, CartOut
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
    cart = await lock_cart(session, ctx)
    await session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    bump(cart)
    await session.flush()
    return await cart_out(session, ctx, cart)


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

    if cart.restaurant_id and cart.restaurant_id != r.id and await cart_lines(session, cart):
        if not body.replace_cart:
            held = await session.get(Restaurant, cart.restaurant_id)
            raise AppError(
                "CART_RESTAURANT_MISMATCH",
                f"Your cart has dishes from {held.name if held else cart.restaurant_id}. "
                "A cart can hold one restaurant.",
                status=409,
                hint="Ask the user, then retry with replace_cart=true to empty the cart first.",
                details={
                    "dish_id": dish.id,
                    "dish_name": dish.name,
                    "restaurant_id": r.id,
                    "restaurant_name": r.name,
                    "cart_restaurant_id": cart.restaurant_id,
                    "cart_restaurant_name": held.name if held else None,
                },
            )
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

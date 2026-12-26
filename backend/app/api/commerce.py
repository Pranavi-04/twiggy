from typing import Annotated

from fastapi import APIRouter, Header, Query, status

from app.api.deps import Ctx, Session
from app.config import get_settings
from app.errors import AppError
from app.schemas_commerce import (
    CancelIn,
    CartAddIn,
    CartOut,
    MenuOut,
    MenuParams,
    OrderOut,
    PlaceIn,
    PreviewIn,
    PreviewOut,
    RecentOut,
    RestoreIn,
    RestoreOut,
    SearchParams,
    SearchResult,
    SuggestionsOut,
    UsualsOut,
    UsualsParams,
)
from app.services import cart, catalog, orders, usuals
from app.services import suggestions as suggest

router = APIRouter()


# --- Restaurants ----------------------------------------------------------------------------


@router.get("/restaurants/search", tags=["restaurants"])
async def search(
    params: Annotated[SearchParams, Query()], ctx: Ctx, session: Session
) -> SearchResult:
    """Restaurants in the user's city with their ETA and up to 5 matching dishes.
    The profile's diet and allergens always apply; filters can only tighten them."""
    return await catalog.search(session, ctx, params)


@router.get("/restaurants/{restaurant_id}/menu", tags=["restaurants"])
async def menu(
    restaurant_id: str, params: Annotated[MenuParams, Query()], ctx: Ctx, session: Session
) -> MenuOut:
    return await catalog.menu(
        session, ctx, restaurant_id, params.include_unsafe, params.diet, params.exclude_allergens
    )


@router.get("/suggestions", tags=["restaurants"])
async def suggestions(ctx: Ctx, session: Session) -> SuggestionsOut:
    """Up to 3 dishes for the time of day and the weather in the user's city. All are safe for
    the profile, within its budget and orderable now."""
    return await suggest.suggestions(session, ctx)


# --- Cart -----------------------------------------------------------------------------------


@router.get("/cart", tags=["cart"])
async def view_cart(ctx: Ctx, session: Session) -> CartOut:
    out = await cart.view(session, ctx)
    await session.commit()
    return out


@router.post("/cart/items", tags=["cart"])
async def add_to_cart(body: CartAddIn, ctx: Ctx, session: Session) -> CartOut:
    """Add, set or remove a dish. A dish from another restaurant than the cart's is refused
    once (CART_RESTAURANT_MISMATCH, with the question to ask the user); after the user agrees,
    the same call with replace_cart=true empties the cart, which is kept as the recent cart."""
    try:
        out = await cart.add_item(session, ctx, body)
    except AppError as exc:
        if exc.code == cart.REPLACE_CHALLENGE_CODE:
            await session.commit()  # keep the challenge: replace_cart=true then counts
        raise
    await session.commit()
    return out


@router.get("/cart/recent", tags=["cart"])
async def recent_cart(ctx: Ctx, session: Session) -> RecentOut:
    """The newest of the user's last replaced cart and their last order, with each dish
    re-checked against today's profile, availability and prices."""
    return await cart.recent(session, ctx)


@router.post("/cart/recent/restore", tags=["cart"])
async def restore_recent_cart(body: RestoreIn, ctx: Ctx, session: Session) -> RestoreOut:
    """Put the recent cart shown (by its key) into the cart. The cart that was there becomes
    the recent cart, so restoring again switches back. Unsafe or unavailable dishes are
    skipped and listed."""
    out = await cart.restore_recent(session, ctx, body.key)
    await session.commit()
    return out


@router.delete("/cart", tags=["cart"])
async def clear_cart(ctx: Ctx, session: Session) -> CartOut:
    out = await cart.clear(session, ctx)
    await session.commit()
    return out


# --- Orders ---------------------------------------------------------------------------------


@router.post("/orders/preview", tags=["orders"])
async def preview_order(body: PreviewIn, ctx: Ctx, session: Session) -> PreviewOut:
    """Check every cart line against the profile plus any diet / exclude_allergens stated in
    chat, then issue a confirmation id. A conflicting line refuses the whole preview."""
    try:
        out = await orders.preview(session, ctx, body.max_total, body.diet, body.exclude_allergens)
    except AppError as exc:
        if exc.code == "PRICE_CHANGED":
            await session.commit()  # keep the repriced cart
        raise
    await session.commit()
    return out


@router.post("/orders", tags=["orders"], status_code=status.HTTP_201_CREATED)
async def place_order(body: PlaceIn, ctx: Ctx, session: Session) -> OrderOut:
    try:
        out = await orders.place(session, ctx, body)
    except AppError as exc:
        if exc.code in orders.CHALLENGE_CODES:
            await session.commit()  # keep the challenge: the next ack on this id then counts
        raise
    await session.commit()
    return out


@router.get("/orders", tags=["orders"])
async def list_orders(
    ctx: Ctx,
    session: Session,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> list[OrderOut]:
    """The user's own orders, newest first."""
    return await orders.list_orders(session, ctx, limit, offset)


@router.get("/orders/latest", tags=["orders"])
async def latest_order(ctx: Ctx, session: Session) -> OrderOut:
    return await orders.track(session, ctx, None)


@router.get("/orders/usuals", tags=["orders"])
async def order_usuals(
    params: Annotated[UsualsParams, Query()], ctx: Ctx, session: Session
) -> UsualsOut:
    """The user's top 3 repeat orders (delivered only), filtered by today's diet and
    allergens, tightened by any diet / exclude_allergens stated in chat."""
    return await usuals.usuals(
        session,
        ctx,
        diet=params.diet,
        exclude_allergens=params.exclude_allergens,
        orderable_only=params.orderable_only,
    )


@router.get("/orders/{order_id}", tags=["orders"])
async def track_order(order_id: str, ctx: Ctx, session: Session) -> OrderOut:
    return await orders.track(session, ctx, order_id)


@router.post("/orders/{order_id}/cancel", tags=["orders"])
async def cancel_order(order_id: str, body: CancelIn, ctx: Ctx, session: Session) -> OrderOut:
    out = await orders.cancel(session, ctx, order_id, body.reason)
    await session.commit()
    return out


# --- Admin (tests and demos) ----------------------------------------------------------------


@router.post("/admin/restaurants/{restaurant_id}/open", tags=["admin"])
async def set_open(
    restaurant_id: str,
    is_open: bool,
    session: Session,
    x_admin_token: Annotated[str, Header()] = "",
) -> dict[str, object]:
    expected = get_settings().admin_token
    if not expected or x_admin_token != expected:
        raise AppError("NOT_FOUND", "Not found.", status=404)
    r = await catalog.get_restaurant(session, restaurant_id)
    r.is_open = is_open
    await session.commit()
    return {"id": r.id, "is_open": r.is_open}

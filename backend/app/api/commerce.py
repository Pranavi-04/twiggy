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
    SearchParams,
    SearchResult,
)
from app.services import cart, catalog, orders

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


# --- Cart -----------------------------------------------------------------------------------


@router.get("/cart", tags=["cart"])
async def view_cart(ctx: Ctx, session: Session) -> CartOut:
    out = await cart.view(session, ctx)
    await session.commit()
    return out


@router.post("/cart/items", tags=["cart"])
async def add_to_cart(body: CartAddIn, ctx: Ctx, session: Session) -> CartOut:
    out = await cart.add_item(session, ctx, body)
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
    try:
        out = await orders.preview(session, ctx, body.max_total)
    except AppError as exc:
        if exc.code == "PRICE_CHANGED":
            await session.commit()  # keep the repriced cart
        raise
    await session.commit()
    return out


@router.post("/orders", tags=["orders"], status_code=status.HTTP_201_CREATED)
async def place_order(body: PlaceIn, ctx: Ctx, session: Session) -> OrderOut:
    out = await orders.place(session, ctx, body)
    await session.commit()
    return out


@router.get("/orders", tags=["orders"])
async def list_orders(ctx: Ctx, session: Session) -> list[OrderOut]:
    return await orders.list_orders(session, ctx)


@router.get("/orders/latest", tags=["orders"])
async def latest_order(ctx: Ctx, session: Session) -> OrderOut:
    return await orders.track(session, ctx, None)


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

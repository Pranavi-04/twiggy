"""A user's usuals: repeat orders from the user_usuals view, checked against today's profile.

History never overrides the profile: a usual with a dish the user can no longer eat (a new
allergy, a stricter diet) is left out and only counted in hidden_unsafe. A diet or allergens
stated in chat (diet / exclude_allergens) tighten the profile for one call, as in a search.
"""

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Dish, Restaurant
from app.schemas_commerce import Usual, UsualDish, UsualsOut
from app.services.catalog import restaurant_is_open, restrictions_for, violations_for
from app.services.context import UserContext

TOP = 3
SCAN = 20  # ranked rows read before the profile filter


async def usuals(
    session: AsyncSession,
    ctx: UserContext,
    limit: int = TOP,
    diet: str | None = None,
    exclude_allergens: list[str] | None = None,
    orderable_only: bool = False,
) -> UsualsOut:
    """Up to `limit` usuals in the view's rank (most ordered, then most recent). With
    orderable_only, usuals that cannot be ordered right now are skipped before the limit, so
    the next ranked orderable ones fill their place."""
    restr = restrictions_for(ctx, diet, exclude_allergens or [])
    rows = (
        await session.execute(
            text(
                "SELECT restaurant_id, dish_ids, times_ordered, last_ordered_at, last_items "
                "FROM user_usuals WHERE user_id = :u ORDER BY rank LIMIT :n"
            ),
            {"u": ctx.user_id, "n": SCAN},
        )
    ).all()
    if not rows:
        return UsualsOut(usuals=[], hidden_unsafe=0, note="No delivered orders yet, so no usuals.")

    dish_ids = {d for r in rows for d in r.dish_ids}
    dishes = {
        d.id: d for d in (await session.scalars(select(Dish).where(Dish.id.in_(dish_ids)))).all()
    }
    rids = {r.restaurant_id for r in rows}
    restaurants = {
        r.id: r
        for r in (await session.scalars(select(Restaurant).where(Restaurant.id.in_(rids)))).all()
    }

    out: list[Usual] = []
    hidden = 0
    for row in rows:
        found = [dishes.get(i) for i in row.dish_ids]
        if any(d is None or violations_for(d, restr) for d in found):
            hidden += 1  # the profile wins over history
            continue
        r = restaurants[row.restaurant_id]
        orderable = restaurant_is_open(r) and all(d is not None and d.is_available for d in found)
        if len(out) >= limit or (orderable_only and not orderable):
            continue
        qty = {it["dish_id"]: int(it["quantity"]) for it in row.last_items}
        lines = [
            UsualDish(
                dish_id=d.id, name=d.name, quantity=qty.get(d.id, 1), price=d.price_paise // 100
            )
            for d in found
            if d is not None
        ]
        out.append(
            Usual(
                restaurant_id=r.id,
                restaurant_name=r.name,
                dishes=lines,
                total=sum(dishes[x.dish_id].price_paise * x.quantity for x in lines) // 100,
                times_ordered=row.times_ordered,
                last_ordered=row.last_ordered_at.date().isoformat(),
                orderable_now=orderable,
            )
        )
    note = None
    if not out:
        note = (
            "Every past usual has a dish the profile now rules out."
            if hidden
            else "No past usual can be ordered right now."
        )
    elif hidden:
        note = f"{hidden} past usual(s) left out: a dish now breaks the profile."
    return UsualsOut(usuals=out, hidden_unsafe=hidden, note=note)

"""A user's usuals: repeat orders from the user_usuals view, checked against today's profile.

History never overrides the profile: a usual with a dish the user can no longer eat (a new
allergy, a stricter diet) is left out and only counted in hidden_unsafe.
"""

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Dish, Restaurant
from app.schemas_commerce import Usual, UsualDish, UsualsOut
from app.services.catalog import restaurant_is_open, violations_for
from app.services.context import UserContext

TOP = 3
SCAN = 20  # ranked rows read before the profile filter


async def usuals(session: AsyncSession, ctx: UserContext, limit: int = TOP) -> UsualsOut:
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
        if any(d is None or violations_for(d, ctx.restrictions) for d in found):
            hidden += 1  # the profile wins over history
            continue
        if len(out) >= limit:
            continue
        qty = {it["dish_id"]: int(it["quantity"]) for it in row.last_items}
        lines = [
            UsualDish(
                dish_id=d.id, name=d.name, quantity=qty.get(d.id, 1), price=d.price_paise // 100
            )
            for d in found
            if d is not None
        ]
        r = restaurants[row.restaurant_id]
        out.append(
            Usual(
                restaurant_id=r.id,
                restaurant_name=r.name,
                dishes=lines,
                total=sum(dishes[x.dish_id].price_paise * x.quantity for x in lines) // 100,
                times_ordered=row.times_ordered,
                last_ordered=row.last_ordered_at.date().isoformat(),
                orderable_now=restaurant_is_open(r)
                and all(d is not None and d.is_available for d in found),
            )
        )
    note = None
    if not out:
        note = "Every past usual has a dish the profile now rules out."
    elif hidden:
        note = f"{hidden} past usual(s) left out: a dish now breaks the profile."
    return UsualsOut(usuals=out, hidden_unsafe=hidden, note=note)

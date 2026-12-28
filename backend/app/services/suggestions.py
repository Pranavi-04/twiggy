"""Dishes that suit the time of day and the weather, all safe for the user and orderable now."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import clock
from app.domain.suggest import base_name, dish_names, headline, slot_at, weather_fit
from app.models import Dish, Restaurant
from app.schemas import format_rupees
from app.schemas_commerce import SuggestedDish, SuggestionsOut
from app.services import weather
from app.services.catalog import restaurant_is_open, violations_for
from app.services.context import UserContext

TOP = 3


async def suggestions(session: AsyncSession, ctx: UserContext) -> SuggestionsOut:
    slot, kind = slot_at(clock.now()), await weather.current(ctx.city)
    wanted = dish_names(slot, kind)
    rows = await session.execute(
        select(Dish, Restaurant)
        .join(Restaurant, Restaurant.id == Dish.restaurant_id)
        .where(Restaurant.city == ctx.city, Dish.is_available)
        .order_by(Dish.rating.desc(), Dish.price_paise, Dish.id)
    )
    best: dict[str, tuple[Dish, Restaurant]] = {}
    for dish, r in rows.all():
        name = base_name(dish.name)
        if name in best or not (slot in dish.meal_slots or name in wanted):
            continue
        if not restaurant_is_open(r):
            continue
        if ctx.budget_paise is not None and dish.price_paise > ctx.budget_paise:
            continue
        if violations_for(dish, ctx.restrictions):
            continue
        best[name] = (dish, r)
    # Tagged dishes first, the best fit for the weather leading (the sort keeps the order by
    # rating). The hand-written lists fill what is left.
    tagged = sorted(
        (n for n, (d, _) in best.items() if slot in d.meal_slots),
        key=lambda n: weather_fit(best[n][0].weather_tags, kind),
    )
    names = dict.fromkeys(tagged + [n for n in wanted if n in best])
    picks = [best[n] for n in names][:TOP]
    return SuggestionsOut(
        headline=headline(slot, kind, ctx.city),
        slot=slot,
        weather=kind,
        dishes=[
            SuggestedDish(
                dish_id=d.id,
                name=d.name,
                restaurant_name=r.name,
                price_display=format_rupees(d.price_paise),
                message=f"I'd like {d.name} from {r.name}",
            )
            for d, r in picks
        ],
    )

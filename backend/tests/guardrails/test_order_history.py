"""get_order_history on every transport: the chat's diet and allergens hide past orders the
user cannot eat now, and the call with no parameters answers exactly as before."""

from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.clock import clock
from app.services.simulator import advance_due
from tests.guardrails.conftest import MakeUser, edited, first

PEANUT_DISH = (
    "SELECT d.id, d.restaurant_id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
    "WHERE r.is_open AND d.is_available AND r.city = 'Bengaluru' AND d.price_paise <= 30000 "
    "AND d.veg_type = 'veg' AND 'peanut' = ANY(d.allergens) ORDER BY d.id LIMIT 1"
)


async def test_order_history_takes_the_chats_allergens(
    make_user: MakeUser, seeded: AsyncEngine
) -> None:
    user = await make_user()
    nuts = await first(seeded, PEANUT_DISH)
    assert (await user.tools.add_to_cart(nuts.id, quantity=1)).ok
    preview = (await user.tools.preview_order()).data
    assert (await user.tools.place_order(preview["confirmation_id"])).ok
    clock.advance(minutes=120)
    async with async_sessionmaker(seeded, expire_on_commit=False)() as session:
        await advance_due(session, clock.now())

    plain = (await user.tools.get_order_history()).data
    assert [u["dishes"][0]["dish_id"] for u in plain["usuals"]] == [nuts.id]
    assert plain["hidden_unsafe"] == 0 and plain["usuals"][0]["orderable_now"]

    hidden = (await user.tools.get_order_history(exclude_allergens="peanut")).data
    assert hidden["usuals"] == [] and hidden["hidden_unsafe"] == 1

    async with edited(
        seeded,
        "UPDATE restaurants SET is_open = false WHERE id = :r",
        "UPDATE restaurants SET is_open = true WHERE id = :r",
        r=nuts.restaurant_id,
    ):
        closed = (await user.tools.get_order_history()).data
        only = (await user.tools.get_order_history(orderable_only=True)).data
    assert [u["orderable_now"] for u in closed["usuals"]] == [False]
    assert only["usuals"] == [] and only["hidden_unsafe"] == 0

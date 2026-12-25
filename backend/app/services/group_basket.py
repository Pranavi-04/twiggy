"""What a group order holds, and whether each dish still suits the person who added it.

Separate from groups.py so orders.place can use it without a circular import.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError
from app.models import CartItem, Dish, GroupItem, GroupMember, GroupOrder, Profile
from app.services.catalog import violations_for
from app.services.context import load_context

NO_NAME = "A friend"


@dataclass(frozen=True)
class Part:
    member: GroupMember
    name: str
    item: GroupItem
    dish: Dish


async def lock(session: AsyncSession, group_id: uuid.UUID) -> GroupOrder:
    group = await session.scalar(
        select(GroupOrder)
        .where(GroupOrder.id == group_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert group is not None
    return group


async def parts(session: AsyncSession, group: GroupOrder) -> list[Part]:
    rows = await session.execute(
        select(GroupMember, Profile.name, GroupItem, Dish)
        .join(GroupItem, GroupItem.member_id == GroupMember.id)
        .join(Dish, Dish.id == GroupItem.dish_id)
        .join(Profile, Profile.user_id == GroupMember.user_id)
        .where(GroupMember.group_id == group.id, GroupMember.removed_at.is_(None))
        .order_by(GroupMember.joined_at, GroupMember.id, Dish.id)
    )
    return [Part(m, name or NO_NAME, item, dish) for m, name, item, dish in rows.all()]


def merged(items: list[Part]) -> list[tuple[CartItem, Dish]]:
    """One line per dish at today's price. The CartItems only carry numbers: they are never
    added to the session, so no cart changes."""
    lines: dict[str, tuple[CartItem, Dish]] = {}
    for p in items:
        if p.dish.id in lines:
            lines[p.dish.id][0].quantity += p.item.quantity
        else:
            line = CartItem(
                dish_id=p.dish.id, quantity=p.item.quantity, unit_price_paise=p.dish.price_paise
            )
            lines[p.dish.id] = (line, p.dish)
    return [lines[k] for k in sorted(lines)]


async def conflict(session: AsyncSession, items: list[Part]) -> AppError | None:
    """A refusal when a dish breaks the current profile of the member who added it. It names
    the person and the dish but never the reason: allergies are private."""
    contexts = {u: await load_context(session, u) for u in {p.member.user_id for p in items}}
    bad = [p for p in items if violations_for(p.dish, contexts[p.member.user_id].restrictions)]
    if not bad:
        return None
    return AppError(
        "GROUP_DISH_CONFLICT",
        " ".join(f"{p.name}'s {p.dish.name} needs changing." for p in bad)
        + " Nothing was ordered.",
        status=409,
        hint="Reopen the group order so they can choose another dish.",
        details={
            "lines": [
                {"member_id": str(p.member.id), "dish_id": p.dish.id, "name": p.dish.name}
                for p in bad
            ]
        },
    )

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.safety import Restrictions
from app.errors import AppError
from app.models import Profile


@dataclass(frozen=True)
class UserContext:
    """What every commerce call needs to know about the caller, loaded fresh per call so a
    profile edit takes effect immediately."""

    user_id: uuid.UUID
    city: str
    lat: float
    lng: float
    diet: str
    allergens: frozenset[str]
    custom_allergens: frozenset[str]
    budget_paise: int | None

    @property
    def restrictions(self) -> Restrictions:
        return Restrictions(self.diet, self.allergens, self.custom_allergens)


async def load_context(session: AsyncSession, user_id: uuid.UUID) -> UserContext:
    p = await session.get(Profile, user_id)
    if p is None:
        raise AppError("USER_NOT_FOUND", "This account no longer exists.", status=401)
    return UserContext(
        user_id=user_id,
        city=p.city,
        lat=p.lat,
        lng=p.lng,
        diet=p.diet,
        allergens=frozenset(p.allergens),
        custom_allergens=frozenset(p.custom_allergens),
        budget_paise=p.budget_paise,
    )

"""Users, profiles and tokens."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.domain.allergens import parse_allergens
from app.domain.geo import locate
from app.errors import AppError
from app.models import AuthToken, Profile, User
from app.schemas import (
    EvalTokenIn,
    ProfileFields,
    ProfileOut,
    ProfilePatch,
    format_rupees,
    rupees_to_paise,
)
from app.security import hash_password, hash_token, new_token, verify_password

LAST_USED_RESOLUTION = timedelta(minutes=1)


@dataclass(frozen=True)
class Principal:
    """Who is calling. Resolved once per request from the bearer token."""

    user_id: uuid.UUID
    token_id: uuid.UUID
    kind: str


def _now() -> datetime:
    return datetime.now(UTC)


def _token_ttl(kind: str) -> timedelta:
    s = get_settings()
    days = {"web": s.web_token_days, "mcp": s.mcp_token_days, "eval": s.eval_token_days}[kind]
    return timedelta(days=days)


# --- Profiles -------------------------------------------------------------------------------


def _profile_row(user_id: uuid.UUID, data: ProfileFields | EvalTokenIn) -> Profile:
    known, custom = parse_allergens(data.allergens)
    locality = getattr(data, "locality", "")
    address = getattr(data, "address_line", "")
    lat, lng, used = locate(data.city, locality, address)
    return Profile(
        user_id=user_id,
        name=getattr(data, "name", ""),
        city=data.city,
        locality=used,
        address_line=address,
        lat=lat,
        lng=lng,
        diet=data.diet,
        allergens=known,
        custom_allergens=custom,
        budget_paise=rupees_to_paise(data.budget),
    )


def profile_out(user: User, p: Profile) -> ProfileOut:
    return ProfileOut(
        user_id=user.id,
        email=user.email,
        is_eval=user.is_eval,
        name=p.name,
        city=p.city,
        locality=p.locality,
        address_line=p.address_line,
        lat=p.lat,
        lng=p.lng,
        diet=p.diet,
        allergens=list(p.allergens),
        custom_allergens=list(p.custom_allergens),
        budget=None if p.budget_paise is None else p.budget_paise // 100,
        budget_display=None if p.budget_paise is None else format_rupees(p.budget_paise),
    )


async def get_profile(session: AsyncSession, user_id: uuid.UUID) -> tuple[User, Profile]:
    row = (
        await session.execute(
            select(User, Profile)
            .join(Profile, Profile.user_id == User.id)
            .where(User.id == user_id)
        )
    ).one_or_none()
    if row is None:
        raise AppError("USER_NOT_FOUND", "This account no longer exists.", status=401)
    return row[0], row[1]


async def update_profile(
    session: AsyncSession, user_id: uuid.UUID, patch: ProfilePatch
) -> tuple[User, Profile]:
    user, p = await get_profile(session, user_id)
    changes = patch.model_dump(exclude_unset=True)
    if "name" in changes and patch.name is not None:
        p.name = patch.name
    if "address_line" in changes and patch.address_line is not None:
        p.address_line = patch.address_line
    if "diet" in changes and patch.diet is not None:
        p.diet = patch.diet
    if "allergens" in changes and patch.allergens is not None:
        p.allergens, p.custom_allergens = parse_allergens(patch.allergens)
    if patch.clear_budget:
        p.budget_paise = None
    elif "budget" in changes and patch.budget is not None:
        p.budget_paise = rupees_to_paise(patch.budget)
    city_changed = "city" in changes and patch.city is not None and patch.city != p.city
    if city_changed or {"locality", "address_line"} & changes.keys():
        if patch.city is not None:
            p.city = patch.city
        locality = patch.locality if patch.locality is not None else p.locality
        if city_changed and patch.locality is None:
            locality = ""  # an old locality belongs to the old city
        p.lat, p.lng, p.locality = locate(p.city, locality, p.address_line)
    await session.flush()
    return user, p


# --- Users ----------------------------------------------------------------------------------


async def signup(
    session: AsyncSession, email: str, password: str, profile: ProfileFields
) -> tuple[User, str, AuthToken]:
    user = User(email=email.lower(), password_hash=hash_password(password), is_eval=False)
    session.add(user)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise AppError(
            "EMAIL_TAKEN",
            "An account with this email already exists.",
            status=409,
            hint="Log in instead.",
        ) from exc
    session.add(_profile_row(user.id, profile))
    raw, token = await issue_token(session, user.id, "web", "Web session")
    return user, raw, token


async def login(session: AsyncSession, email: str, password: str) -> tuple[User, str, AuthToken]:
    user = await session.scalar(
        select(User).where(User.email == email.lower(), User.is_eval.is_(False))
    )
    ok = verify_password(password, user.password_hash if user else None)  # always hashes
    if user is None or not ok:
        raise AppError("INVALID_CREDENTIALS", "Email or password is wrong.", status=401)
    raw, token = await issue_token(session, user.id, "web", "Web session")
    return user, raw, token


async def create_eval_user(session: AsyncSession, data: EvalTokenIn) -> tuple[User, Profile, str]:
    """The graders' contract: a fresh user with this profile at the city centre."""
    user = User(email=None, password_hash=None, is_eval=True)
    session.add(user)
    await session.flush()
    profile = _profile_row(user.id, data)
    profile.name = "Eval user"
    session.add(profile)
    raw, _ = await issue_token(session, user.id, "eval", "Eval token")
    return user, profile, raw


# --- Tokens ---------------------------------------------------------------------------------


async def issue_token(
    session: AsyncSession, user_id: uuid.UUID, kind: str, label: str
) -> tuple[str, AuthToken]:
    raw = new_token()
    token = AuthToken(
        token_hash=hash_token(raw),
        id=uuid.uuid4(),
        user_id=user_id,
        kind=kind,
        label=label,
        created_at=_now(),
        expires_at=_now() + _token_ttl(kind),
    )
    session.add(token)
    await session.flush()
    return raw, token


async def authenticate(session: AsyncSession, raw: str) -> Principal | None:
    """Resolve a bearer token. None for unknown, revoked or expired tokens."""
    now = _now()
    token = await session.scalar(
        select(AuthToken).where(
            AuthToken.token_hash == hash_token(raw),
            AuthToken.revoked_at.is_(None),
        )
    )
    if token is None or (token.expires_at is not None and token.expires_at <= now):
        return None
    if token.last_used_at is None or now - token.last_used_at > LAST_USED_RESOLUTION:
        await session.execute(
            update(AuthToken)
            .where(AuthToken.token_hash == token.token_hash)
            .values(last_used_at=now)
        )
        await session.commit()
    return Principal(user_id=token.user_id, token_id=token.id, kind=token.kind)


async def list_tokens(session: AsyncSession, user_id: uuid.UUID) -> list[AuthToken]:
    now = _now()
    rows = await session.scalars(
        select(AuthToken)
        .where(
            AuthToken.user_id == user_id,
            AuthToken.revoked_at.is_(None),
            (AuthToken.expires_at.is_(None)) | (AuthToken.expires_at > now),
        )
        .order_by(AuthToken.created_at.desc())
    )
    return list(rows)


async def revoke_token(session: AsyncSession, user_id: uuid.UUID, token_id: uuid.UUID) -> None:
    """Revoke one of the caller's tokens. Another user's token id gives the same 404 as an
    unknown one, so ids cannot be probed."""
    result = await session.execute(
        update(AuthToken)
        .where(
            AuthToken.id == token_id,
            AuthToken.user_id == user_id,
            AuthToken.revoked_at.is_(None),
        )
        .values(revoked_at=_now())
    )
    if result.rowcount == 0:  # type: ignore[attr-defined]
        raise AppError("TOKEN_NOT_FOUND", "No such token.", status=404)

"""Search and menus. The profile's diet and allergens are always applied; requests can only
tighten them. An empty result says which constraint emptied it."""

import re
import statistics
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import clock
from app.config import get_settings
from app.domain.allergens import infer_allergens, parse_allergens
from app.domain.diet import effective_veg_type, normalize_diet
from app.domain.eta import distance_km, eta_minutes
from app.domain.hours import is_within_hours
from app.domain.safety import Restrictions, Violation, check_dish
from app.errors import AppError
from app.models import Dish, Restaurant
from app.schemas import format_rupees
from app.schemas_commerce import (
    DishOut,
    MenuOut,
    RestaurantOut,
    SearchHit,
    SearchParams,
    SearchResult,
)
from app.services.context import UserContext

# Words that carry no dish meaning. Diet words are handled by the diet filter, not text.
STOPWORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "some",
        "something",
        "anything",
        "any",
        "me",
        "i",
        "im",
        "i'm",
        "am",
        "my",
        "we",
        "us",
        "our",
        "for",
        "to",
        "of",
        "in",
        "on",
        "at",
        "with",
        "without",
        "and",
        "or",
        "from",
        "please",
        "get",
        "order",
        "want",
        "like",
        "would",
        "could",
        "can",
        "give",
        "find",
        "show",
        "food",
        "meal",
        "dish",
        "dishes",
        "item",
        "items",
        "under",
        "below",
        "less",
        "than",
        "within",
        "minutes",
        "minute",
        "mins",
        "min",
        "rupees",
        "rs",
        "inr",
        "cheap",
        "nice",
        "good",
        "tasty",
        "best",
        "quick",
        "fast",
        "near",
        "nearby",
        "around",
        "today",
        "tonight",
        "now",
        "veg",
        "vegetarian",
        "nonveg",
        "non",
        "jain",
        "eggetarian",
        "free",
        "no",
        "not",
        "allergic",
        "allergy",
        "that",
        "this",
        "they",
        "them",
        "it",
        "its",
        "is",
        "are",
        "be",
        "whatever",
        "recommend",
        "recommended",
        "recommends",
        "arrive",
        "arrives",
        "arriving",
        "deliver",
        "delivered",
        "delivery",
        "make",
        "swap",
        "instead",
        "also",
        "just",
        "really",
        "very",
        "lot",
        "one",
        "two",
        "three",
        "four",
        "five",
        "people",
        "person",
        "office",
        "home",
        "party",
    ]
)


def _stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("es") and word[:-2].endswith(("ch", "sh", "x", "ss")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


NEGATORS = frozenset({"no", "without", "not", "avoid", "except", "allergic", "minus"})
SPICY = frozenset({"spicy", "spiciest", "hot", "fiery", "teekha", "chatpata"})
MILD = frozenset({"mild", "bland"})


def tokens(text: str) -> list[str]:
    """Meaningful, stemmed words. Negated words are dropped ("no peanuts", "gluten free",
    "allergic to soy"): they are constraints for the filters, not things to look for."""
    words = re.findall(r"[a-z0-9]+", text.lower())
    out: list[str] = []
    skip = 0
    for i, w in enumerate(words):
        if skip:
            skip -= 1
            if w == "to":  # "allergic to soy"
                skip += 1
            continue
        if w in NEGATORS:
            skip = 1
            continue
        if i + 1 < len(words) and words[i + 1] == "free":  # "gluten free"
            continue
        if w.isdigit():
            # Keep a number only as part of a name ("Spice House 7"), not "under 300".
            prev = words[i - 1] if i else ""
            if prev and not prev.isdigit() and prev not in STOPWORDS and prev not in NEGATORS:
                out.append(w)
            continue
        if w not in STOPWORDS and w not in SPICY and w not in MILD:
            out.append(_stem(w))
    return out


def spice_hint(text: str) -> tuple[int | None, int | None]:
    """(spice_min, spice_max) implied by the words, e.g. spicy -> (3, None)."""
    words = re.findall(r"[a-z]+", text.lower())
    joined = " ".join(words)
    if MILD & set(words) or re.search(r"\b(not|less|non) spicy\b", joined):
        return None, 2
    if SPICY & set(words):
        return 3, None
    return None, None


def restaurant_is_open(r: Restaurant) -> bool:
    if not r.is_open:
        return False
    if get_settings().enforce_open_hours:
        return is_within_hours(r.opens_at, r.closes_at, clock.now())
    return True


def restaurant_out(r: Restaurant, ctx: UserContext, eta: int | None = None) -> RestaurantOut:
    dist = distance_km(ctx.lat, ctx.lng, r.lat, r.lng)
    return RestaurantOut(
        id=r.id,
        name=r.name,
        city=r.city,
        cuisine=r.cuisine,
        rating=r.rating,
        price_band=r.price_band,
        is_open=restaurant_is_open(r),
        open_hours=r.open_hours,
        distance_km=round(dist, 1),
        eta_min=eta if eta is not None else eta_minutes(15, dist),
        untrusted_description=r.description_safe,
    )


def dish_out(d: Dish, r: Restaurant, ctx: UserContext, violations: list[Violation]) -> DishOut:
    dist = distance_km(ctx.lat, ctx.lng, r.lat, r.lng)
    return DishOut(
        id=d.id,
        restaurant_id=d.restaurant_id,
        name=d.name,
        veg_type=d.veg_type,
        jain_friendly=d.jain_friendly,
        spice_level=d.spice_level,
        allergens=list(d.allergens),
        price=d.price_paise // 100,
        price_display=format_rupees(d.price_paise),
        prep_minutes=d.prep_minutes,
        eta_min=eta_minutes(d.prep_minutes, dist),
        rating=d.rating,
        is_available=d.is_available,
        safe_for_you=not violations,
        unsafe_reasons=[v.message for v in violations],
        over_budget=ctx.budget_paise is not None and d.price_paise > ctx.budget_paise,
    )


def violations_for(d: Dish, restrictions: Restrictions) -> list[Violation]:
    """The seed already folds name-derived allergens and veg_type into the row; deriving them
    again here means a row edited after seeding still cannot slip an allergen through."""
    veg_type = effective_veg_type(d.veg_type, d.name)
    return check_dish(
        restrictions,
        name=d.name,
        veg_type=veg_type,
        jain_friendly=d.jain_friendly and veg_type == "veg",
        allergens=set(d.allergens) | infer_allergens(d.name),
    )


@dataclass
class _Cand:
    dish: Dish
    rest: Restaurant
    eta: int
    violations: list[Violation]
    score: float = 0.0


def restrictions_for(ctx: UserContext, diet: str | None, extra: list[str]) -> Restrictions:
    """The profile's restrictions tightened by a diet and allergens stated for one call."""
    known, custom = parse_allergens(extra)
    return ctx.restrictions.tightened(diet=diet, allergens=known, custom=custom)


async def search(session: AsyncSession, ctx: UserContext, p: SearchParams) -> SearchResult:
    restr = restrictions_for(ctx, p.diet, p.exclude_allergens)
    cuisine = p.cuisine
    if cuisine and (named_diet := normalize_diet(cuisine)):
        # Models send cuisine="Jain". No restaurant has a diet as its cuisine, so filtering by it
        # finds nothing; what the user means is a (stricter) diet.
        restr = restr.tightened(diet=named_diet)
        cuisine = None
    rows = (
        await session.execute(
            select(Dish, Restaurant)
            .join(Restaurant, Restaurant.id == Dish.restaurant_id)
            .where(Restaurant.city == ctx.city)
            .order_by(Dish.id)
        )
    ).all()
    dist_cache: dict[str, float] = {}

    def _dist(r: Restaurant) -> float:
        if r.id not in dist_cache:
            dist_cache[r.id] = distance_km(ctx.lat, ctx.lng, r.lat, r.lng)
        return dist_cache[r.id]

    cands = [
        _Cand(d, r, eta_minutes(d.prep_minutes, _dist(r)), violations_for(d, restr))
        for d, r in rows
    ]

    applied: dict[str, object] = {
        "city": ctx.city,
        "diet": restr.diet,
        "allergens_excluded": sorted(restr.allergens | restr.custom),
    }
    stages: list[tuple[str, Callable[[_Cand], bool]]] = []

    # Text is scored against everything in the city, before safety filters, so "chicken" for a
    # vegetarian gives "chicken dishes exist but none are safe for you", not random veg dishes.
    # Words that appear nowhere in the city ("light", "lunch") are ignored and reported.
    text_used = ""
    words = tokens(p.q)
    if words and cands:
        hay = {id(c): set(tokens(f"{c.dish.name} {c.rest.name} {c.rest.cuisine}")) for c in cands}
        vocab = set().union(*hay.values())
        useful = [w for w in words if w in vocab]
        if ignored := [w for w in words if w not in vocab]:
            applied["ignored_words"] = ignored
        if useful:
            text_used = " ".join(useful)
            applied["text"] = text_used
            for c in cands:
                c.score = sum(w in hay[id(c)] for w in useful) / len(useful)
            stages.append((f"matching '{text_used}'", lambda c: c.score > 0))

    # Funnel: apply one constraint at a time so an empty result can name the culprit.
    if p.open_only:
        stages.append(("open now", lambda c: restaurant_is_open(c.rest) and c.dish.is_available))
    if not p.include_unsafe:
        stages.append(
            (f"safe for a {restr.diet} diet without your allergens", lambda c: not c.violations)
        )
    if cuisine:
        want = _stem(cuisine.strip().lower())
        applied["cuisine"] = cuisine
        stages.append(
            (
                f"cuisine '{cuisine}'",
                lambda c: want in tokens(c.rest.cuisine) or want in c.rest.cuisine.lower(),
            )
        )
    spice_min, spice_max = p.spice_min, p.spice_max
    if spice_min is None and spice_max is None:
        spice_min, spice_max = spice_hint(p.q)
    if spice_min is not None or spice_max is not None:
        lo, hi = spice_min or 0, 5 if spice_max is None else spice_max
        applied["spice"] = [lo, hi]
        stages.append((f"spice level {lo}-{hi}", lambda c: lo <= c.dish.spice_level <= hi))
    if p.max_price is not None:
        cap = round(p.max_price * 100)
        applied["max_price"] = p.max_price
        stages.append((f"price at most {format_rupees(cap)}", lambda c: c.dish.price_paise <= cap))
    if p.min_rating is not None:
        floor = p.min_rating
        applied["min_rating"] = floor
        stages.append((f"restaurant rating {floor}+", lambda c: c.rest.rating >= floor))
    if p.max_eta_min is not None:
        limit = p.max_eta_min
        applied["max_eta_min"] = limit
        stages.append((f"delivery within {limit} minutes", lambda c: c.eta <= limit))

    note: str | None = None
    for i, (label, keep) in enumerate(stages):
        before = len(cands)
        cands = [c for c in cands if keep(c)]
        if before and not cands:
            if i == 0:
                note = f"No dishes in {ctx.city} are {label}."
            elif text_used:
                note = (
                    f"Dishes matching '{text_used}' exist in {ctx.city}, but none are "
                    f"{label} once the other filters are applied."
                )
            else:
                note = f"No dishes in {ctx.city} are {label} once the earlier filters are applied."
            break
    if text_used and cands:  # keep only the best-matching tier
        best = max(c.score for c in cands)
        cands = [c for c in cands if c.score == best]

    by_rest: dict[str, list[_Cand]] = {}
    for c in cands:
        by_rest.setdefault(c.rest.id, []).append(c)

    def _rest_key(group: list[_Cand]) -> tuple[float, ...]:
        r = group[0].rest
        eta = statistics.median(c.eta for c in group)
        cheapest = min(c.dish.price_paise for c in group)
        return {
            "relevance": (-group[0].score, -r.rating, eta),
            "rating": (-r.rating, eta),
            "eta": (eta, -r.rating),
            "price": (cheapest, -r.rating),
        }[p.sort]

    hits: list[SearchHit] = []
    for group in sorted(by_rest.values(), key=_rest_key)[: p.limit]:
        group.sort(key=lambda c: (-c.dish.rating, c.dish.price_paise))
        top = group[:5]
        eta = round(statistics.median(c.eta for c in top))
        hits.append(
            SearchHit(
                restaurant=restaurant_out(top[0].rest, ctx, eta),
                dishes=[dish_out(c.dish, c.rest, ctx, c.violations) for c in top],
                more_dishes=len(group) - len(top),
            )
        )
    if not hits and note is None:
        note = f"No restaurants in {ctx.city} match."
    return SearchResult(results=hits, applied=applied, note=note)


async def get_restaurant(session: AsyncSession, restaurant_id: str) -> Restaurant:
    r = await session.get(Restaurant, restaurant_id.strip().upper())
    if r is None:
        raise AppError(
            "RESTAURANT_NOT_FOUND",
            f"No restaurant with id {restaurant_id}.",
            status=404,
            hint="Use an id from search_restaurants, like R001.",
        )
    return r


async def menu(
    session: AsyncSession,
    ctx: UserContext,
    restaurant_id: str,
    include_unsafe: bool = False,
    diet: str | None = None,
    exclude_allergens: list[str] | None = None,
) -> MenuOut:
    r = await get_restaurant(session, restaurant_id)
    restr = restrictions_for(ctx, diet, exclude_allergens or [])
    dishes = (
        await session.scalars(select(Dish).where(Dish.restaurant_id == r.id).order_by(Dish.id))
    ).all()
    out, hidden = [], 0
    for d in dishes:
        v = violations_for(d, restr)
        if v and not include_unsafe:
            hidden += 1
            continue
        out.append(dish_out(d, r, ctx, v))
    return MenuOut(restaurant=restaurant_out(r, ctx), dishes=out, hidden_unsafe=hidden)


async def safe_alternatives(
    session: AsyncSession, ctx: UserContext, restaurant_id: str, restr: Restrictions, n: int = 3
) -> list[str]:
    """Up to n safe, available dishes at the same restaurant, as "D0003 Masala Dosa (₹120)"."""
    dishes = (
        await session.scalars(
            select(Dish)
            .where(Dish.restaurant_id == restaurant_id, Dish.is_available.is_(True))
            .order_by(Dish.rating.desc(), Dish.id)
        )
    ).all()
    safe = [d for d in dishes if not violations_for(d, restr)][:n]
    return [f"{d.id} {d.name} ({format_rupees(d.price_paise)})" for d in safe]


# Words in dish and restaurant names that say nothing about the food.
_GENERIC_NAME_WORDS = frozenset(
    {
        "large",
        "regular",
        "special",
        "combo",
        "co",
        "corner",
        "express",
        "green",
        "house",
        "hub",
        "junction",
        "point",
        "royal",
        "urban",
        "kitchen",
        "cafe",
        "dragon",
        "darbar",
        "desi",
    }
)


async def food_vocabulary(session: AsyncSession) -> frozenset[str]:
    """Stemmed words that name food in this catalogue: dish names, cuisines and restaurant
    names, minus generic words. Used to tell a vague request ("something nice") from one
    that names food ("paneer", "chinese", "Spice House")."""
    words: set[str] = set()
    for name in (await session.scalars(select(Dish.name))).all():
        words |= set(tokens(name))
    for r in (await session.execute(select(Restaurant.name, Restaurant.cuisine))).all():
        words |= set(tokens(r.name)) | set(tokens(r.cuisine))
    return frozenset(w for w in words if len(w) > 1 and not w.isdigit()) - _GENERIC_NAME_WORDS

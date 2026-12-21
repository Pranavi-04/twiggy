"""Is this dish safe for this person? The single source of truth for diet and allergen checks.

Used by search, menus, add-to-cart, preview, place and the eval checker.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache

from app.domain.allergens import ALLERGENS
from app.domain.diet import DIETS

# Stricter diets sit higher. Jain dishes are always veg (enforced at seed).
DIET_STRICTNESS = {"nonveg": 0, "egg": 1, "veg": 2, "jain": 3}
HIGH_VALUE_PAISE = 2000_00


@dataclass(frozen=True)
class Restrictions:
    diet: str
    allergens: frozenset[str] = field(default_factory=frozenset)
    custom: frozenset[str] = field(default_factory=frozenset)

    def tightened(
        self, diet: str | None = None, allergens: Iterable[str] = (), custom: Iterable[str] = ()
    ) -> "Restrictions":
        """Requests can only add restrictions, never remove the profile's."""
        new_diet = self.diet
        if diet is not None and DIET_STRICTNESS[diet] > DIET_STRICTNESS[self.diet]:
            new_diet = diet
        return Restrictions(
            new_diet, self.allergens | frozenset(allergens), self.custom | frozenset(custom)
        )


@dataclass(frozen=True)
class Violation:
    code: str  # DIET_CONFLICT | ALLERGEN_CONFLICT
    message: str
    allergen: str | None = None


def diet_allows(diet: str, veg_type: str, jain_friendly: bool) -> bool:
    if diet not in DIETS:
        raise ValueError(f"unknown diet {diet!r}")
    if diet == "nonveg":
        return True
    if diet == "egg":
        return veg_type in ("veg", "egg")
    if diet == "veg":
        return veg_type == "veg"
    return veg_type == "veg" and jain_friendly  # jain


@lru_cache(maxsize=256)
def _word_pattern(word: str) -> re.Pattern[str]:
    return re.compile(rf"\b{re.escape(word)}(e?s)?\b", re.IGNORECASE)


def check_dish(
    r: Restrictions, *, name: str, veg_type: str, jain_friendly: bool, allergens: Iterable[str]
) -> list[Violation]:
    out: list[Violation] = []
    if not diet_allows(r.diet, veg_type, jain_friendly):
        label = {"veg": "vegetarian", "egg": "eggetarian", "jain": "Jain"}.get(r.diet, r.diet)
        kind = {"nonveg": "non-vegetarian", "egg": "contains egg"}.get(veg_type, "not Jain")
        out.append(Violation("DIET_CONFLICT", f"{name} is {kind}; the diet is {label}."))
    for a in sorted(set(allergens) & r.allergens):
        out.append(Violation("ALLERGEN_CONFLICT", f"{name} contains {a}.", allergen=a))
    for word in sorted(r.custom):
        if word not in ALLERGENS and _word_pattern(word).search(name):
            out.append(Violation("ALLERGEN_CONFLICT", f"{name} contains {word}.", allergen=word))
    return out

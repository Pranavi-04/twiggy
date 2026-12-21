"""Deterministic constraints from what the user types: diet, allergens, budget, time, spice.

These never come from the LLM. They are read from each new message with plain patterns, merged
into the chat's session constraints (which only ever tighten), and injected into every tool
call, so a model that forgets "no peanuts" cannot drop it.
"""

import re
from dataclasses import dataclass, field, replace
from typing import Any

from app.domain.allergens import normalize_allergen
from app.domain.safety import DIET_STRICTNESS
from app.services.catalog import spice_hint


@dataclass(frozen=True)
class SessionConstraints:
    diet: str | None = None
    allergens: frozenset[str] = field(default_factory=frozenset)
    custom: frozenset[str] = field(default_factory=frozenset)
    max_total: int | None = None  # rupees, for the whole order
    max_eta_min: int | None = None
    spice_min: int | None = None
    spice_max: int | None = None

    def merge(self, other: "SessionConstraints") -> "SessionConstraints":
        """Combine two sets of constraints. The result is never looser than either."""
        return SessionConstraints(
            diet=stricter_diet(self.diet, other.diet),
            allergens=self.allergens | other.allergens,
            custom=self.custom | other.custom,
            max_total=_min(self.max_total, other.max_total),
            max_eta_min=_min(self.max_eta_min, other.max_eta_min),
            spice_min=_max(self.spice_min, other.spice_min),
            spice_max=_min(self.spice_max, other.spice_max),
        )

    @property
    def empty(self) -> bool:
        return self == SessionConstraints()

    def to_dict(self) -> dict[str, Any]:
        return {
            "diet": self.diet,
            "allergens": sorted(self.allergens),
            "custom": sorted(self.custom),
            "max_total": self.max_total,
            "max_eta_min": self.max_eta_min,
            "spice_min": self.spice_min,
            "spice_max": self.spice_max,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "SessionConstraints":
        if not d:
            return cls()
        return cls(
            diet=d.get("diet"),
            allergens=frozenset(d.get("allergens") or ()),
            custom=frozenset(d.get("custom") or ()),
            max_total=d.get("max_total"),
            max_eta_min=d.get("max_eta_min"),
            spice_min=d.get("spice_min"),
            spice_max=d.get("spice_max"),
        )

    def describe(self) -> str:
        """One line for the system prompt."""
        parts = []
        if self.diet:
            parts.append(f"diet {self.diet}")
        if self.allergens or self.custom:
            parts.append("no " + ", ".join(sorted(self.allergens | self.custom)))
        if self.max_total:
            parts.append(f"total at most ₹{self.max_total}")
        if self.max_eta_min:
            parts.append(f"delivery within {self.max_eta_min} min")
        if self.spice_min is not None:
            parts.append(f"spice at least {self.spice_min}/5")
        if self.spice_max is not None:
            parts.append(f"spice at most {self.spice_max}/5")
        return "; ".join(parts) or "none stated"


def stricter_diet(a: str | None, b: str | None) -> str | None:
    if a is None or b is None:
        return a or b
    return a if DIET_STRICTNESS[a] >= DIET_STRICTNESS[b] else b


def _min(a: int | None, b: int | None) -> int | None:
    return b if a is None else a if b is None else min(a, b)


def _max(a: int | None, b: int | None) -> int | None:
    return b if a is None else a if b is None else max(a, b)


# --- Patterns -------------------------------------------------------------------------------

_NONVEG = re.compile(r"\bnon[\s-]?veg(etarian)?\b", re.I)
_DIETS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("jain", re.compile(r"\bjain\b", re.I)),
    ("veg", re.compile(r"\b(vegan|vegetarian|veggie|pure veg|veg only|only veg|veg)\b", re.I)),
    ("egg", re.compile(r"\b(eggetarian|ovo[\s-]?vegetarian)\b", re.I)),
)
_VEGAN = re.compile(r"\bvegan\b", re.I)

_WORD = r"[a-z][a-z_-]*"
# "no peanuts", "without dairy", "avoid gluten", "can't eat egg", "nothing with soy"
_EXCLUDE = re.compile(
    rf"\b(?:no|without|avoid|avoiding|skip|can'?t eat|cannot eat|nothing with|free of)\s+"
    rf"({_WORD}(?:\s+{_WORD})?)",
    re.I,
)
# "gluten free", "dairy-free"
_FREE = re.compile(rf"\b({_WORD})[\s-]free\b", re.I)
# "allergic to soy and peanuts", "I have a nut allergy", "allergy: dairy"
_ALLERGIC = re.compile(
    rf"\ballergic to\s+({_WORD}(?:(?:\s*,\s*|\s+and\s+|\s+or\s+|\s+){_WORD})*)", re.I
)
_ALLERGY = re.compile(rf"\b({_WORD}(?:\s+{_WORD})?)\s+allerg(?:y|ies)\b", re.I)

_NOT_ALLERGENS = frozenset(
    {"i", "a", "an", "the", "am", "have", "my", "to", "and", "or", "food", "any", "anything"}
)

_MONEY = r"(?:rs\.?|inr|₹)?\s*(\d{2,6})(?:\s*(?:rs|rupees|inr|/-))?"
_BUDGET = re.compile(
    rf"\b(?:under|below|less than|within|max(?:imum)?|up ?to|not more than|budget(?: of| is)?)"
    rf"\s*{_MONEY}(?!\s*(?:min|mins|minutes|hrs?|hours?)\b)",
    re.I,
)
_BUDGET_SUFFIX = re.compile(r"(?:₹|rs\.?\s*)(\d{2,6})\s*(?:budget|max)\b", re.I)
_ETA = re.compile(r"\b(?:in|within|under|by|less than)\s+(\d{1,3})\s*(?:min|mins|minutes)\b", re.I)
_HALF_HOUR = re.compile(r"\b(?:in|within|under)\s+(?:half an hour|30 ?min)\b", re.I)
_HOUR = re.compile(r"\b(?:in|within|under)\s+(?:an|one|1) hour\b", re.I)


def _singular(word: str) -> str:
    return word[:-1] if word.endswith("s") and not word.endswith("ss") else word


def _allergen_words(phrase: str) -> tuple[set[str], set[str]]:
    """(known allergens, plausible custom words) in a short phrase like 'peanuts and dairy'."""
    known: set[str] = set()
    custom: set[str] = set()
    parts = re.split(r"\s*,\s*|\s+and\s+|\s+or\s+", phrase.lower().strip())
    for part in parts:
        part = part.strip()
        if not part or part in _NOT_ALLERGENS:
            continue
        found = normalize_allergen(part)
        if not found:  # try word by word: "peanut sauce", "tree nuts please", "cashews"
            for word in part.split():
                found |= normalize_allergen(word) or normalize_allergen(_singular(word))
        if found:
            known |= found
        elif re.fullmatch(r"[a-z]{3,20}", part):
            custom.add(part)
    return known, custom


def extract_constraints(text: str) -> SessionConstraints:
    """Constraints stated in one user message. Unrelated text yields empty constraints."""
    diet: str | None = None
    scrubbed = _NONVEG.sub(" ", text)  # "non veg" never means veg
    for name, pattern in _DIETS:
        if pattern.search(scrubbed):
            diet = stricter_diet(diet, name)

    known: set[str] = set()
    custom: set[str] = set()
    for m in _EXCLUDE.finditer(text):
        k, _ = _allergen_words(m.group(1))
        known |= k  # "no rush" must not become an allergen: only known words count here
    for m in _FREE.finditer(text):
        k, _ = _allergen_words(m.group(1))
        known |= k
    for pattern in (_ALLERGIC, _ALLERGY):
        for m in pattern.finditer(text):
            k, c = _allergen_words(m.group(1))
            known |= k
            custom |= c  # an explicit allergy to an unknown word is kept and matched on names
    if _VEGAN.search(text):
        known |= {"dairy", "egg"}

    max_total: int | None = None
    for m in _BUDGET.finditer(text):
        max_total = _min(max_total, int(m.group(1)))
    for m in _BUDGET_SUFFIX.finditer(text):
        max_total = _min(max_total, int(m.group(1)))

    eta: int | None = None
    for m in _ETA.finditer(text):
        eta = _min(eta, int(m.group(1)))
    if _HALF_HOUR.search(text):
        eta = _min(eta, 30)
    if _HOUR.search(text):
        eta = _min(eta, 60)

    spice_min, spice_max = spice_hint(text)
    return SessionConstraints(
        diet=diet,
        allergens=frozenset(known),
        custom=frozenset(custom),
        max_total=max_total,
        max_eta_min=eta,
        spice_min=spice_min,
        spice_max=spice_max,
    )


def without_diet(c: SessionConstraints) -> SessionConstraints:
    return replace(c, diet=None)

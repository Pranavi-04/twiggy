"""Allergen vocabulary and inference from dish text.

The dataset's allergen list is trusted as a floor, never as the whole truth: a dish whose name
names an allergen (\"Peanut Chikki\", \"Paneer ...\") gets that allergen even if the list omits it.
"""

import re

ALLERGENS: frozenset[str] = frozenset(
    {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}
)

# Words users and dish names use, mapped to the dataset vocabulary.
_KEYWORDS: dict[str, tuple[str, ...]] = {
    "peanut": ("peanut", "peanuts", "groundnut", "moongphali", "mungfali"),
    "tree_nut": (
        "cashew",
        "kaju",
        "almond",
        "badam",
        "pistachio",
        "pista",
        "walnut",
        "akhrot",
        "hazelnut",
        "tree nut",
        "tree nuts",
        "tree_nut",
    ),
    "dairy": (
        "dairy",
        "milk",
        "paneer",
        "ghee",
        "butter",
        "cream",
        "malai",
        "cheese",
        "curd",
        "dahi",
        "raita",
        "lassi",
        "kulfi",
        "khoa",
        "khoya",
        "makhani",
        "rabri",
        "kheer",
        "rasmalai",
        "custard",
        "lactose",
    ),
    "gluten": (
        "gluten",
        "wheat",
        "maida",
        "atta",
        "naan",
        "roti",
        "paratha",
        "kulcha",
        "bhatura",
        "bhature",
        "bread",
        "pav",
        "bun",
        "noodles",
        "pasta",
        "semolina",
        "rava",
        "sooji",
    ),
    "egg": ("egg", "eggs", "anda", "omelette", "omelet", "mayo", "mayonnaise"),
    "shellfish": (
        "shellfish",
        "prawn",
        "prawns",
        "shrimp",
        "shrimps",
        "crab",
        "lobster",
        "jhinga",
        "scampi",
    ),
    "soy": ("soy", "soya", "tofu", "edamame"),
}

_PATTERNS: dict[str, re.Pattern[str]] = {
    allergen: re.compile(r"\b(" + "|".join(re.escape(w) for w in words) + r")\b", re.IGNORECASE)
    for allergen, words in _KEYWORDS.items()
}


def infer_allergens(text: str) -> set[str]:
    """Allergens named in free text (dish names, or a user message like \"no peanuts\")."""
    return {allergen for allergen, pattern in _PATTERNS.items() if pattern.search(text)}


def normalize_allergen(word: str) -> str | None:
    """Map a user or client word (\"nuts\", \"Tree nut\", \"prawns\") to the vocabulary."""
    w = word.strip().lower().replace("-", " ")
    if w.replace(" ", "_") in ALLERGENS:
        return w.replace(" ", "_")
    if w in {"nut", "nuts"}:
        return "tree_nut"
    found = infer_allergens(w)
    return next(iter(found)) if len(found) == 1 else None


def effective_allergens(declared: list[str], name: str) -> list[str]:
    """Declared allergens plus any the dish name reveals, sorted for stable storage."""
    unknown = set(declared) - ALLERGENS
    if unknown:
        raise ValueError(f"unknown allergens {sorted(unknown)}")
    return sorted(set(declared) | infer_allergens(name))

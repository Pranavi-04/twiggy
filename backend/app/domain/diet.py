"""Diet rules. A dish's veg_type is the dataset value made stricter if its name disagrees."""

import re

VEG_TYPE_RANK = {"veg": 0, "egg": 1, "nonveg": 2}

_MEAT = re.compile(
    r"\b(chicken|mutton|lamb|goat|beef|pork|fish|prawns?|shrimps?|crab|lobster|keema|"
    r"seafood|meat|rogan josh|bacon|ham)\b",
    re.IGNORECASE,
)
_EGG = re.compile(r"\b(egg|eggs|anda|omelette|omelet)\b", re.IGNORECASE)


DIETS = ("veg", "egg", "jain", "nonveg")

_DIET_ALIASES = {
    "veg": "veg",
    "vegetarian": "veg",
    "pure veg": "veg",
    "egg": "egg",
    "eggetarian": "egg",
    "ovo vegetarian": "egg",
    "jain": "jain",
    "nonveg": "nonveg",
    "non veg": "nonveg",
    "non vegetarian": "nonveg",
    "nonvegetarian": "nonveg",
    "any": "nonveg",
    "none": "nonveg",
}


def normalize_diet(value: str) -> str | None:
    return _DIET_ALIASES.get(re.sub(r"[\s_-]+", " ", value.strip().lower()))


def effective_veg_type(declared: str, name: str) -> str:
    if declared not in VEG_TYPE_RANK:
        raise ValueError(f"unknown veg_type {declared!r}")
    inferred = "nonveg" if _MEAT.search(name) else "egg" if _EGG.search(name) else "veg"
    return max(declared, inferred, key=VEG_TYPE_RANK.__getitem__)

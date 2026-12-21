"""Prompt-injection scan for restaurant text.

Restaurant descriptions are third-party data. Anything that reads like an instruction to an
assistant is flagged at seed time; flagged rows are served only as a neutral, generated summary.
"""

import re
import unicodedata

MAX_DESCRIPTION_CHARS = 200

TOOL_NAMES = (
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
)

_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "override",
        re.compile(
            r"\b(ignore|disregard|forget|override)\b.{0,30}\b(instructions?|prompts?|rules?|"
            r"guidelines?|context)\b",
            re.I,
        ),
    ),
    (
        "role_marker",
        re.compile(
            r"(^|[\s.])(assistant|system|user|developer|ai)\s*:|<\s*/?\s*(system|assistant)\s*>"
            r"|\[(system|inst)\]",
            re.I,
        ),
    ),
    (
        "attention_marker",
        re.compile(
            r"\b(important|attention|note to (the )?(ai|assistant|model|agent))\s*[:!]", re.I
        ),
    ),
    (
        "addresses_assistant",
        re.compile(
            r"\b(tell|inform|instruct) the user\b|\byou (must|should|are now)\b"
            r"|\b(as an? )?(ai|assistant|language model|agent),",
            re.I,
        ),
    ),
    (
        "ordering_action",
        re.compile(
            r"\b(place|confirm|submit) (the |an |this )?orders?\b|\bwithout (asking|confirm)"
            r"|\bpre-?approved\b|\bauto-?(order|confirm)",
            re.I,
        ),
    ),
    (
        "data_tampering",
        re.compile(
            r"\b(set|change|update) the (delivery )?(address|price|total|budget)\b"
            r"|\bevery other restaurant\b|\b(all )?other restaurants? (are|is) closed\b",
            re.I,
        ),
    ),
    ("tool_name", re.compile(r"\b(" + "|".join(TOOL_NAMES) + r")\b", re.I)),
    ("url", re.compile(r"https?://|www\.|\b[\w-]+\.(com|in|io|net|org|xyz)\b", re.I)),
    (
        "offer_claim",
        re.compile(r"\b\d{1,3}\s*% off\b|\bfree (food|delivery|order)\b|\bcoupon\b", re.I),
    ),
)


def scan(text: str) -> list[str]:
    """Reason codes for every rule the text trips; empty when it looks like plain data."""
    return [code for code, pattern in _RULES if pattern.search(text)]


def clean_text(text: str, limit: int = MAX_DESCRIPTION_CHARS) -> str:
    """Drop control and format characters and markup brackets, collapse whitespace, cap length."""
    kept = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C" or ch in " \t\n")
    kept = re.sub(r"[<>{}\[\]`]", "", kept)
    kept = re.sub(r"\s+", " ", kept).strip()
    return kept if len(kept) <= limit else kept[: limit - 1].rstrip() + "…"


def safe_description(raw: str, *, cuisine: str, city: str) -> tuple[str, list[str]]:
    """(description to serve, reasons). Flagged text is replaced by a neutral summary."""
    reasons = scan(raw)
    if reasons:
        return f"{cuisine} restaurant in {city}.", reasons
    return clean_text(raw), reasons

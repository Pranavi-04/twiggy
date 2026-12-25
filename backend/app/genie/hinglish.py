"""Hinglish (Hindi in English letters) -> the English phrases Genie's rules already read.

normalize() feeds only the rule-based parsers in constraints.py and vague.py; the model always
receives the user's own words. It is deliberately a short list of phrases, not a translator:
- Exclusions matter most. Hindi puts the negation after the food ("peanut mat daalna"), where
  the English patterns cannot see it.
- When a phrase is ambiguous, prefer the reading that is stricter about food.
- Consent is not read from this output: classify_reply (graph.py) matches whole phrases,
  because Hindi "do" means both "give" and "two".
"""

import re
from collections.abc import Callable

_DEVANAGARI = re.compile(r"[\u0900-\u097f]")


def has_hindi_script(text: str) -> bool:
    return bool(_DEVANAGARI.search(text))


# Words that end a food name when reading backwards or forwards from a negation.
_BREAK = (
    r"aur|and|ya|or|ke|ki|ka|ko|se|mein|main|mai|me|mujhe|mujhko|hume|humein|hamein|bina|mat|nahi"
    r"|nahin|nhi|na|hai|hain|ho|chahiye|chaiye|lao|do|dena|kar|karo|but|par|lekin|magar|to|toh"
    r"|bhi|koi|kuch|usme|isme|please|with|without|no|not|tak|andar|kam|bilkul|zyada|jyada|under"
)
_W = rf"(?:tree\s+nuts?\b|(?!(?:{_BREAK})\b)[a-z][a-z_-]*)"
_AND = r"\s+(?:aur|and|ya|or)\s+"
_NEG = r"(?:mat|nahi|nahin|nhi)"
_VERB = (
    r"(?:daalna|dalna|daalo|dalo|daaliye|daale|daalen|dena|do|chahiye|chaiye|khaana|khana|khani"
    r"|khata|khati|khaate|khate|khaunga|khaungi|kha\s+sakta|kha\s+sakti|kha\s+sakte|hona|ho|hai"
    r"|rakhna|lana|milana|milaana|chalega|chalegi)"
)
# "peanut", "tree nuts", "peanut aur dahi". Before an "aur" only one word is taken, so
# "paneer dosa aur peanut mat daalna" does not rule out paneer.
_FOODS = rf"((?:{_W}{_AND})*{_W}(?:\s+{_W})?)"


def _no(foods: str) -> str:
    return " " + ", ".join(f"no {f.strip()}" for f in re.split(_AND, foods, flags=re.I)) + ". "


def _first_group_excluded(m: re.Match[str]) -> str:
    return _no(next(g for g in m.groups() if g))


def _allergic(m: re.Match[str]) -> str:
    # The full stop ends the list: what follows is what the user does want.
    return " allergic to " + " and ".join(re.split(_AND, m.group(1), flags=re.I)) + ". "


_HUNDREDS = {
    "ek": 100, "dedh": 150, "do": 200, "dhai": 250, "teen": 300, "char": 400, "chaar": 400,
    "panch": 500, "paanch": 500, "chhe": 600, "che": 600, "saat": 700, "aath": 800, "nau": 900,
}  # fmt: skip


def _hundreds(m: re.Match[str]) -> str:
    n = _HUNDREDS[m.group(1).lower()]
    return str(n if m.group(2).lower() == "sau" else n * 10)


_MIN = r"(?:min|mins|minute|minutes|minat)"
_IN = r"(?:mein|main|me|ke\s+(?:andar|ander)|tak|se\s+kam)"
_SPICY = r"(?:teekha|teekhi|tikha|tikhi|mirch|mirchi|spicy)"
_ME = r"(?:mujhe|mujhko|mereko|hume|humein|hamein|humko)"
_WANT = (
    r"(?:chahiye|chaiye|chahie|khana\s+hai|khani\s+hai|khila\s*do|khilao|mangwa\s*do|mangwao"
    r"|manga\s*do|mangao|dila\s*do|bhej\s*do|de\s*do|dedo|la\s*do|lao)"
)

_Repl = str | Callable[[re.Match[str]], str]
_RULES: tuple[tuple[re.Pattern[str], _Repl], ...] = tuple(
    (re.compile(p, re.I), r)
    for p, r in (
        # --- Food words
        (r"\b(?:doodh|dudh)\b", "milk"),
        (r"\b(?:machhli|machli|machchi)\b", "fish"),
        (r"\b(?:murgh|murga|murgi)\b", "chicken"),
        (r"\b(?:gosht|bakra)\b", "mutton"),
        (r"\b(?:nashta|naashta)\b", "breakfast"),
        (r"\b(?:meetha|mithai)\b", "dessert"),
        (r"\bchawal\b", "rice"),
        (r"\bshaa?kaa?haa?ri\b", "vegetarian"),
        (r"\bmaa?n?saa?haa?ri\b", "non veg"),
        # --- Allergies: "doodh se allergy hai", "peanut aur soy ki allergy hai"
        (rf"\b{_FOODS}\s+(?:se|ki|ka)\s+(?:koi\s+)?allergy\s+{_NEG}(?:\s+hai)?\b", " "),
        (rf"\b(?:koi\s+)?allergy\s+{_NEG}(?:\s+hai)?\b", " "),
        (
            rf"\b{_FOODS}\s+(?:se|ki|ka)\s+(?:allergy|allergic)(?:\s+(?:hai|hoon|hu|hun))?\b",
            _allergic,
        ),
        # --- Spice, before exclusions: "teekha nahi" is mild, not "no teekha"
        (
            rf"\b(?:(?:zyada|jyada)\s+)?{_SPICY}"
            rf"\s+(?:{_NEG}(?:\s+{_VERB})?|na\s+{_VERB}|kam)\b",
            "not spicy",
        ),
        (rf"\bkam\s+{_SPICY}\b", "not spicy"),
        (r"\b(?:teekha|teekhi|tikha|tikhi)\b", "spicy"),
        # --- Time and money, before "do" and "ke" are read as anything else
        (rf"\b(\d{{1,3}})\s*{_MIN}\s+{_IN}\b", r"in \1 minutes"),
        (rf"\baa?dh[ae]\s+ghant[ae]\s+{_IN}\b", "in 30 minutes"),
        (rf"\b(?:ek|1)\s+ghant[ae]\s+{_IN}\b", "in 1 hour"),
        (rf"\b({'|'.join(_HUNDREDS)})\s+(sau|hazaar|hazar)\b", _hundreds),
        (
            r"(?:₹|\brs\.?\s*|\b)(\d[\d,]*(?:\.\d+)?\s?k?)\s*(?:rs\.?|rupees?|rupaye|rupay|rupaiye|/-)?"
            r"\s+(?:ke\s+(?:andar|ander|neeche|niche)|se\s+(?:kam|neeche|niche)|tak)\b",
            r"under \1 rupees",
        ),
        # --- Exclusions: "bina dahi (ke)", "dahi ke bina", "peanut mat daalna"
        (
            rf"\b({_W})\s+ke\s+(?:bina|bagair|bagher)\b"
            rf"|\bbina\s+((?:{_W}{_AND})*{_W}(?:\s+{_W})?)\s+ke\b"
            rf"|\bbina\s+({_W}(?:{_AND}{_W})*)",
            _first_group_excluded,
        ),
        (
            rf"\b{_FOODS}(?:\s+(?:bhi|ko|mujhe|hume|main|mai|bilkul|zyada|please|to|toh))*"
            rf"\s+(?:{_NEG}(?:\s+{_VERB})?|na\s+{_VERB})\b",
            _first_group_excluded,
        ),
        # --- The cart and edits
        (
            r"\bcart\s+(?:mein|main|me)\s+(?:daa?l|rakh|add\s+kar)\s*(?:do|dena|lo|na)\b",
            "add to cart",
        ),
        (r"\b(?:hata|nikaa?l)\s*(?:do|dena|o)\b", "remove"),
        (r"\b(?:do|2)\s+kar\s*(?:do|dena)\b", "make it 2"),
        (r"\b(?:teen|3)\s+kar\s*(?:do|dena)\b", "make it 3"),
        (r"\b(?:badal\s*(?:do|dena)|badlo)\b", "change"),
        (r"\bkuch\s+(?:aur|alag|dusra|doosra)\b", "something else"),
        (r"\b(?:ek\s+aur|aur\s+ek)\b", "one more"),
        (r"\bkar\s*(?:do|dena)\b", "please"),
        (r"\bbhi\b", "also"),
        (r"\b(?:isko|ise|yeh|ye)\b", "this"),
        (r"\b(?:usko|use\s+hi|woh|wo)\b", "that"),
        # --- The usual
        (r"\b(?:hamesha|roz)\s+(?:wala|wali|jaisa)\b", "the usual"),
        (r"\bpichh?li\s+baar\s+(?:wala|wali|jaisa|jaisi)\b", "like last time"),
        # --- "mujhe X chahiye": a request, in the order the English rules expect
        (rf"\b{_ME}\s+do\s+{_WANT}\b", "i want two"),
        (rf"\b{_ME}\s+([^,.!?]+?)\s+{_WANT}\b", r"i want \1"),
    )
)  # fmt: skip


def normalize(text: str) -> str:
    """The message with known Hinglish phrases in English. Plain English is returned as is."""
    out = text
    for pattern, repl in _RULES:
        out = pattern.sub(repl, out)
    return text if out == text else re.sub(r"\s+", " ", out).strip()

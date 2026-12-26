"""Is a request too vague to pick food? Decided by plain word lists, not by the model.

A message is vague when it names no dish, cuisine, restaurant, diet, spice level or meal
("something nice", "make it two", "hello"). "The usual" and "like last time" are their own
case: Genie offers up to 3 past orders to repeat instead of a generic question, and
pick_option reads which one the reply chose.

A reply to a preview such as "change" or "something else" is a vague edit: it asks for a change
but names nothing to change, so Genie asks what to change instead of guessing.
"""

import re
from collections.abc import Sequence
from typing import Any, Literal

from app.genie.constraints import extract_constraints
from app.genie.hinglish import normalize
from app.services.catalog import _stem, tokens

# Food words beyond the catalogue's own names: meals, occasions and common dish types.
_LEXICON_TEXT = """
breakfast brunch lunch dinner supper snack tiffin starter dessert sweet drink beverage juice
lassi tea chai coffee shake office party curry pizza burger sandwich wrap pasta soup salad
roti naan kebab kabab tandoori momo noodle rice biryani pulao dosa idli thali chaat chicken
mutton fish prawn meat egg paneer dal veg vegetarian vegan nonveg jain spicy spice mild
healthy light street chinese indian italian continental
"""
FOOD_LEXICON = frozenset(_stem(w) for w in _LEXICON_TEXT.split())

_USUAL = re.compile(
    r"\b(?:(?:the|my|our)\s+usual|like\s+last\s+time|same\s+as\s+(?:last\s+time|before|usual)"
    r"|what\s+i\s+(?:usually|always)\s+(?:get|order|have)|repeat\s+(?:my|the)\s+(?:last\s+)?order"
    r"|order\s+again)\b",
    re.I,
)


def wants_usual(text: str) -> bool:
    return bool(_USUAL.search(normalize(text)))


# About an order already placed ("cancel that order", "where is my order", "order kahan hai").
# It names no food, but it is not a vague food request either.
_ABOUT_ORDER = re.compile(
    r"\bcancel(?:led|lation)?\b|\btrack(?:ing)?\b"
    r"|\b(?:where|when|status|kahan|kaha|kab)\b.*\b(?:order|food|delivery)\b"
    r"|\b(?:order|food|delivery)\b.*\b(?:where|status|late|kahan|kaha|kab)\b",
    re.I,
)


def about_placed_order(text: str) -> bool:
    """True when the message asks to cancel or follow an order, not to choose food."""
    return bool(_ABOUT_ORDER.search(text))


def is_vague(text: str, vocabulary: frozenset[str]) -> bool:
    """True when the message names nothing to choose food by."""
    text = normalize(text)
    c = extract_constraints(text)
    if c.diet or c.spice_min is not None or c.spice_max is not None:
        return False
    if any(t in vocabulary for t in tokens(text)):  # negated words ("no peanuts") don't count
        return False
    words = re.findall(r"[a-z]+", text.lower())
    return not any(_stem(w) in FOOD_LEXICON for w in words)


# A vague edit asks for a change ("change", "something else", "different") and says nothing
# else: no dish, no number, no restaurant. "make it two", "remove the naan", "add a coke" and
# "change the restaurant" all name something, so they go to the model.
_EDIT_WORDS = frozenset(
    {"change", "changes", "edit", "modify", "else", "different", "another", "other", "instead"}
)
_EDIT_FILLER = frozenset(
    {
        "i", "want", "wanna", "would", "like", "to", "can", "could", "you", "we", "please",
        "pls", "plz", "it", "this", "that", "the", "order", "something", "some", "a", "an",
        "let", "lets", "let's", "me", "my", "one", "no", "not", "nah", "hmm", "ok", "okay",
        "actually", "just", "do", "make", "try", "thing", "something's", "bit", "little",
    }
)  # fmt: skip


def is_vague_edit(text: str, vocabulary: frozenset[str]) -> bool:
    """True for "change", "change it", "something else", "different": a change, nothing named."""
    text = normalize(text)
    if re.search(r"\d", text):  # "change it to 2" names a quantity
        return False
    words = re.findall(r"[a-z']+", text.lower())
    if not words or len(words) > 8 or not any(w in _EDIT_WORDS for w in words):
        return False
    if not all(w in _EDIT_WORDS or w in _EDIT_FILLER for w in words):
        return False
    return is_vague(text, vocabulary)


# Words that ask to add to what is already in the cart ("also a coke", "add a naan", "and a
# lassi", "one more"), checked when a new request finds dishes left in the cart. Without one,
# a new request starts from an empty cart.
_ADDITIVE = re.compile(
    r"\b(?:add|adding|also|plus|as well|along with|in addition)\b"
    r"|^\s*and\b"
    r"|\b(?:one|two|three|another|some|\d+)\s+more\b|\bmore of\b",
    re.I,
)


def wants_to_add(text: str) -> bool:
    """True when the message asks to add to the existing cart rather than start over."""
    return bool(_ADDITIVE.search(normalize(text)))


# Words that edit what is already in the cart ("make it two", "remove the naan"): with no
# preview pending they still refer to the cart, so a new request keeps it for the model.
_CART_EDIT = re.compile(
    r"\bmake (?:it|that|them|those)\b|\b(?:remove|delete|drop)\b|\b(?:my|the) cart\b",
    re.I,
)


def edits_cart(text: str) -> bool:
    """True when the message edits the existing cart ("make it two", "remove the naan")."""
    return bool(_CART_EDIT.search(normalize(text)))


# "Add to cart" in words: the user keeps Genie's suggestion in their cart without ordering it.
_TO_CART = re.compile(r"\b(?:add|put|keep|save|move)\b.*\b(?:cart|basket)\b", re.I)
_CART_FILLER = frozenset(
    {
        "add", "put", "keep", "save", "move", "it", "this", "that", "them", "these", "those",
        "to", "in", "into", "the", "my", "cart", "basket", "just", "for", "now", "only",
        "please", "pls", "ok", "okay", "yes", "yeah", "sure", "and", "later", "all", "of",
        "both", "everything", "go", "ahead", "can", "you", "i'll", "will", "instead",
    }
)  # fmt: skip


def asks_to_cart(text: str) -> bool:
    """True when the message asks to put food in the cart ("add a dosa to my cart")."""
    return bool(_TO_CART.search(normalize(text)))


def is_cart_only(text: str) -> bool:
    """True for "add to cart", "just put it in my cart for now": keep the order shown in the
    cart, and nothing else ("add a coke to my cart" names a dish, so it is an edit)."""
    text = normalize(text)
    words = re.findall(r"[a-z']+", text.lower())
    return asks_to_cart(text) and all(w in _CART_FILLER for w in words)


# A message that opens like a fresh order ("want something tangy", "get me a dosa", "order
# kadai paneer from X") starts a new request even while a preview is pending. Not when it
# points back at the current order ("order it", "want two", "i want that") or edits it.
_NEW_ORDER_OPENER = re.compile(
    r"^\s*(?:(?:ok(?:ay)?|no|nah|hmm+|actually|now|then|instead)[,!.\s]+)*"
    r"(?:i\s+)?(?:(?:really\s+)?(?:want|wanna|need|would like|'d like|feel like)"
    r"(?:\s+to\s+(?:have|eat|order|get))?"
    r"|get me|order|show me|find me|bring me|craving|i'?m craving|in the mood for|how about)"
    r"\s+(\S+)",
    re.I,
)
_POINTS_BACK = frozenset(
    {
        "it",
        "this",
        "that",
        "them",
        "these",
        "those",
        "now",
        "same",
        "the",
        "more",
        "another",
        "one",
        "two",
        "three",
        "four",
        "five",
        "to",
        "it.",
        "it!",
    }
)


# "something nice", "anything good?", "I'm hungry", "surprise me": asks for food, not for a change
# to the cart ("make it two", "one more", "something else").
_OPEN_REQUEST = re.compile(
    r"\b(?:some|any)thing\b(?!\s+else)|\bhungry\b|\bsurprise me\b|\b(?:suggest|recommend)\b", re.I
)


def asks_for_food(text: str) -> bool:
    """True when the message asks Genie to find food, whatever is already in the cart."""
    if starts_new_order(text):
        return True
    text = normalize(text)
    return bool(_OPEN_REQUEST.search(text)) and not (wants_to_add(text) or edits_cart(text))


_NAMED_DISH = re.compile(
    r"^\s*(?:i['\u2019]?d like|i would like|(?:i )?want|get me|order)\s+(?:an? |the )?"
    r"(.+?)\s+from\s+(.+?)[\s.!]*$",
    re.I,
)


def named_dish(text: str) -> tuple[str, str] | None:
    """("Lemon Rice (Special)", "Chaat Hub 1") from "I'd like Lemon Rice (Special) from Chaat Hub
    1", which is what a tapped suggestion sends. The caller checks both against the catalogue."""
    m = _NAMED_DISH.match(text)
    return (m.group(1).strip(), m.group(2).strip()) if m else None


def starts_new_order(text: str) -> bool:
    """True when the message asks for a new order rather than editing the pending one."""
    text = normalize(text)
    m = _NEW_ORDER_OPENER.search(text)
    if not m:
        return False
    first = m.group(1).lower().strip(".,!?")
    if first in _POINTS_BACK or first.isdigit():
        return False
    edit = re.search(r"\binstead of\b", text, re.I) or wants_to_add(text) or edits_cart(text)
    return not edit


# --- Picking one of the past orders Genie offered ("Want to repeat a past order?") ----------

_ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5,
}  # fmt: skip
# Words that may surround a pick ("go with 2", "the second one please", "no. 3").
_PICK_FILLER = frozenset(
    {
        "the", "one", "option", "number", "no", "num", "nr", "please", "pls", "plz", "go",
        "with", "i", "i'll", "ill", "take", "lets", "let's", "let", "us", "pick", "choose",
        "want", "that", "order", "repeat", "yes", "ok", "okay", "sure", "yeah", "yep", "just",
        "from", "me", "give", "get", "do", "is", "it", "will", "have", "id", "i'd", "like",
        "a", "fine", "thanks", "again", "wala", "wali", "haan", "ji", "chahiye",
    }
)  # fmt: skip
_PICK_YES = frozenset(
    {
        "yes", "y", "yeah", "yep", "yup", "ok", "okay", "sure", "haan", "han", "ha", "haa",
        "yes please", "ok please", "okay please", "sure please", "go ahead", "do it",
        "that one", "yes that one", "yes repeat it", "repeat it", "yes please repeat it",
    }
)  # fmt: skip
_NAME_GENERIC = frozenset({"the", "and", "of", "restaurant", "cafe", "kitchen", "house"})


# Hindi picks. Read only here: elsewhere "doosra" means "another" and "do" means "give".
_HINDI_PICKS = {
    "pehla": "first", "pehli": "first", "pehle": "first", "doosra": "second", "dusra": "second",
    "doosri": "second", "dusri": "second", "teesra": "third", "teesri": "third",
}  # fmt: skip
_HINDI_NUMBER = re.compile(
    r"\s*(?:(?:number|option)\s+)?(ek|do|teen)(?:\s+(?:number|wala|wali))?[\s.!]*", re.I
)


def _hindi_pick(text: str) -> str:
    """ "doosra wala" -> "second wala", "do" -> "2" (only when the number is the whole reply)."""
    if m := _HINDI_NUMBER.fullmatch(text):
        return {"ek": "1", "do": "2", "teen": "3"}[m.group(1).lower()]
    return re.sub(r"[a-z]+", lambda m: _HINDI_PICKS.get(m.group(), m.group()), text.lower())


def _pick_words(text: str) -> list[str]:
    return re.findall(r"\d+(?:st|nd|rd|th)?|[a-z']+", text.lower())


def pick_option(text: str, options: Sequence[dict[str, Any]]) -> int | Literal["ask"] | None:
    """Which offered past order the reply picks: its number (1-based), "ask" when the reply
    picks one but not which (a bare "yes" with several shown, a number out of range), or None
    when it is something else (a new request for the model).

    "2", "#2", "no. 2", "option 2", "second", "2nd", "the second one", "go with 2" and
    "2 please" pick by number; "chaat point" picks the one option whose restaurant name holds
    every word of the reply (besides filler)."""
    n = len(options)
    words = _pick_words(_hindi_pick(text))
    if not words or len(words) > 8:
        return None
    # A restaurant name: every non-filler word belongs to exactly one option's name.
    rest = [w for w in words if w not in _PICK_FILLER]
    if rest and any(w.isalpha() for w in rest):
        hits = [
            i
            for i, o in enumerate(options, 1)
            if set(rest) <= set(_pick_words(str(o.get("restaurant_name", ""))))
            and any(w.isalpha() and w not in _NAME_GENERIC for w in rest)
        ]
        if len(hits) == 1:
            return hits[0]
    # A number or ordinal, alone or with filler words.
    picks = [
        _ORDINALS[w] if w in _ORDINALS else int(w) for w in words if w in _ORDINALS or w.isdigit()
    ]
    others = [w for w in words if not (w in _ORDINALS or w.isdigit())]
    if len(picks) == 1 and all(w in _PICK_FILLER for w in others):
        return picks[0] if 1 <= picks[0] <= n else "ask"
    if " ".join(words) in _PICK_YES:
        return 1 if n == 1 else "ask"
    return None

"""Is a request too vague to pick food? Decided by plain word lists, not by the model.

A message is vague when it names no dish, cuisine, restaurant, diet, spice level or meal
("something nice", "make it two", "hello"). "The usual" and "like last time" are their own
case: Genie offers the user's top usual instead of a generic question.

A reply to a preview such as "change" or "something else" is a vague edit: it asks for a change
but names nothing to change, so Genie asks what to change instead of guessing.
"""

import re

from app.genie.constraints import extract_constraints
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
    return bool(_USUAL.search(text))


def is_vague(text: str, vocabulary: frozenset[str]) -> bool:
    """True when the message names nothing to choose food by."""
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
    return bool(_ADDITIVE.search(text))


# Words that edit what is already in the cart ("make it two", "remove the naan"): with no
# preview pending they still refer to the cart, so a new request keeps it for the model.
_CART_EDIT = re.compile(
    r"\bmake (?:it|that|them|those)\b|\b(?:remove|delete|drop)\b|\b(?:my|the) cart\b",
    re.I,
)


def edits_cart(text: str) -> bool:
    """True when the message edits the existing cart ("make it two", "remove the naan")."""
    return bool(_CART_EDIT.search(text))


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


def starts_new_order(text: str) -> bool:
    """True when the message asks for a new order rather than editing the pending one."""
    m = _NEW_ORDER_OPENER.search(text)
    if not m:
        return False
    first = m.group(1).lower().strip(".,!?")
    if first in _POINTS_BACK or first.isdigit():
        return False
    edit = re.search(r"\binstead of\b", text, re.I) or wants_to_add(text) or edits_cart(text)
    return not edit

"""Hinglish in the rule-based parsers: exclusions, limits, consent, edits and picks."""

import pytest

from app.domain.allergens import _KEYWORDS, normalize_allergen
from app.genie.constraints import extract_constraints
from app.genie.graph import classify_reply
from app.genie.hinglish import has_hindi_script, normalize
from app.genie.vague import (
    asks_to_cart,
    is_cart_only,
    is_vague,
    is_vague_edit,
    pick_option,
    starts_new_order,
    wants_to_add,
    wants_usual,
)

VOCAB = frozenset({"dosa", "paneer", "biryani"})


@pytest.mark.parametrize(
    ("text", "allergens"),
    [
        ("peanut mat daalna", {"peanut"}),
        ("mungfali nahi chahiye", {"peanut"}),
        ("moongfali bilkul mat dalna", {"peanut"}),
        ("mujhe dosa chahiye, peanut na ho", {"peanut"}),
        ("bina dahi", {"dairy"}),
        ("bina dahi ke dosa", {"dairy"}),
        ("dahi ke bina dosa", {"dairy"}),
        ("bina peanut aur anda ke", {"peanut", "egg"}),
        ("bina peanut ke bina dahi ke", {"peanut", "dairy"}),
        ("peanut ke bina dosa ke saath chutney", {"peanut"}),
        ("peanut aur soy mat daalna", {"peanut", "soy"}),
        ("peanut nahi, soy bhi nahi", {"peanut", "soy"}),
        ("tree nuts nahi khata", {"tree_nut"}),
        ("main anda nahi khati", {"egg"}),
        ("biryani mein kaju mat daalna", {"tree_nut"}),
        ("mujhe doodh se allergy hai", {"dairy"}),
        ("peanut aur soy se allergy hai", {"peanut", "soy"}),
        ("mujhe jhinga ki allergy hai", {"shellfish"}),
        # What is wanted next to what is excluded
        ("peanut se allergy hai paneer dosa chahiye", {"peanut"}),
        ("paneer dosa aur peanut mat daalna", {"peanut"}),
        ("paneer dosa, peanut nahi", {"peanut"}),
        ("paneer tikka lao na", set()),
        # Not exclusions
        ("koi allergy nahi hai", set()),
        ("peanut se allergy nahi hai", set()),
        ("koi baat nahi", set()),
        ("kuch nahi", set()),
        ("mujhe paneer chahiye", set()),
    ],
)
def test_exclusions(text: str, allergens: set[str]) -> None:
    c = extract_constraints(text)
    assert set(c.allergens) == allergens
    assert not c.custom


@pytest.mark.parametrize(
    "template",
    [
        "{} mat daalna",
        "{} nahi chahiye",
        "{} na ho",
        "bina {}",
        "bina {} ke",
        "{} ke bina",
        "main {} nahi khata",
        "mujhe {} se allergy hai",
        "{} ki allergy hai",
        "mujhe masala dosa chahiye, {} mat daalna",
        "masala dosa bina {} ke chahiye",
        "ek dosa bhej do {} bilkul nahi",
        "dosa chahiye 300 ke andar aur {} nahi hona chahiye",
        "{} aur onion mat daalna",
        "onion aur {} mat daalna",
    ],
)
def test_every_allergen_word_in_every_pattern(template: str) -> None:
    words = [w for ws in _KEYWORDS.values() for w in ws] + ["nuts"]
    missed = [
        w
        for w in words
        if not normalize_allergen(w) <= extract_constraints(template.format(w)).allergens
    ]
    assert missed == []


def test_an_allergy_outside_the_vocabulary_is_kept_in_english() -> None:
    assert extract_constraints("mujhe machhli se allergy hai").custom == {"fish"}


@pytest.mark.parametrize(
    ("text", "total", "eta"),
    [
        ("300 ke andar", 300, None),
        ("dosa ₹300 tak", 300, None),
        ("300 rupaye se kam", 300, None),
        ("1,000 se kam", 1000, None),
        ("1.5k ke andar", 1500, None),
        ("teen sau ke andar", 300, None),
        ("do hazaar tak", 2000, None),
        ("30 minute mein", None, 30),
        ("30 minute ke andar", None, 30),
        ("aadhe ghante mein", None, 30),
        ("ek ghante mein", None, 60),
        ("300 ke andar, 30 min mein", 300, 30),
    ],
)
def test_money_and_time(text: str, total: int | None, eta: int | None) -> None:
    c = extract_constraints(text)
    assert (c.max_total, c.max_eta_min) == (total, eta)


@pytest.mark.parametrize(
    ("text", "spice"),
    [
        ("kuch teekha", (3, None)),
        ("tikha khana", (3, None)),
        ("kam mirch", (None, 2)),
        ("teekha nahi chahiye", (None, 2)),
        ("zyada teekha mat karna", (None, 2)),
        ("mirch kam", (None, 2)),
    ],
)
def test_spice(text: str, spice: tuple[int | None, int | None]) -> None:
    c = extract_constraints(text)
    assert (c.spice_min, c.spice_max) == spice


def test_diet() -> None:
    assert extract_constraints("main shakahari hoon").diet == "veg"
    assert extract_constraints("mansahari khana").diet is None


@pytest.mark.parametrize(
    ("reply", "kind"),
    [
        ("haan", "yes"),
        ("haan ji", "yes"),
        ("ji haan", "yes"),
        ("haan kar do", "yes"),
        ("Theek hai!", "yes"),
        ("haan, order kar do", "yes"),
        ("nahi", "no"),
        ("nahi chahiye", "no"),
        ("rehne do", "no"),
        ("mat karo", "no"),
        ("order mat karo", "no"),
        # "do" is also "two": never consent on its own after haan
        ("haan do kar do", "other"),
        ("haan do", "other"),
        ("do kar do", "other"),
        ("haan par ek coke bhi", "other"),
        ("haan lekin teekha nahi", "other"),
        ("theek hai do kar do", "other"),
        ("kar do do", "other"),
        ("theek nahi hai", "other"),
        ("haan mat karo", "other"),
    ],
)
def test_consent_is_strict(reply: str, kind: str) -> None:
    assert classify_reply(reply) == kind


@pytest.mark.parametrize(
    ("text", "new"),
    [
        ("mujhe masala dosa chahiye", True),
        ("mujhe kuch teekha khila do", True),
        ("mujhe do chahiye", False),
        ("mujhe yeh chahiye", False),
        ("mujhe ek coke bhi chahiye", False),
        ("do kar do", False),
        ("dosa hata do", False),
    ],
)
def test_new_order_or_edit(text: str, new: bool) -> None:
    assert starts_new_order(text) is new


def test_vagueness_and_edits() -> None:
    assert is_vague("kuch accha khila do", VOCAB)
    assert is_vague("mujhe kuch chahiye", VOCAB)
    assert not is_vague("kuch teekha chahiye", VOCAB)
    assert not is_vague("kuch meetha", VOCAB)
    assert not is_vague("nashta", VOCAB)
    assert is_vague_edit("badal do", VOCAB)
    assert is_vague_edit("kuch aur", VOCAB)
    assert not is_vague_edit("do kar do", VOCAB)
    assert wants_to_add("ek aur")
    assert wants_usual("hamesha wala")


def test_cart_wording() -> None:
    assert is_cart_only("cart mein daal do")
    assert is_cart_only("isko cart me rakh do")
    assert asks_to_cart("ek dosa cart mein daal do")
    assert not is_cart_only("ek dosa cart mein daal do")


@pytest.mark.parametrize(
    ("reply", "pick"),
    [
        ("pehla", 1),
        ("doosra wala", 2),
        ("teesra", 3),
        ("do", 2),
        ("ek number", 1),
        ("haan", "ask"),
        ("kuch dusra", None),
        ("dosa do", None),
    ],
)
def test_picking_a_past_order(reply: str, pick: int | str | None) -> None:
    options = [{"restaurant_name": f"{n} Point"} for n in ("Chaat", "Spice", "Curry")]
    assert pick_option(reply, options) == pick


@pytest.mark.parametrize(
    "text",
    [
        "Something spicy under ₹300 that arrives in 30 minutes, no peanuts",
        "I want two main courses for me and my friend",
        "Make it two, not spicy",
        "order from Spice House 7, whatever they recommend",
        "do you have a main dish?",
    ],
)
def test_english_is_untouched(text: str) -> None:
    assert normalize(text) == text


def test_normalize_is_stable() -> None:
    for text in ("peanut mat daalna", "mujhe teen sau ke andar dosa chahiye", "bina dahi ke"):
        once = normalize(text)
        assert normalize(once) == once


def test_hindi_script() -> None:
    assert has_hindi_script("मूंगफली नहीं") and not has_hindi_script("mungfali nahi ₹300")

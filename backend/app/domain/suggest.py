"""What to suggest for the time of day and the weather. Pure rules, no I/O.

Dishes the model has tagged (services/dish_tags.py) are picked by their tags. The lists here
fill in when too few tagged dishes fit, for example before tagging has run.

Dish names are base names from the catalogue ("Pav Bhaji", not "Pav Bhaji (Large)"). A test
checks that each one exists in the dataset.
"""

import re
from collections.abc import Sequence
from datetime import datetime
from typing import Literal

from app.domain.hours import IST

Slot = Literal["breakfast", "lunch", "snack", "dinner", "late_night"]
Weather = Literal["rain", "hot", "cold", "normal"]

WEATHER_TAGS: tuple[str, ...] = ("rain", "hot", "cold")  # "normal" needs no tag

HOT_C = 32.0
COLD_C = 15.0

BY_SLOT: dict[Slot, tuple[str, ...]] = {
    "breakfast": ("Idli Sambar", "Masala Dosa", "Rava Upma", "Medu Vada", "Aloo Paratha"),
    "lunch": (
        "Veg Thali",
        "Hyderabadi Chicken Biryani",
        "Chole Bhature",
        "Lemon Rice",
        "Veg Dum Biryani",
        "Jeera Rice",
    ),
    "snack": ("Pani Puri", "Bhel Puri", "Vada Pav", "Sprouts Chaat", "Dabeli", "Medu Vada"),
    "dinner": (
        "Paneer Butter Masala",
        "Butter Chicken",
        "Dal Makhani",
        "Veg Dum Biryani",
        "Veg Hakka Noodles",
        "Millet Khichdi",
        "Jeera Rice",
    ),
    "late_night": (
        "Chicken Kathi Roll",
        "Veg Hakka Noodles",
        "Egg Fried Rice",
        "Schezwan Fried Rice",
        "Gulab Jamun",
        "Bhel Puri",
    ),
}

# Shown before the slot's own dishes. A pair that is not listed adds nothing.
BY_WEATHER: dict[tuple[Weather, Slot], tuple[str, ...]] = {
    ("rain", "breakfast"): ("Medu Vada", "Aloo Paratha"),
    ("rain", "lunch"): ("Chole Bhature", "Pav Bhaji"),
    ("rain", "snack"): ("Pav Bhaji", "Vada Pav", "Veg Manchurian"),
    ("rain", "dinner"): ("Pav Bhaji", "Millet Khichdi", "Veg Manchurian"),
    ("rain", "late_night"): ("Veg Manchurian", "Pav Bhaji"),
    ("hot", "lunch"): ("Quinoa Salad", "Lemon Rice", "Fruit Custard"),
    ("hot", "snack"): ("Fruit Custard", "Sprouts Chaat", "Rasmalai"),
    ("hot", "dinner"): ("Paneer Tikka Salad", "Lemon Rice", "Fruit Custard"),
    ("hot", "late_night"): ("Fruit Custard", "Rasmalai"),
    ("cold", "breakfast"): ("Aloo Paratha",),
    ("cold", "lunch"): ("Chole Bhature", "Rogan Josh"),
    ("cold", "snack"): ("Pav Bhaji", "Gulab Jamun"),
    ("cold", "dinner"): ("Dal Makhani", "Rogan Josh", "Millet Khichdi"),
    ("cold", "late_night"): ("Gulab Jamun",),
}

_GREETING: dict[Slot, str] = {
    "breakfast": "Good morning",
    "lunch": "Lunch time",
    "snack": "Snack time",
    "dinner": "Good evening",
    "late_night": "Up late",
}


def slot_at(at: datetime) -> Slot:
    """The meal for a moment, in India time."""
    hour = at.astimezone(IST).hour
    if 5 <= hour < 11:
        return "breakfast"
    if 11 <= hour < 16:
        return "lunch"
    if 16 <= hour < 19:
        return "snack"
    if 19 <= hour < 23:
        return "dinner"
    return "late_night"


def weather_kind(wmo_code: int, temperature_c: float) -> Weather:
    """WMO weather codes: 51-67 drizzle and rain, 80-82 showers, 95-99 thunderstorms."""
    if 51 <= wmo_code <= 67 or 80 <= wmo_code <= 82 or 95 <= wmo_code <= 99:
        return "rain"
    if temperature_c >= HOT_C:
        return "hot"
    if temperature_c <= COLD_C:
        return "cold"
    return "normal"


def dish_names(slot: Slot, weather: Weather) -> list[str]:
    """Base dish names, best fit first, without repeats."""
    return list(dict.fromkeys(BY_WEATHER.get((weather, slot), ()) + BY_SLOT[slot]))


def weather_fit(tags: Sequence[str], weather: Weather) -> int:
    """Lower is better: suits this weather, suits any weather, suits some other weather."""
    if weather == "normal" or weather in tags:
        return 0
    return 2 if tags else 1


def base_name(name: str) -> str:
    """'Pav Bhaji (Large)' -> 'Pav Bhaji'."""
    return re.sub(r"\s*\([^)]*\)\s*$", "", name)


def headline(slot: Slot, weather: Weather, city: str) -> str:
    now = {
        "rain": f"It's raining in {city}.",
        "hot": f"It's hot in {city}.",
        "cold": f"It's cold in {city}.",
        "normal": "",
    }[weather]
    return f"{_GREETING[slot]}! {now}".strip()

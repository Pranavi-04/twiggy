"""Delivery ETA and fee. Shared with the eval checker so agent and grader agree on numbers.

ETA minutes = prep minutes + travel minutes
travel      = ceil(haversine km x ROAD_FACTOR / SPEED_KMPH x 60) + HANDOVER_MIN
"""

import math

from app.domain.geo import haversine_km

ROAD_FACTOR = 1.3
SPEED_KMPH = 20.0
HANDOVER_MIN = 5

# (max km, fee in paise). Free delivery by default: "under ₹300" then means the same thing to
# the user, the agent and the grader (total == subtotal). Set a non-zero band to charge.
FEE_BANDS_PAISE: tuple[tuple[float, int], ...] = ((math.inf, 0),)


def travel_minutes(distance_km: float) -> int:
    return math.ceil(distance_km * ROAD_FACTOR / SPEED_KMPH * 60) + HANDOVER_MIN


def distance_km(from_lat: float, from_lng: float, to_lat: float, to_lng: float) -> float:
    return haversine_km(from_lat, from_lng, to_lat, to_lng)


def eta_minutes(prep_minutes: int, distance: float) -> int:
    return prep_minutes + travel_minutes(distance)


def delivery_fee_paise(distance: float) -> int:
    for max_km, fee in FEE_BANDS_PAISE:
        if distance <= max_km:
            return fee
    return FEE_BANDS_PAISE[-1][1]

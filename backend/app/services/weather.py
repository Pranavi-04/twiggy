"""Current weather per city, from Open-Meteo (no key). Optional: any failure means "normal".

Only a supported city's centre is ever sent, never a user's address or coordinates.
"""

import logging
import time

import httpx2

from app.config import get_settings
from app.domain.geo import CITY_CENTRES
from app.domain.suggest import Weather, weather_kind

log = logging.getLogger("twiggy.weather")

URL = "https://api.open-meteo.com/v1/forecast"
TTL_S = 30 * 60.0
RETRY_S = 5 * 60.0  # after a failure, so an outage does not slow every request
TIMEOUT_S = 2.0

_cache: dict[str, tuple[float, Weather]] = {}  # city -> (good until, weather)


async def _fetch(lat: float, lng: float) -> Weather:
    async with httpx2.AsyncClient(timeout=TIMEOUT_S) as http:
        r = await http.get(
            URL,
            params={"latitude": lat, "longitude": lng, "current": "temperature_2m,weather_code"},
        )
        r.raise_for_status()
        now = r.json()["current"]
        return weather_kind(int(now["weather_code"]), float(now["temperature_2m"]))


async def current(city: str) -> Weather:
    centre = CITY_CENTRES.get(city)
    if not get_settings().weather_enabled or centre is None:
        return "normal"
    hit = _cache.get(city)
    if hit and time.monotonic() < hit[0]:
        return hit[1]
    try:
        kind, ttl = await _fetch(*centre), TTL_S
    except (httpx2.HTTPError, KeyError, TypeError, ValueError) as exc:
        log.warning("weather unavailable for %s: %s", city, type(exc).__name__)
        kind, ttl = "normal", RETRY_S
    _cache[city] = (time.monotonic() + ttl, kind)
    return kind

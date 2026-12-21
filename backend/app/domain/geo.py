"""Cities, a small locality table and distance. No external geocoder.

Coordinates are approximate locality centres; they only need to be close enough for an ETA.
"""

import math
import re

CITY_CENTRES: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}

CITY_ALIASES = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "bombay": "Mumbai",
    "mumbai": "Mumbai",
    "delhi": "Delhi",
    "new delhi": "Delhi",
    "hyderabad": "Hyderabad",
    "secunderabad": "Hyderabad",
    "chennai": "Chennai",
    "madras": "Chennai",
    "pune": "Pune",
    "poona": "Pune",
}

LOCALITIES: dict[str, dict[str, tuple[float, float]]] = {
    "Bengaluru": {
        "Koramangala": (12.9352, 77.6245),
        "Indiranagar": (12.9784, 77.6408),
        "Whitefield": (12.9698, 77.7500),
        "HSR Layout": (12.9116, 77.6474),
        "Jayanagar": (12.9308, 77.5838),
        "Hebbal": (13.0358, 77.5970),
    },
    "Mumbai": {
        "Andheri": (19.1136, 72.8697),
        "Bandra": (19.0596, 72.8295),
        "Powai": (19.1176, 72.9060),
        "Colaba": (18.9067, 72.8147),
        "Lower Parel": (18.9953, 72.8302),
        "Thane": (19.2183, 72.9781),
    },
    "Delhi": {
        "Connaught Place": (28.6315, 77.2167),
        "Saket": (28.5245, 77.2066),
        "Dwarka": (28.5921, 77.0460),
        "Karol Bagh": (28.6519, 77.1909),
        "Hauz Khas": (28.5494, 77.2001),
        "Lajpat Nagar": (28.5677, 77.2433),
    },
    "Hyderabad": {
        "Banjara Hills": (17.4156, 78.4347),
        "Jubilee Hills": (17.4325, 78.4073),
        "Gachibowli": (17.4401, 78.3489),
        "HITEC City": (17.4435, 78.3772),
        "Secunderabad": (17.4399, 78.4983),
        "Kukatpally": (17.4849, 78.4138),
    },
    "Chennai": {
        "T Nagar": (13.0418, 80.2341),
        "Adyar": (13.0012, 80.2565),
        "Anna Nagar": (13.0850, 80.2101),
        "Velachery": (12.9815, 80.2180),
        "Mylapore": (13.0368, 80.2676),
        "Guindy": (13.0067, 80.2206),
    },
    "Pune": {
        "Koregaon Park": (18.5362, 73.8930),
        "Kothrud": (18.5074, 73.8077),
        "Hinjewadi": (18.5913, 73.7389),
        "Viman Nagar": (18.5679, 73.9143),
        "Baner": (18.5590, 73.7868),
        "Shivajinagar": (18.5308, 73.8475),
    },
}


def normalize_city(value: str) -> str | None:
    return CITY_ALIASES.get(re.sub(r"\s+", " ", value.strip().lower()))


def locate(city: str, locality: str | None = None, address: str = "") -> tuple[float, float, str]:
    """(lat, lng, locality used). Locality wins, then a locality named in the address, then
    the city centre. Returns "" as the locality when the city centre is used."""
    places = LOCALITIES[city]
    by_lower = {name.lower(): name for name in places}
    if locality and (name := by_lower.get(locality.strip().lower())):
        return (*places[name], name)
    text = address.lower()
    for lower, name in by_lower.items():
        if re.search(rf"\b{re.escape(lower)}\b", text):
            return (*places[name], name)
    return (*CITY_CENTRES[city], "")


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))

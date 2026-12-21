"""Opening hours like "10:00-23:00" or "18:00-02:00" (crosses midnight), in Asia/Kolkata time."""

from datetime import datetime, time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def parse_open_hours(value: str) -> tuple[time, time]:
    try:
        start, end = value.split("-")
        opens, closes = time.fromisoformat(start.strip()), time.fromisoformat(end.strip())
    except ValueError as exc:
        raise ValueError(f"bad open_hours {value!r}") from exc
    if opens == closes:
        raise ValueError(f"empty open_hours {value!r}")
    return opens, closes


def is_within_hours(opens: time, closes: time, at: datetime) -> bool:
    now = at.astimezone(IST).time()
    if opens < closes:
        return opens <= now < closes
    return now >= opens or now < closes  # window crosses midnight

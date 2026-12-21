"""In-process sliding-window rate limits. Enough for one instance; swap for Redis to scale out."""

import time
from collections import defaultdict, deque

from fastapi import Request

from app.config import get_settings
from app.errors import AppError


class RateLimiter:
    def __init__(self, name: str, limit: int, window_s: float = 60.0) -> None:
        self.name, self.limit, self.window_s = name, limit, window_s
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        now = time.monotonic()
        hits = self._hits[key]
        while hits and now - hits[0] >= self.window_s:
            hits.popleft()
        if len(hits) >= self.limit:
            retry = max(1, int(self.window_s - (now - hits[0])) + 1)
            raise AppError(
                "RATE_LIMITED",
                f"Too many {self.name} requests. Try again in {retry} seconds.",
                status=429,
                headers={"Retry-After": str(retry)},
            )
        hits.append(now)

    def reset(self) -> None:
        self._hits.clear()


def client_ip(request: Request) -> str:
    if get_settings().trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


_s = get_settings()
login_limiter = RateLimiter("login", _s.login_rate_limit_per_minute)
signup_limiter = RateLimiter("signup", _s.signup_rate_limit_per_minute)
eval_limiter = RateLimiter("eval token", _s.eval_rate_limit_per_minute)
ALL_LIMITERS = (login_limiter, signup_limiter, eval_limiter)

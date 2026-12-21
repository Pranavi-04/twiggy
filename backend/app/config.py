from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")

    database_url: str = "postgresql+asyncpg://twiggy:twiggy@localhost:55432/twiggy"
    test_database_url: str = "postgresql+asyncpg://twiggy:twiggy@localhost:55432/twiggy_test"
    dataset_dir: Path = BACKEND_DIR / "data" / "twiggy_genie_v1"
    reports_dir: Path = BACKEND_DIR / "data" / "reports"

    # Token lifetimes in days. MCP tokens are long-lived but revocable from the profile.
    web_token_days: int = 30
    mcp_token_days: int = 365
    eval_token_days: int = 7

    # The graders' contract endpoint. Must stay enabled in the graded deploy.
    eval_endpoint_enabled: bool = True
    eval_rate_limit_per_minute: int = 60
    login_rate_limit_per_minute: int = 10
    signup_rate_limit_per_minute: int = 20
    # Orders
    preview_ttl_seconds: int = 300  # a confirmation id lives 5 minutes
    # Opening hours are informational unless enforced; the dataset's is_open flag always is.
    # Enforcing hours would close 108 of 120 restaurants whenever tests run after 23:00 IST.
    enforce_open_hours: bool = False

    # Order simulator. SIM_SPEED=60 turns a 40-minute order into 40 seconds.
    simulator_enabled: bool = True
    sim_speed: float = 60.0
    simulator_interval_seconds: float = 2.0

    # Admin endpoints (toggle a restaurant open/closed for tests). Disabled when empty.
    admin_token: str = ""

    # Public URL of this service, as clients reach it. The MCP server advertises
    # {public_base_url}/mcp as its resource and accepts that host (plus localhost) in Host headers.
    public_base_url: str = "http://localhost:8010"
    # Extra Host header values to accept on /mcp, e.g. "twiggy.example.com" behind a proxy.
    mcp_allowed_hosts: list[str] = []

    # Trust X-Forwarded-For for the client IP (set true behind Render/Fly/Railway proxies).
    trust_proxy_headers: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()

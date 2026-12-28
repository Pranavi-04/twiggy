from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")

    database_url: str = "postgresql+asyncpg://twiggy:twiggy@localhost:55432/twiggy"
    test_database_url: str = "postgresql+asyncpg://twiggy:twiggy@localhost:55432/twiggy_test"
    dataset_dir: Path = BACKEND_DIR / "data" / "twiggy_genie_v1"
    # The built web app (web/dist). The Docker image copies it to /app/web_dist.
    web_dist_dir: Path = BACKEND_DIR.parent / "web" / "dist"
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
    # How long "replace your cart?" stays answerable: replace_cart=true after the refusal.
    cart_replace_ttl_seconds: int = 600
    group_ttl_minutes: int = 120  # how long friends can join and the host can order
    group_max_members: int = 20
    # Opening hours are informational unless enforced; the dataset's is_open flag always is.
    # Enforcing hours would close 108 of 120 restaurants whenever tests run after 23:00 IST.
    enforce_open_hours: bool = False

    # Order simulator. SIM_SPEED=60 turns a 40-minute order into 40 seconds.
    simulator_enabled: bool = True
    sim_speed: float = 60.0
    simulator_interval_seconds: float = 2.0

    # Live order tracking (GET /api/orders/{id}/events). One LISTEN connection per process
    # wakes the streams; they also re-read order_events every poll interval, so they keep
    # working (more slowly) if the listener is down or disabled.
    live_events_enabled: bool = True
    order_events_poll_seconds: float = 10.0

    # Weather for the suggestions on the empty chat (Open-Meteo, no key). Sends only the city
    # centre. When off or unreachable, suggestions follow the time of day alone.
    weather_enabled: bool = True
    # The model labels each new dish once with the meals and weather it suits. When off, or
    # without a model, suggestions use the hand-written lists in domain/suggest.py.
    dish_tagging_enabled: bool = True
    dish_tagging_interval_seconds: float = 60.0  # how often to look for new dishes

    # Admin endpoints (toggle a restaurant open/closed for tests). Disabled when empty.
    admin_token: str = ""

    # Public URL of this service, as clients reach it. The MCP server advertises
    # {public_base_url}/mcp as its resource and accepts that host (plus localhost) in Host headers.
    public_base_url: str = "http://localhost:8010"
    # Extra Host header values to accept on /mcp, e.g. "twiggy.example.com" behind a proxy.
    mcp_allowed_hosts: list[str] = []

    # Genie, the ordering agent. Any LiteLLM model name works. Gemini's key is read from
    # GEMINI_API_KEY here and passed to LiteLLM explicitly; other providers use their usual
    # env vars (GROQ_API_KEY, OPENAI_API_KEY, ...).
    genie_enabled: bool = True
    genie_model: str = "gemini/gemini-3.5-flash-lite"
    # Tried in order when the main model is overloaded or failing (429/5xx, timeouts).
    genie_fallback_models: list[str] = [
        "gemini/gemini-flash-lite-latest",
        "gemini/gemini-3.1-flash-lite",
    ]
    genie_llm_retries: int = 2  # per model, with backoff, for 429/503-style errors
    gemini_api_key: str = ""
    # Optional backup, used for a model whose quota on the first key has run out. Gemini counts
    # quota per Google Cloud project, so a second key of the same project adds nothing.
    gemini_api_key_second: str = ""
    genie_max_tool_rounds: int = 8  # model -> tools round trips per user message
    # Calls normally take 1-3 s. One that is still silent after this goes to the next model.
    genie_llm_timeout_seconds: float = 20.0
    # Sampling temperature. Gemini 3 models loop and reason worse below 1.0 (LiteLLM warns and
    # Google recommends the default 1.0), so they get their own setting.
    genie_temperature: float = 0.0
    genie_gemini3_temperature: float = 1.0
    # "postgres" keeps chats across restarts; "memory" for local runs without psycopg.
    genie_checkpointer: Literal["postgres", "memory"] = "postgres"
    # USD per million tokens (prompt, completion), for the agent_runs cost column.
    genie_prices_per_mtok: dict[str, tuple[float, float]] = {
        "gemini/gemini-2.5-flash": (0.30, 2.50),
        "gemini/gemini-2.5-flash-lite": (0.10, 0.40),
        "groq/llama-3.3-70b-versatile": (0.59, 0.79),
        "openai/gpt-4.1-mini": (0.40, 1.60),
    }

    # Trust X-Forwarded-For for the client IP (set true behind Render/Fly/Railway proxies).
    trust_proxy_headers: bool = False
    # "json" in deploys (one JSON object per line, with a request id); "text" locally.
    log_format: Literal["json", "text"] = "text"
    log_level: str = "INFO"

    @field_validator("public_base_url")
    @classmethod
    def _full_base_url(cls, v: str) -> str:
        # A bare host (as copied from a host's dashboard) means https; no trailing slash.
        v = v.strip().rstrip("/")
        if "://" not in v:
            v = ("http://" if v.startswith(("localhost", "127.0.0.1")) else "https://") + v
        return v

    @field_validator("database_url", "test_database_url")
    @classmethod
    def _asyncpg_driver(cls, v: str) -> str:
        # Hosts such as Railway hand out postgres:// or postgresql:// URLs.
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                return "postgresql+asyncpg://" + v[len(prefix) :]
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()

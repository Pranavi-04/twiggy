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


@lru_cache
def get_settings() -> Settings:
    return Settings()

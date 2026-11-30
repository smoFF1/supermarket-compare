from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "postgresql+psycopg://supermarket:supermarket@localhost:5432/supermarket"
    raw_dir: Path = PROJECT_ROOT / "raw"
    data_dir: Path = PROJECT_ROOT / "data"
    use_price_deltas: bool = False

    llm_provider: str = ""
    llm_model: str = ""
    llm_api_key: str = ""

    @property
    def psycopg_dsn(self) -> str:
        return self.database_url.replace("postgresql+psycopg://", "postgresql://", 1)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url

PROJECT_ROOT = Path(__file__).resolve().parent.parent
APP_VERSION = "0.3.0"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    postgres_user: str = "supermarket"
    postgres_password: str = "supermarket"
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "supermarket"
    database_url: str = ""

    raw_dir: Path = PROJECT_ROOT / "raw"
    data_dir: Path = PROJECT_ROOT / "data"
    use_price_deltas: bool = False
    image_fetch_enabled: bool = False

    # M3 generic OpenAI-compatible LLM classifier configuration
    # Strictly configured via .env; never hardcode model names or API keys in code.
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_batch_size: int = 50
    llm_rpm_limit: int = 10
    llm_enrichment_version: int = Field(
        default=1,
        validation_alias=AliasChoices("LLM_ENRICHMENT_VERSION", "ENRICHMENT_VERSION"),
    )
    llm_confidence_threshold: float = 0.75
    llm_reasoning_effort: str = ""
    llm_auto_classify_in_worker: bool = False

    @model_validator(mode="after")
    def _build_database_url(self) -> Settings:
        if not self.database_url.strip():
            self.database_url = URL.create(
                drivername="postgresql+psycopg",
                username=self.postgres_user,
                password=self.postgres_password,
                host=self.postgres_host,
                port=self.postgres_port,
                database=self.postgres_db,
            ).render_as_string(hide_password=False)
        return self

    @property
    def psycopg_dsn(self) -> str:
        parsed = make_url(self.database_url)
        if parsed.drivername.startswith("postgresql+"):
            parsed = parsed.set(drivername="postgresql")
        return parsed.render_as_string(hide_password=False)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

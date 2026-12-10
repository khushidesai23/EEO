"""Typed application settings loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url


class Settings(BaseSettings):
    """Runtime configuration. Local identity is explicitly development-only."""

    model_config = SettingsConfigDict(env_prefix="EEO_", env_file=".env", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    database_url: SecretStr = Field(
        default=SecretStr("postgresql+asyncpg://eeo:eeo_local_only@localhost:5432/eeo")
    )
    local_dev_auth_enabled: bool = False

    @property
    def sqlalchemy_database_url(self) -> URL:
        """Parse the configured database URL without exposing its password."""
        return make_url(self.database_url.get_secret_value())


@lru_cache
def get_settings() -> Settings:
    """Return the process settings singleton."""
    return Settings()

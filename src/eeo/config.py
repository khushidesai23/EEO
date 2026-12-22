"""Runtime settings shared by the API and migrations."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="EEO_", env_file=".env", extra="ignore")

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://eeo:eeo_local_only@localhost:5432/eeo"
    )
    github_webhook_secret: SecretStr | None = None
    github_app_id: str | None = None
    github_app_slug: str | None = None
    github_app_private_key: SecretStr | None = None
    allow_local_auth: bool = False
    local_auth_token: SecretStr | None = None
    local_auth_user_id: str = "local-dev"
    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_jwks_url: str | None = None
    preview_image_prefixes: tuple[str, ...] = ()
    metrics_token: SecretStr | None = None
    capacity_cpu_millis: int = Field(default=8000, ge=1)
    capacity_memory_mib: int = Field(default=16384, ge=1)
    capacity_storage_gib: int = Field(default=64, ge=1)
    capacity_environments: int = Field(default=8, ge=1)

    @property
    def sqlalchemy_database_url(self) -> URL:
        return make_url(self.database_url.get_secret_value())


@lru_cache
def get_settings() -> Settings:
    return Settings()

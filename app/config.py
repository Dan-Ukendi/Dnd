"""Settings, read from the environment and `.env` once: always go through `get_settings()`."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

WA_DEFAULT_BASE_URL = "https://www.worldanvil.com/api/external/boromir"
WA_TIMELINE_TITLE = "Chronologie de Valhar Molaris"
WA_HISTORY_EDIT_URL = "https://www.worldanvil.com/world/timeline/history/{history_id}/edit"


def normalize_database_url(url: str) -> str:
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str
    database_url_unpooled: str | None = None
    secret_key: SecretStr = Field(min_length=32)
    wa_application_key: SecretStr = SecretStr("")
    wa_auth_token: SecretStr = SecretStr("")
    wa_world_id: str = ""
    wa_timeline_id: str = ""
    app_env: Literal["production", "development", "test"] = "production"
    wa_base_url: str = WA_DEFAULT_BASE_URL
    wa_user_agent: str = "Campaign Companion (self-hosted, 1.0.0)"
    session_max_age_seconds: int = 60 * 60 * 24 * 14
    invitation_ttl_hours: int = 72
    player_initial_password: SecretStr = SecretStr("0000")
    passwordless_login: bool = False
    gemini_api_key: SecretStr = SecretStr("")
    gemini_image_model: str = "gemini-3-pro-image"
    scene_image_size: str = "2K"
    scene_aspect_ratio: str = "16:9"
    scene_image_price: float = 0.134
    # Token icons of the battle board (`services/battle/battle_icons.py`): their own model and size.
    # The price, in dollars, is only what the buttons say.
    token_icon_model: str = "gemini-3.1-flash-image"  # noqa: S105
    token_icon_size: str = "1K"  # noqa: S105
    token_icon_price: float = 0.067

    @field_validator("database_url", "database_url_unpooled")
    @classmethod
    def _normalize_url(cls, value: str | None) -> str | None:
        return normalize_database_url(value) if value else value

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def migration_database_url(self) -> str:
        return self.database_url_unpooled or self.database_url

    def is_configured(self) -> bool:
        """True when a Gemini API key is set (Scene Images)."""
        return bool(self.gemini_api_key.get_secret_value().strip())

    @property
    def world_anvil_configured(self) -> bool:
        return bool(
            self.wa_application_key.get_secret_value()
            and self.wa_auth_token.get_secret_value()
            and self.wa_world_id
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]

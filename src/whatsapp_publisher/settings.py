"""Settings read from environment variables; see .env.example."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from whatsapp_publisher.errors import ConfigError

DEFAULT_LOG_LEVEL = "INFO"
LOG_LEVELS = ("DEBUG", DEFAULT_LOG_LEVEL, "WARNING", "ERROR")


@dataclass(frozen=True)
class Settings:
    waha_url: str
    api_key: str = field(repr=False)
    session: str
    db_path: Path
    log_level: str = DEFAULT_LOG_LEVEL

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        def required(key: str) -> str:
            value = env.get(key, "").strip()
            if not value:
                raise ConfigError(f"{key} is not set, see .env.example")
            return value

        url = required("WAHA_URL").rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise ConfigError("WAHA_URL must start with http:// or https://")
        log_level = env.get("LOG_LEVEL", DEFAULT_LOG_LEVEL).upper()
        if log_level not in LOG_LEVELS:
            raise ConfigError(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}")
        return cls(url, required("WAHA_API_KEY"), required("WAHA_SESSION"), Path(required("DB_PATH")), log_level)

    @property
    def ws_url(self) -> str:
        return "ws" + self.waha_url.removeprefix("http")

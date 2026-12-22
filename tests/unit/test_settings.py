from pathlib import Path

import pytest

from whatsapp_publisher.errors import ConfigError
from whatsapp_publisher.settings import Settings

ENV = {"WAHA_URL": "http://localhost:3001/", "WAHA_API_KEY": "k", "WAHA_SESSION": "s", "DB_PATH": "a.sqlite3"}


def test_from_env() -> None:
    settings = Settings.from_env(ENV)
    assert settings == Settings("http://localhost:3001", "k", "s", Path("a.sqlite3"), "INFO")
    assert "'k'" not in repr(settings)


@pytest.mark.parametrize("key", list(ENV))
def test_missing_value_is_named(key: str) -> None:
    with pytest.raises(ConfigError, match=key):
        Settings.from_env({**ENV, key: ""})


@pytest.mark.parametrize("change", [{"WAHA_URL": "localhost:3001"}, {"LOG_LEVEL": "LOUD"}])
def test_invalid_value(change: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        Settings.from_env({**ENV, **change})

"""Fixtures shared by the unit and integration tests."""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from whatsapp_publisher.constants import ENV_STATISTICS_API_KEY, ENV_STATISTICS_API_URL
from whatsapp_publisher.store import StatusStore


@pytest.fixture
def store(tmp_path: Path) -> Iterator[StatusStore]:
    with StatusStore(tmp_path / "store.sqlite3") as opened:
        yield opened


@pytest.fixture
def set_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[str], Path]:
    """Return a function that configures the CLI for a WAHA URL and returns the database path."""

    def apply(waha_url: str) -> Path:
        db_path = tmp_path / "cli.sqlite3"
        values = {"WAHA_URL": waha_url, "WAHA_API_KEY": "k", "WAHA_SESSION": "test", "DB_PATH": str(db_path)}
        for key in (ENV_STATISTICS_API_URL, ENV_STATISTICS_API_KEY):
            monkeypatch.delenv(key, raising=False)  # never submit to a real API
        for key, value in values.items():
            monkeypatch.setenv(key, value)
        return db_path

    return apply

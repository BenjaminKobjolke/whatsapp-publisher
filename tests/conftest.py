"""Fixtures shared by the unit and integration tests."""

from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from publisher_library import shrink_video

from whatsapp_publisher.constants import ENV_STATISTICS_API_KEY, ENV_STATISTICS_API_URL, ENV_STATISTICS_SERIES
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.waha_client import WahaClient


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "store.sqlite3"


@pytest.fixture
def store(db_path: Path) -> Iterator[StatusStore]:
    with StatusStore(db_path) as opened:
        yield opened


@pytest.fixture
def client() -> MagicMock:
    """Return a WAHA client that posts nothing and answers with an ID made of the file name."""
    mock = MagicMock(spec=WahaClient)
    mock.post_media.side_effect = lambda path, **_: f"ID-{path.name}"
    return mock


@pytest.fixture
def set_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[str], Path]:
    """Return a function that configures the CLI for a WAHA URL and returns the database path."""

    def apply(waha_url: str) -> Path:
        db_path = tmp_path / "cli.sqlite3"
        values = {"WAHA_URL": waha_url, "WAHA_API_KEY": "k", "WAHA_SESSION": "test", "DB_PATH": str(db_path)}
        for key in (ENV_STATISTICS_API_URL, ENV_STATISTICS_API_KEY, ENV_STATISTICS_SERIES):
            monkeypatch.delenv(key, raising=False)  # never submit to a real API
        for key, value in values.items():
            monkeypatch.setenv(key, value)
        return db_path

    return apply


@pytest.fixture
def images(tmp_path: Path) -> Path:
    folder = tmp_path / "images"
    folder.mkdir()
    return folder


@pytest.fixture
def shrink(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Limit files to 5 bytes and replace the conversion by one that writes "tiny"."""
    mock = MagicMock(spec=shrink_video, side_effect=lambda _source, target, **_: target.write_bytes(b"tiny"))
    monkeypatch.setattr("whatsapp_publisher.publisher.MAX_FILE_BYTES", 5)
    monkeypatch.setattr("whatsapp_publisher.publisher.is_available", lambda: True)
    monkeypatch.setattr("whatsapp_publisher.publisher.shrink_video", mock)
    return mock

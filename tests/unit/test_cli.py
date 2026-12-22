import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.helpers import make_images, make_post
from whatsapp_publisher.cli import main
from whatsapp_publisher.collector import Collector
from whatsapp_publisher.errors import WahaError
from whatsapp_publisher.models import SyncResult
from whatsapp_publisher.store import StatusStore


@pytest.fixture(autouse=True)
def env(set_env: Callable[[str], Path]) -> Path:
    return set_env("http://waha.test")


def test_import_has_no_side_effects() -> None:
    result = subprocess.run(
        [sys.executable, "-c", "import whatsapp_publisher.cli"], capture_output=True, timeout=30, check=True
    )
    assert result.stdout + result.stderr == b""


@pytest.mark.parametrize("argv", [[], ["nope"], ["publish"]])
def test_invalid_arguments_exit_2(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as error:
        main(argv)
    assert error.value.code == 2


def test_dry_run_lists_without_posting(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    images = tmp_path / "images"
    images.mkdir()
    make_images(images, "2.jpg", "1.jpg")
    with patch("whatsapp_publisher.waha_client.WahaClient.post_image") as post_image:
        assert main(["publish", str(images), "--dry-run"]) == 0
    post_image.assert_not_called()
    assert [line.split()[-1] for line in capsys.readouterr().out.splitlines()] == ["1.jpg", "2.jpg"]


def test_stats_output(env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with StatusStore(env) as store:
        store.add_post(make_post())
    assert main(["stats"]) == 0
    assert "01.jpg" in capsys.readouterr().out


def test_missing_config_exits_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WAHA_API_KEY")
    assert main(["stats"]) == 1


def test_unusable_database_exits_1(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DB_PATH", str(tmp_path))
    assert main(["stats"]) == 1


@pytest.mark.parametrize(("outcome", "code"), [(SyncResult(1, 0, 3), 0), (SyncResult(1, 1, 3), 1), (WahaError("x"), 1)])
def test_sync_exit_code(outcome: object, code: int) -> None:
    with patch.object(Collector, "sync_views", side_effect=[outcome]):
        assert main(["sync"]) == code


def test_ctrl_c_ends_listen_cleanly_and_closes_the_store() -> None:
    with (
        patch.object(Collector, "listen", side_effect=KeyboardInterrupt),
        patch.object(StatusStore, "__exit__", autospec=True, side_effect=StatusStore.__exit__) as closed,
    ):
        assert main(["listen"]) == 0
    closed.assert_called_once()

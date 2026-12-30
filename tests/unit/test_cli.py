import hashlib
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from publisher_library import format_local_time

from tests.helpers import make_files, make_post, statistics_api
from whatsapp_publisher.cli import main
from whatsapp_publisher.collector import Collector
from whatsapp_publisher.constants import ENV_STATISTICS_SERIES
from whatsapp_publisher.errors import WahaError
from whatsapp_publisher.models import Post, PublicationMembership, Reply, SyncResult, View
from whatsapp_publisher.publisher import Publisher
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.waha_client import WahaClient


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


@pytest.mark.parametrize(("source", "listed"), [("images", ["1.mp4", "2.jpg"]), ("images/2.jpg", ["2.jpg"])])
def test_dry_run_lists_without_posting(
    source: str, listed: list[str], tmp_path: Path, images: Path, env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_files(images, "2.jpg", "1.mp4")
    with patch.object(WahaClient, "post_media") as post_media:
        assert main(["publish", str(tmp_path / source), "--dry-run"]) == 0
    post_media.assert_not_called()
    with StatusStore(env) as store:
        assert store.stats() == []
    assert [line.split()[-1] for line in capsys.readouterr().out.splitlines()] == listed


def test_dry_run_marks_videos_to_shrink_without_converting(
    images: Path, shrink: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    (images / "1.jpg").write_bytes(b"image")
    for name in ("2.mp4", "3.mp4"):
        (images / name).write_bytes(b"too large")
    assert main(["publish", str(images), "--dry-run"]) == 0
    shrink.assert_not_called()
    assert capsys.readouterr().out.splitlines() == ["post  1.jpg", "post  2.mp4  (will be shrunk)", "skip  3.mp4"]


def test_dry_run_shows_the_caption_files(images: Path, capsys: pytest.CaptureFixture[str]) -> None:
    make_files(images, "1.jpg", "2.mp4")
    (images / "2.whatsapp.txt").write_text("Erste Zeile\nzweite", encoding="utf-8")
    with patch.object(WahaClient, "post_media") as post_media:
        assert main(["publish", str(images), "--dry-run"]) == 0
    post_media.assert_not_called()
    assert capsys.readouterr().out.splitlines() == ["post  1.jpg", "post  2.mp4  Erste Zeile zweite"]


def test_expired_file_needs_again(env: Path, images: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (images / "renamed.jpg").write_bytes(b"old")
    with StatusStore(env) as store:
        store.add_post(make_post(sha256=hashlib.sha256(b"old").hexdigest(), posted_at=1))
    when = f"(already posted on {format_local_time(1)})"
    command = ["publish", str(images)]
    with (
        patch.object(WahaClient, "require_working"),
        patch.object(WahaClient, "post_media", return_value="BBB") as post_media,
    ):
        assert main([*command, "--dry-run"]) == 0
        assert main([*command, "--dry-run", "--again"]) == 0
        assert capsys.readouterr().out.splitlines() == [f"repeat  renamed.jpg  {when}", f"post  renamed.jpg  {when}"]
        assert main(command) == 1
        assert "Already posted before: renamed.jpg" in capsys.readouterr().err
        post_media.assert_not_called()
        assert main([*command, "--again"]) == 0
    assert capsys.readouterr().out == "posted  renamed.jpg\n"


def test_publish_sends_the_caption(images: Path) -> None:
    make_files(images, "1.jpg")
    with (
        patch.object(WahaClient, "require_working"),
        patch.object(WahaClient, "post_media", return_value="AAA") as post_media,
    ):
        assert main(["publish", str(images), "--caption", "Hi"]) == 0
    post_media.assert_called_once_with(images / "1.jpg", caption="Hi")


def test_ctrl_c_during_publish_output_closes_the_iterator(images: Path) -> None:
    make_files(images, "1.jpg", "2.mp4")
    closed = False

    def posts() -> Generator[Post, None, None]:
        nonlocal closed
        try:
            yield make_post()
            pytest.fail("The CLI requested a second post after Ctrl-C")
        finally:
            closed = True

    with (
        closing(posts()) as pending,
        patch.object(Publisher, "publish", autospec=True, return_value=pending),
        patch("whatsapp_publisher.cli.print", side_effect=KeyboardInterrupt, create=True),
    ):
        assert main(["publish", str(images)]) == 130
        assert closed


def test_stats_output(env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with StatusStore(env) as store:
        store.add_post(make_post())
        for number, text in enumerate(("😂", "❤️ 👍🏽", "😆 was genau", "?!", "")):
            store.save_reply(Reply(f"R{number}", "AAA", "1", text, 1))
    assert main(["stats"]) == 0
    assert capsys.readouterr().out.endswith("  01.jpg  0 views  0 likes  5 replies  😂❤️ 👍🏽\n")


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


@pytest.mark.parametrize(
    ("second", "status", "code"),
    [
        ([], 201, 0),
        (WahaError("x"), 201, 1),  # one post failed, the other one is submitted
        ([], 401, 1),
    ],
)
def test_sync_submits_the_updated_views(
    second: object, status: int, code: int, env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = int(time.time())
    with StatusStore(env) as store:
        for message_id in ("AAA", "BBB"):
            store.add_post(make_post(message_id, posted_at=now))
    with (
        statistics_api(monkeypatch, status, {"stored": True}) as requests,
        patch.object(WahaClient, "require_working"),
        patch.object(WahaClient, "get_views", side_effect=[[View("AAA", "1", now)], second]),
    ):
        assert main(["sync"]) == code
    assert [request.body["posts"][0]["views"] for request in requests] == [1]
    with StatusStore(env) as store:
        assert store.stats()[0].views == 1


def test_sync_submits_nothing_when_waha_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    with (
        statistics_api(monkeypatch, 201, {"stored": True}) as requests,
        patch.object(WahaClient, "require_working", side_effect=WahaError("x")),
    ):
        assert main(["sync"]) == 1
    assert requests == []


def test_submit_sends_the_stored_posts(
    env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with StatusStore(env) as store:
        store.add_post(make_post(posted_at=int(time.time())))
    with statistics_api(monkeypatch, 201, {"stored": True}) as requests:
        assert main(["submit"]) == 0
    assert requests[0].body["posts"][0]["file_name"] == "01.jpg"
    assert "1 posts" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["submit", "sync"])
@pytest.mark.parametrize("series", ["0", "1"])
def test_one_shot_submission_during_publication(
    command: str, series: str, env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(ENV_STATISTICS_SERIES, series)
    now = int(time.time())
    with (
        statistics_api(monkeypatch, 201, {"stored": True}) as requests,
        StatusStore(env) as writer,
        writer.publication_lock(),
        patch.object(WahaClient, "require_working"),
        patch.object(WahaClient, "get_views", side_effect=lambda message_id: [View(message_id, "viewer", now)]),
    ):
        for position, message_id in enumerate(("AAA", "BBB"), start=1):
            writer.add_post(make_post(message_id, posted_at=now), membership=PublicationMembership("a" * 32, position))
        exit_code = main([command])
        expected_views = [1, 1] if command == "sync" else [0, 0]
        assert [post.views for post in writer.stats()] == expected_views

    if series == "1":
        assert exit_code == 1
        assert "publication lock" in capsys.readouterr().err
        assert requests == []
    else:
        assert exit_code == 0
        (request,) = requests
        assert len(request.body["posts"]) == 2
        assert all("series" not in post for post in request.body["posts"])


def test_submit_without_settings_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["submit"]) == 1
    assert "WAP_STATISTICS_API_URL" in capsys.readouterr().err


def test_refused_submit_exits_1_without_showing_the_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with statistics_api(monkeypatch, 401, {"error": True, "message": "Unknown key"}):
        assert main(["submit"]) == 1
    output = capsys.readouterr()
    assert "Unknown key" in output.err and "supplier-secret" not in output.out + output.err


def test_ctrl_c_ends_listen_cleanly_and_closes_the_store() -> None:
    with (
        patch.object(Collector, "listen", side_effect=KeyboardInterrupt),
        patch.object(StatusStore, "__exit__", autospec=True, side_effect=StatusStore.__exit__) as closed,
    ):
        assert main(["listen"]) == 0
    closed.assert_called_once()

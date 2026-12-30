import hashlib
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, call

import pytest
from publisher_library import format_local_time

from tests.helpers import make_files, make_post, read_publication_memberships
from whatsapp_publisher.app_logger import AppLogger
from whatsapp_publisher.constants import STATUS_LIFETIME_SECONDS
from whatsapp_publisher.errors import PublishError, WahaError
from whatsapp_publisher.models import PublicationMembership
from whatsapp_publisher.publisher import Publisher
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.waha_client import WahaClient


@pytest.fixture
def client() -> MagicMock:
    mock = MagicMock(spec=WahaClient)
    mock.post_media.side_effect = lambda path, **_: f"ID-{path.name}"
    return mock


@pytest.fixture
def info(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock = MagicMock(spec=AppLogger.info)
    monkeypatch.setattr(AppLogger, "info", mock)
    return mock


def _publisher(client: MagicMock, store: StatusStore) -> Publisher:
    return Publisher(client, store, "test")


def test_select_filters_and_orders(client: MagicMock, store: StatusStore, images: Path) -> None:
    make_files(images, "10.jpg", "03.MP4", "02.PNG", "01.jpeg", "Thumbs.db", "DESKTOP.INI", ".photo.jpg")
    (images / "04.jpg").mkdir()
    selection = _publisher(client, store).select(images)
    assert [item.path.name for item in selection] == ["01.jpeg", "02.PNG", "03.MP4", "10.jpg"]
    assert not any(item.already_posted for item in selection)
    assert client.mock_calls == []
    assert store.stats() == []


def test_select_single_file_ignores_the_rest_of_the_folder(client: MagicMock, store: StatusStore, images: Path) -> None:
    make_files(images, "1.jpg", "2.jpg", "3.mov")
    selection = _publisher(client, store).select(images / "2.jpg")
    assert [item.path.name for item in selection] == ["2.jpg"]


def test_unsupported_and_oversized_files_are_all_named(
    client: MagicMock, store: StatusStore, images: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("whatsapp_publisher.publisher.MAX_FILE_BYTES", 5)
    monkeypatch.setattr("whatsapp_publisher.publisher.is_available", lambda: False)
    (images / "1.jpg").write_bytes(b"12345")
    publisher = _publisher(client, store)
    assert [item.path.name for item in publisher.select(images)] == ["1.jpg"]

    (images / "2.mp4").write_bytes(b"123456")
    make_files(images, "3.mov")
    with pytest.raises(PublishError, match=r"2\.mp4: .*too large.*install ffmpeg.*; 3\.mov: .*not supported") as error:
        publisher.select(images)
    assert "1.jpg" not in str(error.value)
    with pytest.raises(PublishError, match="not supported"):
        publisher.select(images / "3.mov")


@pytest.mark.usefixtures("shrink")
def test_oversized_image_is_rejected_even_with_ffmpeg(client: MagicMock, store: StatusStore, images: Path) -> None:
    (images / "1.jpg").write_bytes(b"123456")
    with pytest.raises(PublishError, match="too large") as error:
        _publisher(client, store).select(images)
    assert "ffmpeg" not in str(error.value)


def test_oversized_video_is_posted_as_a_shrunk_copy(
    client: MagicMock, store: StatusStore, images: Path, shrink: MagicMock, info: MagicMock, db_path: Path
) -> None:
    (images / "1.jpg").write_bytes(b"image")
    (images / "2.MP4").write_bytes(b"original")
    (images / "3.mp4").write_bytes(b"original")
    sent: list[tuple[Path, bytes]] = []

    def post_media(path: Path, **_: object) -> str:
        sent.append((path, path.read_bytes()))
        return f"ID-{path.name}"

    client.post_media.side_effect = post_media
    publisher = _publisher(client, store)
    selection = publisher.select(images)
    assert [item.needs_shrinking for item in selection] == [False, True, True]
    posts = list(publisher.publish(selection))

    assert [(path.name, data) for path, data in sent] == [("1.jpg", b"image"), ("2.MP4", b"tiny")]
    assert not sent[1][0].exists()
    assert (images / "2.MP4").read_bytes() == b"original"
    assert posts[1].file_path == str((images / "2.MP4").resolve())
    assert posts[1].sha256 == hashlib.sha256(b"original").hexdigest()
    assert info.mock_calls == [
        call("Sending to WAHA", file="1.jpg"),
        call("Sending to WAHA", file="2.MP4"),
    ]

    assert list(publisher.publish(publisher.select(images))) == []
    shrink.assert_called_once()
    members = read_publication_memberships(db_path)
    publication_id = members["ID-1.jpg"].publication_id
    assert members == {
        post.message_id: PublicationMembership(publication_id, position) for position, post in enumerate(posts, start=1)
    }


def test_failed_shrinking_posts_nothing(
    client: MagicMock, store: StatusStore, images: Path, shrink: MagicMock, db_path: Path
) -> None:
    make_files(images, "1.jpg")
    (images / "2.mp4").write_bytes(b"original 2")
    (images / "3.mp4").write_bytes(b"original 3")
    targets: list[Path] = []

    def fail_second(_source: Path, target: Path, **_: object) -> None:
        if targets:
            raise PublishError("too long")
        target.write_bytes(b"tiny")
        targets.append(target)

    shrink.side_effect = fail_second
    publisher = _publisher(client, store)
    with pytest.raises(PublishError, match="too long"):
        list(publisher.publish(iter(publisher.select(images))))
    client.post_media.assert_not_called()
    assert store.stats() == []
    assert read_publication_memberships(db_path) == {}
    assert not db_path.with_name(db_path.name + ".publication.sqlite3").exists()
    assert not targets[0].exists()


def test_empty_or_missing_folder_is_an_error(client: MagicMock, store: StatusStore, images: Path) -> None:
    make_files(images, "Thumbs.db")
    with pytest.raises(PublishError):
        _publisher(client, store).select(images)
    with pytest.raises(PublishError):
        _publisher(client, store).select(images / "missing")


def test_duplicate_file_leaves_one_unmarked_send(
    client: MagicMock, store: StatusStore, images: Path, db_path: Path
) -> None:
    (images / "1.jpg").write_bytes(b"same")
    (images / "2.jpg").write_bytes(b"same")
    publisher = _publisher(client, store)
    selection = publisher.select(images)
    assert [item.already_posted for item in selection] == [False, True]
    assert [post.message_id for post in publisher.publish(selection)] == ["ID-1.jpg"]
    assert list(publisher.publish(publisher.select(images))) == []
    assert read_publication_memberships(db_path) == {}
    client.post_media.assert_called_once_with(images / "1.jpg", caption=None)


def test_publish_records_in_order_and_rerun_skips(client: MagicMock, store: StatusStore, images: Path) -> None:
    make_files(images, "2.jpg", "1.jpg")
    publisher = _publisher(client, store)
    list(publisher.publish(publisher.select(images)))
    assert [s.post.message_id for s in store.stats()] == ["ID-1.jpg", "ID-2.jpg"]
    assert all(item.already_posted for item in publisher.select(images))
    assert list(publisher.publish(publisher.select(images))) == []


def test_publish_captions_only_the_first_new_file(client: MagicMock, store: StatusStore, images: Path) -> None:
    make_files(images, "1.jpg", "2.jpg", "3.jpg")
    publisher = _publisher(client, store)
    list(publisher.publish(publisher.select(images / "1.jpg")))
    client.post_media.reset_mock()
    list(publisher.publish(publisher.select(images), caption="Hi"))
    assert client.post_media.call_args_list == [
        call(images / "2.jpg", caption="Hi"),
        call(images / "3.jpg", caption=None),
    ]


@pytest.fixture
def mixed(store: StatusStore, images: Path) -> Path:
    """1.jpg is new, 2.jpg online, 3.mp4 expired, 4.mp4 a copy of 3.mp4 and too large like it."""
    now = int(time.time())
    for name, content in (("1.jpg", b"new"), ("2.jpg", b"live"), ("3.mp4", b"expired"), ("4.mp4", b"expired")):
        (images / name).write_bytes(content)
    for content, age in ((b"live", 0), (b"expired", STATUS_LIFETIME_SECONDS)):
        sha256 = hashlib.sha256(content).hexdigest()
        store.add_post(make_post(content.decode(), sha256=sha256, posted_at=now - age))
    return images


def test_expired_post_stops_the_whole_run(
    client: MagicMock, store: StatusStore, mixed: Path, shrink: MagicMock
) -> None:
    publisher = _publisher(client, store)
    selection = publisher.select(mixed)
    assert [item.already_posted for item in selection] == [False, True, False, True]
    expired_at = selection[2].expired_post_at
    assert expired_at is not None
    assert [item.expired_post_at for item in selection] == [None, None, expired_at, None]

    with pytest.raises(PublishError) as error:
        list(publisher.publish(iter(selection)))
    assert str(error.value) == (
        f"Nothing was posted. Already posted before: 3.mp4 on {format_local_time(expired_at)}. "
        "Add --again to post them anyway"
    )
    assert client.mock_calls == []
    shrink.assert_not_called()
    assert len(store.stats()) == 2


@pytest.mark.usefixtures("shrink")
def test_again_posts_expired_files_but_no_live_ones(
    client: MagicMock, store: StatusStore, mixed: Path, db_path: Path
) -> None:
    publisher = _publisher(client, store)
    client.post_media.side_effect = ["ID1", WahaError("timeout"), "ID3"]
    with pytest.raises(PublishError, match=r"3\.mp4.*phone"):
        list(publisher.publish(publisher.select(mixed), again=True))
    # The same command continues after the file that was posted.
    posts = list(publisher.publish(publisher.select(mixed), again=True))
    assert [(post.message_id, Path(post.file_path).name) for post in posts] == [("ID3", "3.mp4")]
    assert list(publisher.publish(publisher.select(mixed), again=True)) == []
    assert client.post_media.call_count == 3
    members = read_publication_memberships(db_path)
    assert list(members) == ["ID1"]
    assert members["ID1"].position == 1


def test_logged_out_session_posts_nothing(client: MagicMock, store: StatusStore, images: Path) -> None:
    make_files(images, "1.jpg")
    client.require_working.side_effect = WahaError("SCAN_QR_CODE")
    publisher = _publisher(client, store)
    with pytest.raises(WahaError):
        list(publisher.publish(publisher.select(images)))
    client.post_media.assert_not_called()


def test_failure_stops_without_retry_and_keeps_earlier_posts(
    client: MagicMock, store: StatusStore, images: Path, db_path: Path
) -> None:
    make_files(images, "1.jpg", "2.jpg", "3.jpg", "4.jpg")
    client.post_media.side_effect = ["ID1", "ID2", WahaError("timeout")]
    publisher = _publisher(client, store)
    with closing(publisher.publish(publisher.select(images))) as posts:
        for message_id in ("ID1", "ID2"):
            assert next(posts).message_id == message_id
            assert store.stats("test")[-1].post.message_id == message_id
        with pytest.raises(PublishError, match=r"3\.jpg.*phone"):
            next(posts)
    assert client.post_media.call_args_list == [call(images / f"{n}.jpg", caption=None) for n in (1, 2, 3)]
    assert [entry.post.message_id for entry in store.stats("test")] == ["ID1", "ID2"]
    assert [item.already_posted for item in publisher.select(images)] == [True, True, False, False]

    client.post_media.side_effect = ["ID3", "ID4"]
    assert [post.message_id for post in publisher.publish(publisher.select(images))] == ["ID3", "ID4"]
    members = read_publication_memberships(db_path)
    first_id = members["ID1"].publication_id
    retry_id = members["ID3"].publication_id
    assert first_id != retry_id
    assert members == {
        "ID1": PublicationMembership(first_id, 1),
        "ID2": PublicationMembership(first_id, 2),
        "ID3": PublicationMembership(retry_id, 1),
        "ID4": PublicationMembership(retry_id, 2),
    }


def test_first_send_failure_leaves_no_memberships(
    client: MagicMock, store: StatusStore, images: Path, db_path: Path
) -> None:
    make_files(images, "1.jpg", "2.mp4")
    client.post_media.side_effect = WahaError("timeout")
    publisher = _publisher(client, store)
    with pytest.raises(PublishError, match=r"1\.jpg.*phone"):
        list(publisher.publish(publisher.select(images)))
    client.post_media.assert_called_once_with(images / "1.jpg", caption=None)
    assert store.stats("test") == []
    assert read_publication_memberships(db_path) == {}

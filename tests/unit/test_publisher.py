import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tests.helpers import make_images, make_post
from whatsapp_publisher.constants import STATUS_LIFETIME_SECONDS
from whatsapp_publisher.errors import PublishError, WahaError
from whatsapp_publisher.publisher import Publisher
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.waha_client import WahaClient


@pytest.fixture
def client() -> MagicMock:
    mock = MagicMock(spec=WahaClient)
    mock.post_image.side_effect = lambda path: f"ID-{path.name}"
    return mock


@pytest.fixture
def images(tmp_path: Path) -> Path:
    folder = tmp_path / "images"
    folder.mkdir()
    return folder


def _publisher(client: MagicMock, store: StatusStore) -> Publisher:
    return Publisher(client, store, "test")


def test_select_filters_and_orders(client: MagicMock, store: StatusStore, images: Path) -> None:
    make_images(images, "10.jpg", "02.PNG", "01.jpeg", "notes.txt")
    (images / "03.jpg").mkdir()
    selection = _publisher(client, store).select(images)
    assert [item.path.name for item in selection] == ["01.jpeg", "02.PNG", "10.jpg"]
    assert not any(item.already_posted for item in selection)
    assert client.mock_calls == []
    assert store.stats() == []


def test_empty_or_missing_folder_is_an_error(client: MagicMock, store: StatusStore, images: Path) -> None:
    with pytest.raises(PublishError):
        _publisher(client, store).select(images)
    with pytest.raises(PublishError):
        _publisher(client, store).select(images / "missing")


def test_duplicate_file_in_folder_is_skipped(client: MagicMock, store: StatusStore, images: Path) -> None:
    (images / "1.jpg").write_bytes(b"same")
    (images / "2.jpg").write_bytes(b"same")
    selection = _publisher(client, store).select(images)
    assert [item.already_posted for item in selection] == [False, True]


def test_publish_records_in_order_and_rerun_skips(client: MagicMock, store: StatusStore, images: Path) -> None:
    make_images(images, "2.jpg", "1.jpg")
    publisher = _publisher(client, store)
    list(publisher.publish(publisher.select(images)))
    assert [s.post.message_id for s in store.stats()] == ["ID-1.jpg", "ID-2.jpg"]
    assert all(item.already_posted for item in publisher.select(images))
    assert list(publisher.publish(publisher.select(images))) == []


def test_expired_post_can_be_posted_again(client: MagicMock, store: StatusStore, images: Path) -> None:
    make_images(images, "1.jpg")
    publisher = _publisher(client, store)
    sha256 = publisher.select(images)[0].sha256
    store.add_post(make_post(sha256=sha256, posted_at=int(time.time()) - STATUS_LIFETIME_SECONDS - 1))
    assert not publisher.select(images)[0].already_posted


def test_logged_out_session_posts_nothing(client: MagicMock, store: StatusStore, images: Path) -> None:
    make_images(images, "1.jpg")
    client.require_working.side_effect = WahaError("SCAN_QR_CODE")
    publisher = _publisher(client, store)
    with pytest.raises(WahaError):
        list(publisher.publish(publisher.select(images)))
    client.post_image.assert_not_called()


def test_failure_stops_without_retry_and_keeps_earlier_posts(
    client: MagicMock, store: StatusStore, images: Path
) -> None:
    make_images(images, "1.jpg", "2.jpg", "3.jpg")
    client.post_image.side_effect = ["ID1", WahaError("timeout"), "ID3"]
    publisher = _publisher(client, store)
    with pytest.raises(PublishError, match="2.jpg.*phone"):
        list(publisher.publish(publisher.select(images)))
    assert client.post_image.call_count == 2
    assert [item.already_posted for item in publisher.select(images)] == [True, False, False]

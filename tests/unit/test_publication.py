"""Publication identity and coordination through the publisher."""

import re
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, call

import pytest

from tests.helpers import NOW, make_files, read_publication_memberships
from whatsapp_publisher.constants import STATUS_LIFETIME_SECONDS
from whatsapp_publisher.errors import PublishError
from whatsapp_publisher.models import PublicationMembership, View
from whatsapp_publisher.publisher import Publisher
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.waha_client import WahaClient


def test_two_mixed_batches_and_repost_get_distinct_ids(
    store: StatusStore, images: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other_batch = images.with_name("other")
    other_batch.mkdir()
    make_files(images, "1.jpg", "3.mp4")
    (images / "2.jpg").write_bytes((images / "1.jpg").read_bytes())
    make_files(other_batch, "4.mp4", "5.jpg")
    client = MagicMock(spec=WahaClient)
    client.post_media.side_effect = ["A1", "A2", "B1", "B2", "C1", "C2"]
    monkeypatch.setattr(time, "time", lambda: NOW)
    publisher = Publisher(client, store, "test")
    assert [post.posted_at for post in publisher.publish(publisher.select(images))] == [NOW, NOW]
    assert [post.posted_at for post in publisher.publish(publisher.select(other_batch))] == [NOW, NOW]

    monkeypatch.setattr(time, "time", lambda: NOW + STATUS_LIFETIME_SECONDS)
    assert [post.message_id for post in publisher.publish(publisher.select(images), again=True)] == ["C1", "C2"]
    assert client.post_media.call_args_list == [
        call(images / "1.jpg", caption=None),
        call(images / "3.mp4", caption=None),
        call(other_batch / "4.mp4", caption=None),
        call(other_batch / "5.jpg", caption=None),
        call(images / "1.jpg", caption=None),
        call(images / "3.mp4", caption=None),
    ]
    members = read_publication_memberships(db_path)
    ids = {members[prefix + "1"].publication_id for prefix in ("A", "B", "C")}
    assert len(ids) == 3
    assert all(re.fullmatch(r"[0-9a-f]{32}", value) for value in ids)
    assert members == {
        f"{prefix}{position}": PublicationMembership(members[prefix + "1"].publication_id, position)
        for prefix in ("A", "B", "C")
        for position in (1, 2)
    }


def test_paused_batch_allows_receipts_and_excludes_other_batches(
    store: StatusStore, images: Path, db_path: Path
) -> None:
    make_files(images, "1.jpg", "2.jpg", "3.mp4")
    other_batch = images.with_name("other")
    other_batch.mkdir()
    make_files(other_batch, "4.jpg", "5.mp4")
    client = MagicMock(spec=WahaClient)
    client.post_media.side_effect = ["ID-1.jpg", "ID-2.jpg"]
    publisher = Publisher(client, store, "test")

    with StatusStore(db_path) as other_store, closing(publisher.publish(publisher.select(images))) as posts:
        other_client = MagicMock(spec=WahaClient)
        other_client.post_media.side_effect = ["ID-4.jpg", "ID-5.mp4"]
        other_publisher = Publisher(other_client, other_store, "test")
        first = next(posts)
        second = next(posts)
        assert [first.message_id, second.message_id] == ["ID-1.jpg", "ID-2.jpg"]
        other_store.save_views([View(second.message_id, "viewer", second.posted_at)])
        assert other_store.stats("test")[1].views == 1
        with pytest.raises(PublishError, match="publication"):
            list(other_publisher.publish(other_publisher.select(other_batch)))
        other_client.post_media.assert_not_called()
        assert set(read_publication_memberships(db_path)) == {first.message_id, second.message_id}
        assert db_path.with_name(db_path.name + ".publication.sqlite3").is_file()
        posts.close()
        assert client.post_media.call_count == 2
        assert [post.message_id for post in other_publisher.publish(other_publisher.select(other_batch))] == [
            "ID-4.jpg",
            "ID-5.mp4",
        ]
    assert [entry.post.message_id for entry in store.stats("test")] == [
        "ID-1.jpg",
        "ID-2.jpg",
        "ID-4.jpg",
        "ID-5.mp4",
    ]


def test_interrupted_send_releases_the_lock_and_keeps_committed_posts(
    store: StatusStore, images: Path, db_path: Path
) -> None:
    make_files(images, "1.jpg", "2.jpg", "3.mp4")
    client = MagicMock(spec=WahaClient)
    client.post_media.side_effect = ["ID1", KeyboardInterrupt, "ID2", "ID3"]
    publisher = Publisher(client, store, "test")
    with pytest.raises(KeyboardInterrupt):
        list(publisher.publish(publisher.select(images)))
    assert client.post_media.call_count == 2
    assert [entry.post.message_id for entry in store.stats("test")] == ["ID1"]
    assert [post.message_id for post in publisher.publish(publisher.select(images))] == ["ID2", "ID3"]
    members = read_publication_memberships(db_path)
    assert members["ID1"].position == 1
    assert members["ID1"].publication_id != members["ID2"].publication_id
    assert members["ID2"] == PublicationMembership(members["ID3"].publication_id, 1)
    assert members["ID3"].position == 2

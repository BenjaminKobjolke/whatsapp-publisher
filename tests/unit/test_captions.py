"""Captions from the command line and from the text files next to the posted files."""

from pathlib import Path
from unittest.mock import MagicMock, call

import pytest

from tests.helpers import make_files
from whatsapp_publisher.errors import PublishError
from whatsapp_publisher.publisher import Publisher
from whatsapp_publisher.store import StatusStore


@pytest.fixture
def publisher(client: MagicMock, store: StatusStore) -> Publisher:
    return Publisher(client, store, "test")


def test_publish_captions_only_the_first_new_file(client: MagicMock, publisher: Publisher, images: Path) -> None:
    make_files(images, "1.jpg", "2.jpg", "3.jpg")
    list(publisher.publish(publisher.select(images / "1.jpg")))
    client.post_media.reset_mock()
    list(publisher.publish(publisher.select(images), caption="Hi"))
    assert client.post_media.call_args_list == [
        call(images / "2.jpg", caption="Hi"),
        call(images / "3.jpg", caption=None),
    ]


def test_caption_file_is_used_for_its_own_file(client: MagicMock, publisher: Publisher, images: Path) -> None:
    make_files(images, "1.jpg", "2.jpg", "3.jpg", "4.jpg", "5.jpg")
    (images / "3.whatsapp.txt").write_text("Grüße 💚\n", encoding="utf-8")
    (images / "4.whatsapp.txt").touch()
    (images / "5.txt").write_text("for another platform", encoding="utf-8")
    list(publisher.publish(publisher.select(images / "1.jpg")))
    client.post_media.reset_mock()
    list(publisher.publish(publisher.select(images), caption="Hi"))
    assert client.post_media.call_args_list == [
        call(images / "2.jpg", caption="Hi"),
        call(images / "3.jpg", caption="Grüße 💚"),
        call(images / "4.jpg", caption=""),
        call(images / "5.jpg", caption=None),
    ]


@pytest.mark.parametrize("text", ["own", ""])
def test_caption_file_of_the_first_post_replaces_the_given_caption(
    client: MagicMock, publisher: Publisher, images: Path, text: str
) -> None:
    make_files(images, "1.jpg", "2.jpg")
    (images / "1.whatsapp.txt").write_text(text, encoding="utf-8")
    list(publisher.publish(publisher.select(images), caption="Hi"))
    assert client.post_media.call_args_list == [
        call(images / "1.jpg", caption=text),
        call(images / "2.jpg", caption=None),
    ]


def test_bad_files_and_caption_files_are_named_together(client: MagicMock, publisher: Publisher, images: Path) -> None:
    make_files(images, "1.jpg", "2.jpg", "3.mov")
    (images / "2.whatsapp.txt").write_bytes("Grüße".encode("latin-1"))
    with pytest.raises(PublishError, match=r"2\.whatsapp\.txt: .*not UTF-8; 3\.mov: .*not supported"):
        publisher.select(images)
    assert client.mock_calls == []

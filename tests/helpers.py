"""Builders shared by the unit and integration tests."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from statistics_api_supplier.testing import RecordedRequest, api_stub

from whatsapp_publisher.constants import ENV_STATISTICS_API_KEY, ENV_STATISTICS_API_URL
from whatsapp_publisher.models import Post, PublicationMembership
from whatsapp_publisher.settings import Settings

NOW = 1_800_000_000
SETTINGS = Settings("http://waha.test", "secret", "test", Path("unused"))


def make_post(message_id: str = "AAA", sha256: str = "hash", posted_at: int = NOW, session: str = "test") -> Post:
    return Post(message_id=message_id, session=session, file_path="01.jpg", sha256=sha256, posted_at=posted_at)


def make_files(folder: Path, *names: str) -> None:
    for name in names:
        (folder / name).write_bytes(name.encode())


@contextmanager
def statistics_api(
    monkeypatch: pytest.MonkeyPatch, status: int, body: dict[str, object]
) -> Iterator[list[RecordedRequest]]:
    """Configure the CLI for a stub of the statistics API and yield the requests it receives."""
    with api_stub(status, body) as (url, requests):
        monkeypatch.setenv(ENV_STATISTICS_API_KEY, "supplier-secret")
        monkeypatch.setenv(ENV_STATISTICS_API_URL, url)
        yield requests


def read_publication_memberships(db_path: Path) -> dict[str, PublicationMembership]:
    """Read committed memberships through a connection separate from the publisher."""
    with closing(sqlite3.connect(db_path)) as db:
        rows = db.execute("SELECT message_id, publication_id, position FROM publication_membership").fetchall()
    return {
        message_id: PublicationMembership(publication_id, position) for message_id, publication_id, position in rows
    }


def reaction_event(message_id: str = "AAA", text: str = "💚", sender: str = "1@c.us") -> str:
    return json.dumps(
        {
            "event": "message.reaction",
            "session": "test",
            "payload": {
                "id": "false_status@broadcast_R1_1@c.us",
                "from": sender,
                "participant": sender,
                "timestamp": NOW + 0.548,  # WAHA sends fractional seconds
                "reaction": {"text": text, "messageId": f"true_status@broadcast_{message_id}_9@lid"},
            },
        }
    )


def reply_event(message_id: str = "AAA", text: str = "😂", reply_id: str = "R1", sender: str = "1@lid") -> str:
    return json.dumps(
        {
            "event": "message.any",
            "session": "test",
            "payload": {
                "id": f"false_{sender}_{reply_id}",
                "from": sender,
                "timestamp": NOW,
                "body": text,
                "replyTo": {"id": message_id, "body": "thumbnail"},  # the bare ID, unlike in a reaction
            },
        }
    )


def own_status_event(message_id: str = "EXT", posted_at: int = NOW, changes: dict[str, object] | None = None) -> str:
    """Announce a status of this account, as WAHA does for one posted on the phone."""
    payload = {
        "id": f"true_status@broadcast_{message_id}_9@lid",
        "from": "9@lid",
        "fromMe": True,
        "to": "status@broadcast",
        "timestamp": posted_at,
        "hasMedia": True,
        "body": "Berlin / Paris",
        "_data": {"type": "video"},
    }
    return json.dumps({"event": "message.any", "session": "test", "payload": payload | (changes or {})})

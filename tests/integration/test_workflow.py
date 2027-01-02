"""Run every command against a fake WAHA server on loopback."""

import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from websockets.sync.server import Server, ServerConnection, serve

from tests.helpers import (
    make_files,
    own_status_event,
    reaction_event,
    read_publication_memberships,
    reply_event,
    statistics_api,
)
from whatsapp_publisher import collector as collector_module
from whatsapp_publisher.cli import main
from whatsapp_publisher.constants import ENV_STATISTICS_SERIES
from whatsapp_publisher.settings import Settings
from whatsapp_publisher.store import StatusStore


class FakeWaha(BaseHTTPRequestHandler):
    posted: ClassVar[list[str]] = []
    viewers: tuple[str, ...] = ("1@lid",)
    viewed_at: int = 0

    def _reply(self, status: int, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/api/sessions/test":
            self._reply(200, {"status": "WORKING"})
        else:
            receipts = [{"id": {"_serialized": viewer}, "t": self.viewed_at} for viewer in self.viewers]
            self._reply(200, {"_data": {"receipts": {"read": receipts}}})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.posted.append(body["file"]["filename"])
        self._reply(201, {"id": {"id": f"ID{len(self.posted)}", "fromMe": True}})

    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def _running(server: ThreadingHTTPServer | Server) -> Iterator[None]:
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield
    finally:
        server.shutdown()
        thread.join(timeout=5)


@pytest.fixture
def http_url() -> Iterator[str]:
    FakeWaha.posted = []
    FakeWaha.viewers = ("1@lid",)
    FakeWaha.viewed_at = 0
    with ThreadingHTTPServer(("127.0.0.1", 0), FakeWaha) as server, _running(server):
        yield f"http://127.0.0.1:{server.server_port}"


@pytest.fixture
def ws_url() -> Iterator[str]:
    def handler(connection: ServerConnection) -> None:
        assert connection.request is not None
        query = parse_qs(urlsplit(connection.request.path).query)
        assert query["session"] == ["test"]
        assert query["events"] == ["message.reaction", "message.any"]
        connection.send(reaction_event("ID1"))
        connection.send(reply_event("ID1"))
        connection.send(own_status_event(posted_at=int(time.time())))
        for _ in connection:  # stay open until the client leaves
            pass

    with serve(handler, "127.0.0.1", 0) as server, _running(server):
        yield f"ws://127.0.0.1:{server.socket.getsockname()[1]}"


@pytest.mark.parametrize("series_enabled", [False, True])
def test_publish_sync_listen_stats(
    http_url: str,
    ws_url: str,
    images: Path,
    set_env: Callable[[str], Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    series_enabled: bool,
) -> None:
    db_path = set_env(http_url)
    make_files(images, "02.jpg", "01.mp4")

    assert main(["publish", str(images)]) == 0
    assert main(["publish", str(images)]) == 0
    assert FakeWaha.posted == ["01.mp4", "02.jpg"]
    memberships = read_publication_memberships(db_path)
    assert len(memberships) == 2
    assert [memberships[message_id].position for message_id in ("ID1", "ID2")] == [1, 2]
    (publication_id,) = {member.publication_id for member in memberships.values()}
    if series_enabled:
        monkeypatch.setenv(ENV_STATISTICS_SERIES, "1")
    FakeWaha.viewed_at = int(time.time())
    viewed_day = datetime.fromtimestamp(FakeWaha.viewed_at, UTC).date().isoformat()

    # Ctrl-C cannot be sent to one thread, so the next poll after all events arrived raises it instead.
    original = collector_module.Collector._poll_views
    deadline = time.monotonic() + 10

    def poll_until_recorded(self: collector_module.Collector) -> None:
        original(self)
        with StatusStore(db_path) as store:
            stats = store.stats()
            recorded = stats[0].emojis and stats[0].replies and stats[-1].post.message_id == "EXT" and stats[-1].views
            if recorded or time.monotonic() > deadline:
                raise KeyboardInterrupt

    with statistics_api(monkeypatch, 201, {"stored": True}) as requests:
        assert main(["sync"]) == 0
        FakeWaha.viewers = ("1@lid", "2@lid")
        with (
            patch.object(Settings, "ws_url", ws_url),
            patch.object(collector_module, "VIEW_POLL_SECONDS", 0.1),
            patch.object(collector_module.Collector, "_poll_views", poll_until_recorded),
        ):
            assert main(["listen"]) == 0
        # Each command opens its own store. The final upload includes the recorded websocket events.
        assert main(["submit"]) == 0

    assert len(requests) == 3
    assert read_publication_memberships(db_path) == memberships
    for request, views, external in zip(requests, (1, 2, 2), ([], [], ["Berlin / Paris"]), strict=True):
        assert request.path == "/api/v1/whatsapp/runs"
        posts = request.body["posts"]
        assert [post["file_name"] for post in posts] == ["01.mp4", "02.jpg", *external]
        assert [post["file_path"] for post in posts[2:]] == external
        assert [post["views"] for post in posts] == [views] * len(posts)
        assert {day["date"]: day["views"] for day in request.body["daily"]}[viewed_day] == views * len(posts)
        if series_enabled:
            assert all("series" not in post for post in posts[2:])
            assert [post["series"] for post in posts[:2]] == [
                {"id": publication_id, "position": position, "size": 2, "daily": [{"date": viewed_day, "views": views}]}
                for position in (1, 2)
            ]
        else:
            assert all("series" not in post for post in posts)
        serialized = json.dumps(request.body, ensure_ascii=False)
        assert "@lid" not in serialized and "😂" not in serialized
    latest = requests[-1].body["posts"][0]
    assert latest["likes"] == latest["replies"] == 1

    capsys.readouterr()
    assert main(["stats"]) == 0
    first, second, third = capsys.readouterr().out.splitlines()
    assert "01.mp4" in first and "2 views" in first and "1 likes  💚  1 replies  😂" in first
    assert "02.jpg" in second and "2 views" in second and "0 likes  0 replies" in second
    assert "Berlin / Paris" in third and "2 views" in third

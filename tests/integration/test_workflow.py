"""Run every command against a fake WAHA server on loopback."""

import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest
from websockets.sync.server import Server, ServerConnection, serve

from tests.helpers import make_images, reaction_event
from whatsapp_publisher import collector as collector_module
from whatsapp_publisher.cli import main
from whatsapp_publisher.settings import Settings
from whatsapp_publisher.store import StatusStore


class FakeWaha(BaseHTTPRequestHandler):
    posted: list[str] = []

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
            self._reply(200, {"_data": {"receipts": {"read": [{"id": {"_serialized": "1@lid"}, "t": 1}]}}})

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
    with ThreadingHTTPServer(("127.0.0.1", 0), FakeWaha) as server, _running(server):
        yield f"http://127.0.0.1:{server.server_port}"


@pytest.fixture
def ws_url() -> Iterator[str]:
    def handler(connection: ServerConnection) -> None:
        assert connection.request is not None
        assert "session=test" in connection.request.path
        assert "events=message.reaction" in connection.request.path
        connection.send(reaction_event("ID1"))
        for _ in connection:  # stay open until the client leaves
            pass

    with serve(handler, "127.0.0.1", 0) as server, _running(server):
        yield f"ws://127.0.0.1:{server.socket.getsockname()[1]}"


def test_publish_sync_listen_stats(
    http_url: str, ws_url: str, tmp_path: Path, set_env: Callable[[str], Path], capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = set_env(http_url)
    images = tmp_path / "images"
    images.mkdir()
    make_images(images, "02.jpg", "01.jpg")

    assert main(["publish", str(images)]) == 0
    assert main(["publish", str(images)]) == 0
    assert FakeWaha.posted == ["01.jpg", "02.jpg"]
    assert main(["sync"]) == 0

    # Ctrl-C cannot be sent to one thread, so the next poll after the like arrived raises it instead.
    original = collector_module.Collector._poll_views
    deadline = time.monotonic() + 10

    def poll_until_liked(self: collector_module.Collector) -> None:
        original(self)
        with StatusStore(db_path) as store:
            if store.stats()[0].emojis or time.monotonic() > deadline:
                raise KeyboardInterrupt

    with (
        patch.object(Settings, "ws_url", ws_url),
        patch.object(collector_module, "VIEW_POLL_SECONDS", 0.1),
        patch.object(collector_module.Collector, "_poll_views", poll_until_liked),
    ):
        assert main(["listen"]) == 0

    capsys.readouterr()
    assert main(["stats"]) == 0
    first, second = capsys.readouterr().out.splitlines()
    assert "01.jpg" in first and "1 views" in first and "1 likes" in first and "💚" in first
    assert "02.jpg" in second and "1 views" in second and "0 likes" in second

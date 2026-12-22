import time
from unittest.mock import MagicMock, patch

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close
from websockets.sync.client import ClientConnection

from tests.helpers import SETTINGS, make_post, reaction_event
from whatsapp_publisher import collector as collector_module
from whatsapp_publisher.collector import Collector
from whatsapp_publisher.errors import WahaError
from whatsapp_publisher.models import SyncResult, View
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.waha_client import WahaClient


@pytest.fixture(autouse=True)
def live_post(store: StatusStore) -> None:
    store.add_post(make_post(posted_at=int(time.time())))


@pytest.fixture
def client() -> MagicMock:
    mock = MagicMock(spec=WahaClient)
    mock.get_views.side_effect = lambda message_id: [View(message_id, "1", 1)]
    return mock


def _connection(*received: object) -> MagicMock:
    connection = MagicMock(spec=ClientConnection)
    connection.__enter__.return_value = connection
    connection.recv.side_effect = received
    return connection


def _listen(collector: Collector, *connections: object) -> None:
    with (
        patch.object(collector_module, "connect", side_effect=connections),
        patch.object(collector_module, "RECONNECT_DELAY_SECONDS", 0),
        pytest.raises(KeyboardInterrupt),
    ):
        collector.listen()


def test_sync_continues_after_one_failed_post(client: MagicMock, store: StatusStore) -> None:
    store.add_post(make_post("BBB", posted_at=int(time.time()) + 1))
    client.get_views.side_effect = [WahaError("gone"), [View("BBB", "1", 1), View("BBB", "2", 1)]]
    assert Collector(client, store, SETTINGS).sync_views() == SyncResult(synced=1, failed=1, views=2)
    assert [s.views for s in store.stats()] == [0, 2]


def test_listen_stores_reactions_and_survives_bad_messages(client: MagicMock, store: StatusStore) -> None:
    connection = _connection("garbage", '{"event": "message.reaction"}', reaction_event(), KeyboardInterrupt())
    _listen(Collector(client, store, SETTINGS), connection)
    assert store.stats()[0].emojis == ("💚",)
    connection.__exit__.assert_called_once()


def test_listen_reconnects(client: MagicMock, store: StatusStore) -> None:
    dropped = _connection(ConnectionClosedError(None, None))
    _listen(
        Collector(client, store, SETTINGS), OSError("down"), dropped, _connection(reaction_event(), KeyboardInterrupt())
    )
    assert store.stats()[0].emojis == ("💚",)


def test_listen_stops_when_key_is_rejected(client: MagicMock, store: StatusStore) -> None:
    rejected = _connection(ConnectionClosedError(Close(1008, "Unauthorized"), None))
    with patch.object(collector_module, "connect", return_value=rejected), pytest.raises(WahaError, match="1008"):
        Collector(client, store, SETTINGS).listen()


def test_listen_polls_views_despite_constant_messages(client: MagicMock, store: StatusStore) -> None:
    connection = _connection(reaction_event(), reaction_event(), KeyboardInterrupt())
    with patch.object(collector_module, "VIEW_POLL_SECONDS", 0):
        _listen(Collector(client, store, SETTINGS), connection)
    assert client.get_views.call_count == 3


def test_listen_keeps_running_when_session_is_logged_out(client: MagicMock, store: StatusStore) -> None:
    client.require_working.side_effect = WahaError("SCAN_QR_CODE")
    _listen(Collector(client, store, SETTINGS), _connection(reaction_event(), KeyboardInterrupt()))
    assert store.stats()[0].emojis == ("💚",)

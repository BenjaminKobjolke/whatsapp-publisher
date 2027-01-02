import json
import time
from contextlib import ExitStack
from unittest.mock import DEFAULT, MagicMock, call, patch

import pytest
from statistics_api_supplier import StatisticsApiClient, SupplierConfig
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close
from websockets.sync.client import ClientConnection

from tests.helpers import SETTINGS, make_post, own_status_event, reaction_event, reply_event
from whatsapp_publisher import collector as collector_module
from whatsapp_publisher.app_logger import AppLogger
from whatsapp_publisher.collector import Collector
from whatsapp_publisher.constants import SUBMIT_SECONDS
from whatsapp_publisher.errors import SubmitError, WahaError
from whatsapp_publisher.models import PublicationMembership, SyncResult, View, WhatsappRun
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.submitter import Submitter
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


def test_listen_stores_only_replies_to_own_posts_and_logs_no_text(
    client: MagicMock, store: StatusStore, capsys: pytest.CaptureFixture[str]
) -> None:
    AppLogger.configure("DEBUG")
    malformed = '{"event": "message.any", "payload": {"body": "private"}}'
    other_chat = reply_event("ELSEWHERE", "private")
    connection = _connection(malformed, other_chat, reply_event(text="private reply"), KeyboardInterrupt())
    _listen(Collector(client, store, SETTINGS), connection)
    assert store.stats()[0].replies == ("private reply",)
    log = capsys.readouterr().err
    assert log.count("Reply stored") == 1 and "private" not in log


def test_listen_records_a_status_posted_elsewhere_with_its_engagement(
    client: MagicMock, store: StatusStore, capsys: pytest.CaptureFixture[str]
) -> None:
    AppLogger.configure("DEBUG")
    status = own_status_event(posted_at=int(time.time()) + 1)
    connection = _connection(status, status, reaction_event("EXT"), reply_event("EXT"), KeyboardInterrupt())
    with patch.object(collector_module, "VIEW_POLL_SECONDS", 0):
        _listen(Collector(client, store, SETTINGS), connection)
    external = store.stats()[1]
    assert (external.post.message_id, external.post.session) == ("EXT", "test")
    assert (external.post.file_name, external.post.sha256) == ("Berlin / Paris", "")
    assert (external.views, external.emojis, external.replies) == (1, ("💚",), ("😂",))
    log = capsys.readouterr().err
    assert log.count("Status recorded") == 1 and "Berlin" not in log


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


def test_listen_waits_briefly_so_that_ctrl_c_works_on_windows(client: MagicMock, store: StatusStore) -> None:
    connection = _connection(TimeoutError(), reaction_event(), KeyboardInterrupt())
    _listen(Collector(client, store, SETTINGS), connection)
    assert all(call.kwargs["timeout"] <= 1 for call in connection.recv.call_args_list)
    assert client.get_views.call_count == 1
    assert store.stats()[0].emojis == ("💚",)


def test_listen_keeps_running_when_session_is_logged_out(client: MagicMock, store: StatusStore) -> None:
    client.require_working.side_effect = WahaError("SCAN_QR_CODE")
    _listen(Collector(client, store, SETTINGS), _connection(reaction_event(), KeyboardInterrupt()))
    assert store.stats()[0].emojis == ("💚",)


@pytest.fixture
def submitter() -> MagicMock:
    mock = MagicMock(spec=Submitter)
    mock.submit.return_value = WhatsappRun("2026-12-22T21:00:00+00:00", [], [])
    return mock


def test_listen_submits_after_the_first_poll_then_hourly(
    client: MagicMock, store: StatusStore, submitter: MagicMock
) -> None:
    now = 1000.0
    polls_before_submit: list[int] = []
    messages: list[str | None] = [reaction_event(), reaction_event(), reaction_event(), None]

    def submit() -> object:
        polls_before_submit.append(client.get_views.call_count)
        return DEFAULT

    def receive(**_: float) -> str:
        nonlocal now
        now += 1800  # half an hour per message
        message = messages.pop(0)
        if message is None:
            raise KeyboardInterrupt
        return message

    submitter.submit.side_effect = submit
    connection = _connection()
    connection.recv.side_effect = receive
    with patch("whatsapp_publisher.collector.time.monotonic", side_effect=lambda: now):
        _listen(Collector(client, store, SETTINGS, submitter), connection)
    assert polls_before_submit == [1, 3]  # at 0 and 60 minutes, not at 30 and 90


def test_failed_submit_neither_ends_listen_nor_repeats_after_a_reconnect(
    client: MagicMock, store: StatusStore, submitter: MagicMock
) -> None:
    submitter.submit.side_effect = SubmitError("API down")
    dropped = _connection(ConnectionClosedError(None, None))
    _listen(Collector(client, store, SETTINGS, submitter), dropped, _connection(reaction_event(), KeyboardInterrupt()))
    submitter.submit.assert_called_once()
    assert store.stats()[0].emojis == ("💚",)


def test_listen_waits_until_its_next_slot_after_publication_contention(client: MagicMock, store: StatusStore) -> None:
    now = 1000.0
    posted_at = int(time.time())
    publication_id = "a" * 32
    submitter = Submitter(SupplierConfig("http://api.test", "key"), store, SETTINGS.session, series_enabled=True)
    with (
        ExitStack() as publication,
        patch.object(StatisticsApiClient, "submit_run", autospec=True) as send,
        patch("whatsapp_publisher.collector.time.monotonic", side_effect=lambda: now),
    ):
        publication.enter_context(store.publication_lock())
        for position, message_id in enumerate(("first", "second"), start=1):
            store.add_post(
                make_post(message_id, posted_at=posted_at), membership=PublicationMembership(publication_id, position)
            )

        def finish_publication() -> str:
            nonlocal now
            send.assert_not_called()
            store.add_post(make_post("third", posted_at=posted_at), membership=PublicationMembership(publication_id, 3))
            publication.close()
            now += SUBMIT_SECONDS / 2
            return reaction_event("first")

        def wait_until_next_submission() -> str:
            nonlocal now
            send.assert_not_called()
            now += SUBMIT_SECONDS / 2
            return reply_event("second")

        connection = _connection()
        actions = iter((finish_publication, wait_until_next_submission))

        def receive(**_: float) -> str:
            action = next(actions, None)
            if action is None:
                raise KeyboardInterrupt
            return action()

        connection.recv.side_effect = receive
        _listen(Collector(client, store, SETTINGS, submitter), connection)
        send.assert_called_once()

    posts = json.loads(send.call_args.args[1])["posts"]
    parts = [post for post in posts if "series" in post]
    assert [(part["message_id"], part["series"]["position"], part["series"]["size"]) for part in parts] == [
        ("first", 1, 3),
        ("second", 2, 3),
        ("third", 3, 3),
    ]
    assert parts[0]["likes"] == parts[1]["replies"] == 1


def test_a_failed_poll_is_reported_after_the_submit(
    client: MagicMock, store: StatusStore, submitter: MagicMock
) -> None:
    client.require_working.side_effect = WahaError("SCAN_QR_CODE")
    _listen(Collector(client, store, SETTINGS, submitter), _connection(KeyboardInterrupt()))
    # The stored run clears the error, so the report has to follow it.
    assert submitter.mock_calls == [call.submit(), call.report_error("SCAN_QR_CODE")]


def test_posts_that_were_not_updated_are_reported_until_a_clean_poll(
    client: MagicMock, store: StatusStore, submitter: MagicMock
) -> None:
    client.get_views.side_effect = [WahaError("gone"), []]
    with patch.object(collector_module, "VIEW_POLL_SECONDS", 0), patch.object(collector_module, "SUBMIT_SECONDS", 0):
        _listen(Collector(client, store, SETTINGS, submitter), _connection(reaction_event(), KeyboardInterrupt()))
    message = "The views of 1 of 1 posts could not be updated"
    assert submitter.mock_calls == [call.submit(), call.report_error(message), call.submit()]


def test_an_outage_is_reported_once_per_hour_without_the_api_key(
    client: MagicMock, store: StatusStore, submitter: MagicMock
) -> None:
    now = 1000.0

    def clock() -> float:
        return now

    def connect(url: str) -> object:
        nonlocal now
        now += 1200  # an attempt every 20 minutes
        if now > 1000 + 6 * 1200:
            raise KeyboardInterrupt
        raise OSError(url)

    with (
        patch.object(collector_module, "connect", side_effect=connect),
        patch.object(collector_module, "RECONNECT_DELAY_SECONDS", 0),
        patch("whatsapp_publisher.collector.time.monotonic", side_effect=clock),
        pytest.raises(KeyboardInterrupt),
    ):
        Collector(client, store, SETTINGS, submitter).listen()
    assert submitter.mock_calls == [call.report_error("The connection to WAHA is lost")] * 2


def test_a_rejected_key_is_reported_before_listen_stops(
    client: MagicMock, store: StatusStore, submitter: MagicMock
) -> None:
    rejected = _connection(ConnectionClosedError(Close(1008, "Unauthorized"), None))
    with patch.object(collector_module, "connect", return_value=rejected), pytest.raises(WahaError):
        Collector(client, store, SETTINGS, submitter).listen()
    assert submitter.mock_calls[-1] == call.report_error("WAHA refused the websocket")

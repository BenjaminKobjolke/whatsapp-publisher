"""Collect views (polled), own statuses, reactions and replies (websocket events) and submit them hourly."""

import math
import time
from urllib.parse import urlencode

from pydantic import ValidationError
from websockets.exceptions import ConnectionClosed, WebSocketException
from websockets.sync.client import ClientConnection, connect

from whatsapp_publisher.app_logger import AppLogger
from whatsapp_publisher.constants import (
    API_KEY_HEADER,
    EVENT_MESSAGE,
    EVENT_REACTION,
    MAX_RECEIVE_WAIT_SECONDS,
    RECONNECT_DELAY_SECONDS,
    SUBMIT_SECONDS,
    VIEW_POLL_SECONDS,
    WEBSOCKET_PATH,
    WS_POLICY_VIOLATION,
)
from whatsapp_publisher.errors import SubmitError, WahaError
from whatsapp_publisher.models import OwnStatus, Post, Reaction, Reply, SyncResult, parse_event
from whatsapp_publisher.settings import Settings
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.submitter import Submitter
from whatsapp_publisher.waha_client import WahaClient


class Collector:
    def __init__(
        self, client: WahaClient, store: StatusStore, settings: Settings, submitter: Submitter | None = None
    ) -> None:
        self._client = client
        self._store = store
        self._settings = settings
        self._submitter = submitter
        self._next_poll = 0.0
        self._next_submit = 0.0 if submitter else math.inf
        self._poll_failure: str | None = None

    def sync_views(self) -> SyncResult:
        """Fetch the viewers of all live posts; one failing post does not stop the others."""
        self._client.require_working()
        synced = failed = total = 0
        for post in self._store.live_posts(self._settings.session, int(time.time())):
            try:
                views = self._client.get_views(post.message_id)
                self._store.save_views(views)
                synced += 1
                total += len(views)
            except WahaError as error:
                failed += 1
                AppLogger.warning("Views not updated", file=post.file_path, error=error)
        return SyncResult(synced, failed, total)

    def listen(self) -> None:
        """Store own statuses, reactions and replies, poll views and submit until interrupted."""
        if self._submitter is None:
            AppLogger.info("Statistics API is not configured, nothing will be submitted")
        query = urlencode(
            {
                API_KEY_HEADER: self._settings.api_key,
                "session": self._settings.session,
                "events": [EVENT_REACTION, EVENT_MESSAGE],
            },
            doseq=True,
        )
        url = f"{self._settings.ws_url}{WEBSOCKET_PATH}?{query}"
        while True:
            try:
                with connect(url) as connection:
                    AppLogger.info("Listening for statuses, likes and replies", session=self._settings.session)
                    self._receive(connection)
            except (OSError, WebSocketException) as error:
                if isinstance(error, ConnectionClosed) and error.rcvd and error.rcvd.code == WS_POLICY_VIOLATION:
                    if self._submitter:
                        self._submitter.report_error("WAHA refused the websocket")
                    raise WahaError(f"WAHA refused the websocket: {error}") from error
                # Statuses, likes and replies of the gap are lost: WAHA does not replay events.
                AppLogger.warning("Connection lost, reconnecting", error=error)
                self._report_outage()
                time.sleep(RECONNECT_DELAY_SECONDS)

    def _report_outage(self) -> None:
        """Submits happen only while connected, so an outage takes their hourly slot."""
        if self._submitter and time.monotonic() >= self._next_submit:
            # Not the exception text: the websocket URL carries the API key.
            self._submitter.report_error("The connection to WAHA is lost")
            self._next_submit = time.monotonic() + SUBMIT_SECONDS

    def _receive(self, connection: ClientConnection) -> None:
        while True:
            if time.monotonic() >= self._next_poll:
                self._poll_views()
                self._next_poll = time.monotonic() + VIEW_POLL_SECONDS
            if self._submitter and time.monotonic() >= self._next_submit:
                self._submit(self._submitter)
                self._next_submit = time.monotonic() + SUBMIT_SECONDS
            try:
                remaining = min(self._next_poll, self._next_submit) - time.monotonic()
                message = connection.recv(timeout=min(max(0.0, remaining), MAX_RECEIVE_WAIT_SECONDS))
            except TimeoutError:
                continue
            self._handle(message)

    def _poll_views(self) -> None:
        try:
            result = self.sync_views()
            AppLogger.info("Views updated", posts=result.synced, failed=result.failed, views=result.views)
            total = result.synced + result.failed
            self._poll_failure = (
                f"The views of {result.failed} of {total} posts could not be updated" if result.failed else None
            )
        except WahaError as error:
            AppLogger.warning("Views not updated", error=error)
            self._poll_failure = str(error)

    def _submit(self, submitter: Submitter) -> None:
        try:
            run = submitter.submit()
            AppLogger.info("Statistics submitted", posts=len(run.posts), days=len(run.daily))
        except SubmitError as error:
            AppLogger.warning("Statistics not submitted, next attempt in an hour", error=error)
        # After the submit: the stored run holds old figures and clears the error.
        if self._poll_failure:
            submitter.report_error(self._poll_failure)

    def _handle(self, message: str | bytes) -> None:
        try:
            event = parse_event(message)
        except ValidationError as error:
            AppLogger.warning("Unreadable event skipped", error=error)
            return
        if isinstance(event, Reaction) and self._store.save_reaction(event):
            AppLogger.info("Reaction stored", message_id=event.message_id, emoji=event.emoji)
        elif isinstance(event, Reply) and self._store.save_reply(event):
            AppLogger.info("Reply stored", message_id=event.message_id)
        elif isinstance(event, OwnStatus):
            post = Post(event.message_id, self._settings.session, event.label, "", event.posted_at)
            if self._store.add_external_post(post):
                AppLogger.info("Status recorded", message_id=event.message_id)

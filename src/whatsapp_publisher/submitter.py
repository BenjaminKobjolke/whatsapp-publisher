"""Send the recent posts and daily views, likes and replies to the statistics API."""

from dataclasses import replace
from datetime import UTC, date, datetime
from functools import partial
from http.client import HTTPException
from pathlib import Path

from statistics_api_supplier import ApiSubmitError, StatisticsApiClient, SupplierConfig, fetched_at_now

from whatsapp_publisher.constants import REPLIES_RECORDED_SINCE, SUPPLIER_TYPE
from whatsapp_publisher.errors import PublicationBusyError, SubmitError
from whatsapp_publisher.models import RunPost, RunSeries, SeriesRunPost, WhatsappRun
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.submission_snapshot import SubmissionPost, SubmissionSnapshot, SubmissionWindow


def _known_replies(count: int | None, day: str) -> int | None:
    """Turn a zero from before replies were recorded into None; ISO dates and times compare as text."""
    return count or (0 if day >= REPLIES_RECORDED_SINCE else None)


def _utc_day(fetched_at: str) -> date:
    return datetime.fromisoformat(fetched_at).astimezone(UTC).date()


def _legacy_snapshot(store: StatusStore, session: str, fetched_at: str) -> SubmissionSnapshot:
    stats = store.stats(session)
    if not stats:
        return SubmissionSnapshot((), ())
    window = SubmissionWindow.from_first_post(_utc_day(fetched_at), stats[0].post.posted_at)
    since = window.start_at
    posts = tuple(SubmissionPost(entry) for entry in stats if entry.post.posted_at >= since)
    return SubmissionSnapshot(posts, window.fill_days(store.daily_counts(session, since)))


def _run_post(entry: SubmissionPost) -> RunPost:
    stats = entry.stats
    post = stats.post
    posted_at = datetime.fromtimestamp(post.posted_at, UTC).isoformat()
    make_post: type[RunPost] | partial[SeriesRunPost] = RunPost
    if entry.series is not None:
        part = entry.series
        series = RunSeries(part.membership.publication_id, part.membership.position, part.size, part.daily)
        make_post = partial(SeriesRunPost, series=series)
    return make_post(
        message_id=post.message_id,
        file_name=Path(post.file_path).name,
        file_path=post.file_path,
        posted_at=posted_at,
        views=stats.views,
        likes=len(stats.emojis),
        replies=_known_replies(len(stats.replies), posted_at),
    )


def build_run(store: StatusStore, session: str, fetched_at: str, *, series_enabled: bool = False) -> WhatsappRun:
    """Collect the last SUBMIT_DAYS UTC days, without any viewer or sender ID or reply text."""
    snapshot = (
        store.read_submission_snapshot(session, _utc_day(fetched_at))
        if series_enabled
        else _legacy_snapshot(store, session, fetched_at)
    )
    posts = [_run_post(entry) for entry in snapshot.posts]
    days = [replace(day, replies=_known_replies(day.replies, day.date)) for day in snapshot.daily]
    return WhatsappRun(fetched_at, posts, days)


class Submitter:
    def __init__(
        self, config: SupplierConfig, store: StatusStore, session: str, *, series_enabled: bool = False
    ) -> None:
        self._client = StatisticsApiClient(config, SUPPLIER_TYPE)
        self._store = store
        self._session = session
        self._series_enabled = series_enabled

    def submit(self) -> WhatsappRun:
        """Send one run, without a retry, and return it."""
        try:
            run = build_run(self._store, self._session, fetched_at_now(), series_enabled=self._series_enabled)
            self._client.submit_run(run.to_json())
        except (PublicationBusyError, ApiSubmitError, OSError, HTTPException) as error:
            raise SubmitError(f"Nothing submitted: {error}") from error
        return run

    def report_error(self, message: str) -> None:
        """Show the message on the dashboard until the next stored run; never raises."""
        self._client.report_error(message)

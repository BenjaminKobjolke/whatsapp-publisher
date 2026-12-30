"""Storage snapshots for statistics submissions with publication membership."""

import sqlite3
import time
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tests.helpers import make_files, make_post
from whatsapp_publisher.errors import PublicationBusyError
from whatsapp_publisher.models import PostStats, PublicationMembership, Reaction, Reply, RunDay, View
from whatsapp_publisher.publisher import Publisher
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.waha_client import WahaClient

TODAY = date(2026, 12, 22)
MIDNIGHT = int(datetime(2026, 12, 22, tzinfo=UTC).timestamp())
DAY = int(timedelta(days=1).total_seconds())
SINCE = MIDNIGHT - 29 * DAY


def test_recent_part_includes_complete_series_in_position_order(store: StatusStore) -> None:
    publication_id = "a" * 32
    # Insert away from send order, and give the older parts identical timestamps.
    for position in (3, 2, 1):
        posted_at = SINCE if position == 3 else SINCE - 1
        store.add_post(
            make_post(str(position), posted_at=posted_at), membership=PublicationMembership(publication_id, position)
        )

    snapshot = store.read_submission_snapshot("test", TODAY)

    assert [entry.stats.post.message_id for entry in snapshot.posts] == ["1", "2", "3"]
    for position, entry in enumerate(snapshot.posts, start=1):
        assert entry.series is not None
        assert entry.series.membership == PublicationMembership(publication_id, position)
        assert entry.series.size == 3
        assert entry.series.daily == ()
    assert len(snapshot.daily) == 30
    assert snapshot.daily[0] == RunDay("2026-11-23", 0, 0, 0)
    assert snapshot.daily[-1] == RunDay(TODAY.isoformat(), 0, 0, 0)


def test_in_window_view_includes_all_old_parts_but_keeps_cutoff_for_singles(store: StatusStore) -> None:
    for prefix in ("viewed", "inactive"):
        for position in (1, 2):
            store.add_post(
                make_post(f"{prefix}-{position}", posted_at=SINCE - 90),
                membership=PublicationMembership(prefix, position),
            )
    store.add_post(make_post("unmarked", posted_at=SINCE - 90))
    store.add_post(make_post("lone-old", posted_at=SINCE - 90), membership=PublicationMembership("lone-old", 1))
    store.add_post(make_post("lone-recent", posted_at=SINCE), membership=PublicationMembership("lone-recent", 1))
    store.add_post(make_post("ordinary-recent", posted_at=SINCE))
    store.save_views(
        [View(message_id, "viewer", SINCE) for message_id in ("viewed-2", "unmarked", "lone-old")]
        + [View("inactive-2", "viewer", SINCE - 1)]
    )
    store.save_reaction(Reaction("inactive-1", "viewer", "heart", SINCE))

    snapshot = store.read_submission_snapshot("test", TODAY)

    assert [entry.stats.post.message_id for entry in snapshot.posts] == [
        "viewed-1",
        "viewed-2",
        "lone-recent",
        "ordinary-recent",
    ]
    first, second, lone, ordinary = snapshot.posts
    assert first.series is not None and second.series is not None
    assert first.series.daily == ()
    assert [(day.date, day.views) for day in second.series.daily] == [("2026-11-23", 1)]
    assert lone.series is None and ordinary.series is None
    assert snapshot.daily[0] == RunDay("2026-11-23", 3, 1, 0)


def test_stats_and_roster_use_only_the_requested_session(store: StatusStore) -> None:
    for position, session in enumerate(("test", "other", "other"), start=1):
        message_id = str(position)
        store.add_post(
            make_post(message_id, posted_at=MIDNIGHT, session=session),
            membership=PublicationMembership("shared-id", position),
        )
        store.save_views([View(message_id, "viewer", MIDNIGHT)])
    store.add_post(make_post("old-local", posted_at=SINCE - 2), membership=PublicationMembership("mixed-id", 1))
    store.add_post(
        make_post("recent-other", posted_at=SINCE, session="other"), membership=PublicationMembership("mixed-id", 2)
    )

    snapshot = store.read_submission_snapshot("test", TODAY)

    (entry,) = snapshot.posts
    assert entry.stats.post.message_id == "1"
    assert entry.series is None
    assert snapshot.daily[-1] == RunDay(TODAY.isoformat(), 1, 0, 0)
    empty = store.read_submission_snapshot("missing", TODAY)
    assert empty.posts == ()
    assert empty.daily == ()


def test_counts_follow_viewing_day_across_midnight_and_receipt_corrections(store: StatusStore) -> None:
    for position, posted_at in enumerate((MIDNIGHT - 900, MIDNIGHT - 600, MIDNIGHT + 60), start=1):
        store.add_post(
            make_post(str(position), posted_at=posted_at), membership=PublicationMembership("overnight", position)
        )
    store.add_post(make_post("unrelated", posted_at=MIDNIGHT - 300))
    for message_id, previous_day_views in (("1", 40), ("2", 30), ("unrelated", 7)):
        store.save_views([View(message_id, str(index), MIDNIGHT - 1) for index in range(previous_day_views)])
    for message_id in ("1", "2"):
        # A second receipt moves viewer 40 from yesterday to today without adding a lifetime view.
        store.save_views([View(message_id, "40", MIDNIGHT - 1)])
        store.save_views([View(message_id, str(index), MIDNIGHT) for index in range(40, 50)])
        store.save_views([View(message_id, "40", MIDNIGHT)])
    store.save_reaction(Reaction("1", "40", "heart", MIDNIGHT - 1))
    store.save_reply(Reply("reply", "2", "40", "private", MIDNIGHT))

    snapshot = store.read_submission_snapshot("test", TODAY)

    first, second, third, unrelated = snapshot.posts
    assert unrelated.series is None
    assert [entry.stats.views for entry in snapshot.posts] == [50, 40, 0, 7]
    assert first.stats.emojis == ("heart",)
    assert second.stats.replies == ("private",)
    assert snapshot.daily == (RunDay("2026-12-21", 77, 1, 0), RunDay("2026-12-22", 20, 0, 1))
    for entry, counts in ((first, (40, 10)), (second, (30, 10))):
        assert entry.series is not None
        assert [(day.date, day.views) for day in entry.series.daily] == list(
            zip(("2026-12-21", "2026-12-22"), counts, strict=True)
        )
    assert third.series is not None and third.series.daily == ()


def test_part_views_are_bounded_to_submitted_dates(store: StatusStore) -> None:
    for position in (1, 2):
        store.add_post(
            make_post(str(position), posted_at=MIDNIGHT), membership=PublicationMembership("recent", position)
        )
    store.save_views([View("1", "early", MIDNIGHT - 1), View("1", "late", MIDNIGHT + DAY)])

    snapshot = store.read_submission_snapshot("test", TODAY)

    first, _ = snapshot.posts
    assert first.stats.views == 2
    assert first.series is not None and first.series.daily == ()
    assert snapshot.daily == (RunDay(TODAY.isoformat(), 0, 0, 0),)


def test_concurrent_receipt_commit_cannot_mix_snapshot_counts(
    store: StatusStore, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("PRAGMA journal_mode = WAL").fetchone() == ("wal",)
    for position in (1, 2):
        store.add_post(
            make_post(str(position), posted_at=MIDNIGHT - DAY), membership=PublicationMembership("batch", position)
        )
    store.save_views([View("1", "viewer", MIDNIGHT - 1)])
    read_stats = store.stats

    def stats_then_collect(session: str | None = None) -> list[PostStats]:
        stats = read_stats(session)
        with StatusStore(db_path) as collector:
            collector.save_views([View("1", "viewer", MIDNIGHT), View("1", "second", MIDNIGHT)])
        return stats

    with monkeypatch.context() as patch:
        patch.setattr(store, "stats", stats_then_collect)
        during = store.read_submission_snapshot("test", TODAY)
    after = store.read_submission_snapshot("test", TODAY)

    assert during.daily == (RunDay("2026-12-21", 1, 0, 0), RunDay("2026-12-22", 0, 0, 0))
    assert after.daily == (RunDay("2026-12-21", 0, 0, 0), RunDay("2026-12-22", 2, 0, 0))
    for snapshot, day, count in ((during, "2026-12-21", 1), (after, "2026-12-22", 2)):
        first = snapshot.posts[0]
        assert first.stats.views == count
        assert first.series is not None
        assert [(item.date, item.views) for item in first.series.daily] == [(day, count)]


def test_snapshot_defers_until_paused_publication_releases_lock(
    store: StatusStore, db_path: Path, images: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_files(images, "1.jpg", "2.jpg", "3.jpg")
    client = MagicMock(spec=WahaClient)
    client.post_media.side_effect = ["one", "two"]
    monkeypatch.setattr(time, "time", lambda: MIDNIGHT)
    publisher = Publisher(client, store, "test")

    with StatusStore(db_path) as reader, closing(publisher.publish(publisher.select(images))) as posts:
        next(posts)
        next(posts)
        reader.save_views([View("two", "viewer", MIDNIGHT)])
        with pytest.raises(PublicationBusyError, match="publication lock"):
            reader.read_submission_snapshot("test", TODAY)
        posts.close()
        snapshot = reader.read_submission_snapshot("test", TODAY)
        with store.publication_lock():
            assert [entry.stats.post.message_id for entry in snapshot.posts] == ["one", "two"]
            assert [entry.series.size for entry in snapshot.posts if entry.series is not None] == [2, 2]
            assert snapshot.daily == (RunDay(TODAY.isoformat(), 1, 0, 0),)
    assert client.post_media.call_count == 2

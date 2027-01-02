import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from tests.helpers import NOW, make_post, read_publication_memberships
from whatsapp_publisher.constants import STATUS_LIFETIME_SECONDS
from whatsapp_publisher.models import PostStats, PublicationMembership, Reaction, Reply, RunDay, View
from whatsapp_publisher.store import StatusStore


@pytest.fixture
def legacy_db(tmp_path: Path) -> Path:
    """Create a database using the schema shipped before publication tracking."""
    path = tmp_path / "legacy.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(
            """
            CREATE TABLE posts (
                message_id TEXT PRIMARY KEY,
                session TEXT NOT NULL,
                file_path TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                posted_at INTEGER NOT NULL
            );
            CREATE TABLE views (
                message_id TEXT NOT NULL REFERENCES posts(message_id),
                viewer TEXT NOT NULL,
                viewed_at INTEGER NOT NULL,
                PRIMARY KEY (message_id, viewer)
            );
            CREATE TABLE reactions (
                message_id TEXT NOT NULL REFERENCES posts(message_id),
                sender TEXT NOT NULL,
                emoji TEXT NOT NULL,
                reacted_at INTEGER NOT NULL,
                PRIMARY KEY (message_id, sender)
            );
            CREATE TABLE replies (
                message_id TEXT NOT NULL REFERENCES posts(message_id),
                reply_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                text TEXT NOT NULL,
                replied_at INTEGER NOT NULL,
                PRIMARY KEY (message_id, reply_id)
            );
            """
        )
        post = make_post()
        with db:
            db.execute(
                "INSERT INTO posts VALUES (?, ?, ?, ?, ?)",
                (post.message_id, post.session, post.file_path, post.sha256, post.posted_at),
            )
            db.execute("INSERT INTO views VALUES (?, ?, ?)", (post.message_id, "viewer", NOW))
            db.execute("INSERT INTO reactions VALUES (?, ?, ?, ?)", (post.message_id, "sender", "💚", NOW))
            db.execute("INSERT INTO replies VALUES (?, ?, ?, ?, ?)", (post.message_id, "R1", "sender", "Hello", NOW))
    return path


def test_legacy_database_can_be_opened_twice_with_engagement_intact(legacy_db: Path) -> None:
    for _ in range(2):
        with StatusStore(legacy_db) as store:
            assert store.live_posts("test", NOW) == [make_post()]
            assert store.stats("test") == [PostStats(make_post(), 1, ("💚",), ("Hello",))]
            assert store.daily_counts("test", NOW) == [RunDay("2027-01-15", 1, 1, 1)]


def test_legacy_database_gets_empty_membership_table(legacy_db: Path) -> None:
    with StatusStore(legacy_db) as store:
        store.add_post(make_post("UNMARKED"))
    with closing(sqlite3.connect(legacy_db)) as db:
        assert db.execute("SELECT COUNT(*) FROM publication_membership").fetchone() == (0,)


@pytest.mark.parametrize(
    ("message_id", "position", "constraint"),
    [("MISSING", 1, "FOREIGN KEY"), ("AAA", 1.5, "CHECK"), ("AAA", "invalid", "CHECK")],
)
def test_membership_table_requires_an_existing_post_and_integer_position(
    legacy_db: Path, message_id: str, position: int | float | str, constraint: str
) -> None:
    with StatusStore(legacy_db), closing(sqlite3.connect(legacy_db)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError, match=constraint), db:
            db.execute(
                "INSERT INTO publication_membership (message_id, publication_id, position) VALUES (?, ?, ?)",
                (message_id, uuid4().hex, position),
            )


@pytest.mark.parametrize("position", [0, -1])
def test_invalid_publication_position_rolls_back_post(store: StatusStore, position: int) -> None:
    member = PublicationMembership(uuid4().hex, position)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        store.add_post(make_post(), membership=member)
    assert store.stats() == []


def test_duplicate_publication_position_rolls_back_post_and_allows_retry(legacy_db: Path) -> None:
    publication_id = uuid4().hex
    with StatusStore(legacy_db) as store:
        store.add_post(make_post("FIRST"), membership=PublicationMembership(publication_id, 1))
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            store.add_post(make_post("SECOND"), membership=PublicationMembership(publication_id, 1))
        assert store.live_posts("test", NOW) == [make_post(), make_post("FIRST")]
        store.add_post(make_post("SECOND"), membership=PublicationMembership(publication_id, 2))
    with closing(sqlite3.connect(legacy_db)) as db:
        members = db.execute(
            "SELECT message_id, publication_id, position FROM publication_membership ORDER BY position"
        ).fetchall()
    assert members == [("FIRST", publication_id, 1), ("SECOND", publication_id, 2)]


def test_reopening_keeps_committed_membership_and_engagement_per_session(tmp_path: Path) -> None:
    path = tmp_path / "members.sqlite3"
    publication_id = uuid4().hex
    other_publication_id = uuid4().hex
    with StatusStore(path) as store:
        store.add_post(make_post("FIRST"), membership=PublicationMembership(publication_id, 1))
        store.add_post(make_post("SECOND"), membership=PublicationMembership(publication_id, 2))
        store.add_post(make_post("OTHER", session="other"), membership=PublicationMembership(other_publication_id, 1))
        store.save_views([View("FIRST", "same-viewer", NOW), View("OTHER", "same-viewer", NOW)])
    with StatusStore(path) as store:
        assert store.live_posts("test", NOW) == [make_post("FIRST"), make_post("SECOND")]
        assert store.live_posts("other", NOW) == [make_post("OTHER", session="other")]
        assert store.daily_counts("test", NOW) == [RunDay("2027-01-15", 1, 0, 0)]
        assert store.daily_counts("other", NOW) == [RunDay("2027-01-15", 1, 0, 0)]
    with closing(sqlite3.connect(path)) as db:
        members = db.execute(
            "SELECT session, message_id, publication_id, position FROM publication_membership "
            "JOIN posts USING (message_id) ORDER BY session, position"
        ).fetchall()
    assert members == [
        ("other", "OTHER", other_publication_id, 1),
        ("test", "FIRST", publication_id, 1),
        ("test", "SECOND", publication_id, 2),
    ]


def test_external_post_is_added_once(store: StatusStore) -> None:
    external = replace(make_post(sha256=""), file_path="Berlin / Paris")
    assert store.add_external_post(external)
    assert not store.add_external_post(external)
    assert store.live_posts("test", NOW) == [external]
    assert external.file_name == "Berlin / Paris"


def test_published_file_wins_over_its_own_status_event(db_path: Path, store: StatusStore) -> None:
    """Listen and publish both learn of a published status, in either order."""
    publication_id = uuid4().hex
    external = replace(make_post(sha256=""), file_path="Caption")
    store.add_external_post(external)
    store.save_views([View("AAA", "1", NOW)])
    store.save_reaction(Reaction("AAA", "1", "💚", NOW))
    store.save_reply(Reply("R1", "AAA", "1", "Hello", NOW))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        store.add_post(make_post(), membership=PublicationMembership(publication_id, 0))
    assert store.live_posts("test", NOW) == [external]

    member = PublicationMembership(publication_id, 1)
    store.add_post(make_post(), membership=member)
    assert not store.add_external_post(external)
    assert store.stats() == [PostStats(make_post(), 1, ("💚",), ("Hello",))]
    assert read_publication_memberships(db_path) == {"AAA": member}


def test_recording_a_published_post_twice_is_an_error(store: StatusStore) -> None:
    store.add_post(make_post())
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        store.add_post(make_post(sha256="other"))


def test_live_posts_cutoff_and_session(store: StatusStore) -> None:
    store.add_post(make_post("OLD", posted_at=NOW - STATUS_LIFETIME_SECONDS))
    store.add_post(make_post("LIVE", posted_at=NOW - STATUS_LIFETIME_SECONDS + 1))
    store.add_post(make_post("OTHER", session="other"))
    assert [post.message_id for post in store.live_posts("test", NOW)] == ["LIVE"]


def test_posts_survive_reopening(tmp_path: Path) -> None:
    with StatusStore(tmp_path / "a.sqlite3") as first:
        first.add_post(make_post())
    with StatusStore(tmp_path / "a.sqlite3") as second:
        assert second.live_posts("test", NOW) == [make_post()]


def test_repeated_view_sync_does_not_duplicate(store: StatusStore) -> None:
    store.add_post(make_post())
    store.save_views([View("AAA", "1", NOW)])
    store.save_views([View("AAA", "1", NOW), View("AAA", "2", NOW)])
    assert store.stats()[0].views == 2


def test_reaction_add_change_remove(store: StatusStore) -> None:
    store.add_post(make_post())
    assert store.save_reaction(Reaction("AAA", "1", "💚", NOW))
    assert store.save_reaction(Reaction("AAA", "1", "😂", NOW + 1))
    assert store.stats()[0].emojis == ("😂",)
    assert store.save_reaction(Reaction("AAA", "1", "", NOW + 2))
    assert store.stats()[0].emojis == ()


def test_reaction_to_unknown_post_is_ignored(store: StatusStore) -> None:
    assert not store.save_reaction(Reaction("NOPE", "1", "💚", NOW))


def test_replies_count_per_message_and_only_once(store: StatusStore) -> None:
    store.add_post(make_post())
    assert store.save_reply(Reply("R1", "AAA", "1", "😂", NOW))
    assert store.save_reply(Reply("R2", "AAA", "1", 'two words, "quoted"', NOW))
    assert not store.save_reply(Reply("R1", "AAA", "1", "😂", NOW))
    assert store.stats()[0].replies == ("😂", 'two words, "quoted"')


def test_reply_to_unknown_post_is_ignored(store: StatusStore) -> None:
    assert not store.save_reply(Reply("R1", "NOPE", "1", "😂", NOW))


def test_stats_counts_are_independent(store: StatusStore) -> None:
    store.add_post(make_post("AAA"))
    store.add_post(make_post("BBB", posted_at=NOW + 1))
    store.save_views([View("AAA", "1", NOW), View("AAA", "2", NOW)])
    for sender in ("1", "2", "3"):
        store.save_reaction(Reaction("AAA", sender, "💚", NOW))
    for reply_id in ("R1", "R2", "R3", "R4"):
        store.save_reply(Reply(reply_id, "AAA", "1", "😂", NOW))
    stats = store.stats()
    assert [(s.post.message_id, s.views, len(s.emojis), len(s.replies)) for s in stats] == [
        ("AAA", 2, 3, 4),
        ("BBB", 0, 0, 0),
    ]


def test_stats_can_be_limited_to_a_session(store: StatusStore) -> None:
    store.add_post(make_post("AAA"))
    store.add_post(make_post("OTHER", session="other"))
    assert [s.post.message_id for s in store.stats("test")] == ["AAA"]
    assert len(store.stats()) == 2


def test_daily_counts_by_utc_day_and_session(store: StatusStore) -> None:
    midnight = NOW - NOW % 86400
    store.add_post(make_post("AAA"))
    store.add_post(make_post("BBB"))
    store.add_post(make_post("OTHER", session="other"))
    store.save_views([View("AAA", "1", midnight - 1), View("AAA", "2", midnight), View("BBB", "1", midnight)])
    store.save_views([View("AAA", "old", midnight - 86401), View("OTHER", "1", midnight)])
    store.save_reaction(Reaction("AAA", "1", "💚", midnight))
    for number, post in enumerate(("AAA", "AAA", "BBB", "OTHER")):
        store.save_reply(Reply(f"R{number}", post, "1", "😂", midnight))
    assert store.daily_counts("test", midnight - 86400) == [
        RunDay("2027-01-14", views=1, likes=0, replies=0),
        RunDay("2027-01-15", views=2, likes=1, replies=3),
    ]


def test_last_posted_takes_the_newest_post_of_the_session(store: StatusStore) -> None:
    store.add_post(make_post("NEW", sha256="a", posted_at=NOW))
    store.add_post(make_post("OLD", sha256="a", posted_at=NOW - 5))
    store.add_post(make_post("B", sha256="b", posted_at=1))
    store.add_post(make_post("OTHER", sha256="c", session="other"))
    assert store.last_posted("test") == {"a": NOW, "b": 1}

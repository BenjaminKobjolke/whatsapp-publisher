from pathlib import Path

from tests.helpers import NOW, make_post
from whatsapp_publisher.constants import STATUS_LIFETIME_SECONDS
from whatsapp_publisher.models import Reaction, View
from whatsapp_publisher.store import StatusStore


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


def test_stats_counts_are_independent(store: StatusStore) -> None:
    store.add_post(make_post("AAA"))
    store.add_post(make_post("BBB", posted_at=NOW + 1))
    store.save_views([View("AAA", "1", NOW), View("AAA", "2", NOW)])
    for sender in ("1", "2", "3"):
        store.save_reaction(Reaction("AAA", sender, "💚", NOW))
    stats = store.stats()
    assert [(s.post.message_id, s.views, len(s.emojis)) for s in stats] == [("AAA", 2, 3), ("BBB", 0, 0)]

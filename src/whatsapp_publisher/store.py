"""SQLite storage of posts, views and reactions."""

import sqlite3
from collections.abc import Iterable
from pathlib import Path
from types import TracebackType

from whatsapp_publisher.constants import STATUS_LIFETIME_SECONDS
from whatsapp_publisher.models import Post, PostStats, Reaction, RunDay, View

_SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    message_id TEXT PRIMARY KEY,
    session TEXT NOT NULL,
    file_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    posted_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS views (
    message_id TEXT NOT NULL REFERENCES posts(message_id),
    viewer TEXT NOT NULL,
    viewed_at INTEGER NOT NULL,
    PRIMARY KEY (message_id, viewer)
);
CREATE TABLE IF NOT EXISTS reactions (
    message_id TEXT NOT NULL REFERENCES posts(message_id),
    sender TEXT NOT NULL,
    emoji TEXT NOT NULL,
    reacted_at INTEGER NOT NULL,
    PRIMARY KEY (message_id, sender)
);
"""
_POST_COLUMNS = "message_id, session, file_path, sha256, posted_at"


class StatusStore:
    def __init__(self, path: Path) -> None:
        self._db = sqlite3.connect(path)
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.executescript(_SCHEMA)
        except sqlite3.Error:
            self._db.close()
            raise

    def __enter__(self) -> "StatusStore":
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        self._db.close()

    def add_post(self, post: Post) -> None:
        with self._db:
            self._db.execute(
                f"INSERT INTO posts ({_POST_COLUMNS}) VALUES (?, ?, ?, ?, ?)",
                (post.message_id, post.session, post.file_path, post.sha256, post.posted_at),
            )

    def live_posts(self, session: str, now: int) -> list[Post]:
        """Return the posts WhatsApp still shows, oldest first."""
        rows = self._db.execute(
            f"SELECT {_POST_COLUMNS} FROM posts WHERE session = ? AND posted_at > ? ORDER BY posted_at, rowid",
            (session, now - STATUS_LIFETIME_SECONDS),
        )
        return [Post(*row) for row in rows]

    def save_views(self, views: Iterable[View]) -> None:
        with self._db:
            self._db.executemany(
                "INSERT INTO views (message_id, viewer, viewed_at) VALUES (?, ?, ?) "
                "ON CONFLICT DO UPDATE SET viewed_at = excluded.viewed_at",
                [(view.message_id, view.viewer, view.viewed_at) for view in views],
            )

    def save_reaction(self, reaction: Reaction) -> bool:
        """Store, change or remove a reaction; False when the post is not ours."""
        known = self._db.execute("SELECT 1 FROM posts WHERE message_id = ?", (reaction.message_id,)).fetchone()
        if known is None:
            return False
        with self._db:
            if reaction.emoji:
                self._db.execute(
                    "INSERT INTO reactions (message_id, sender, emoji, reacted_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT DO UPDATE SET emoji = excluded.emoji, reacted_at = excluded.reacted_at",
                    (reaction.message_id, reaction.sender, reaction.emoji, reaction.reacted_at),
                )
            else:
                self._db.execute(
                    "DELETE FROM reactions WHERE message_id = ? AND sender = ?",
                    (reaction.message_id, reaction.sender),
                )
        return True

    def stats(self, session: str | None = None) -> list[PostStats]:
        """Return the posts of one or all sessions, oldest first, with their views and reactions."""
        rows = self._db.execute(
            f"SELECT {_POST_COLUMNS}, "
            "(SELECT COUNT(*) FROM views v WHERE v.message_id = p.message_id), "
            "(SELECT GROUP_CONCAT(emoji, ' ') FROM reactions r WHERE r.message_id = p.message_id) "
            "FROM posts p WHERE ?1 IS NULL OR session = ?1 ORDER BY posted_at, rowid",
            (session,),
        )
        return [PostStats(Post(*post), views, tuple((emojis or "").split())) for *post, views, emojis in rows]

    def daily_counts(self, session: str, since: int) -> list[RunDay]:
        """Count views and likes per UTC day on which they were given; days without any are missing."""
        rows = self._db.execute(
            "SELECT date(at, 'unixepoch') AS day, SUM(is_view), SUM(NOT is_view) FROM ("
            "SELECT message_id, viewed_at AS at, 1 AS is_view FROM views "
            "UNION ALL SELECT message_id, reacted_at, 0 FROM reactions"
            ") JOIN posts USING (message_id) WHERE session = ? AND at >= ? GROUP BY day ORDER BY day",
            (session, since),
        )
        return [RunDay(*row) for row in rows]

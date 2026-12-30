"""Coordinate publishers and statistics readers independently of receipt writes."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from whatsapp_publisher.errors import PublicationBusyError

_LOCK_SUFFIX = ".publication.sqlite3"
_LOCK_TIMEOUT_SECONDS = 1.0


@contextmanager
def publication_lock(db_path: Path) -> Iterator[None]:
    """Reserve the publication lock until the sidecar connection closes."""
    lock_path = db_path.with_name(db_path.name + _LOCK_SUFFIX)
    with closing(sqlite3.connect(lock_path, timeout=_LOCK_TIMEOUT_SECONDS, isolation_level=None)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            raise PublicationBusyError("The publication lock is busy. Try again shortly.") from error
        yield

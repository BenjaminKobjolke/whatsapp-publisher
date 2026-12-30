"""Post a single image or video, or those of a folder in filename order, as status."""

import tempfile
import time
from collections.abc import Generator, Iterable
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from publisher_library import (
    check_files,
    check_format,
    check_repeat,
    check_size,
    hash_file,
    is_available,
    is_video,
    list_media,
    read_caption,
    reject_repeats,
    report_progress,
    shrink_video,
)

from whatsapp_publisher.app_logger import AppLogger
from whatsapp_publisher.constants import (
    CAPTION_SUFFIX,
    IGNORED_SUFFIXES,
    MAX_FILE_BYTES,
    MAX_VIDEO_SHORT_SIDE_PX,
    STATUS_LIFETIME_SECONDS,
)
from whatsapp_publisher.errors import PublicationBusyError, PublishError, WahaError
from whatsapp_publisher.models import Post, PublicationMembership, SelectedFile
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.waha_client import WahaClient


def _needs_shrinking(path: Path) -> bool:
    """Tell whether the file is a video to shrink; raise when it cannot be posted."""
    check_format(path)
    if is_video(path) and is_available():
        return path.stat().st_size > MAX_FILE_BYTES
    check_size(path, MAX_FILE_BYTES, " (install ffmpeg to have it shrunk)" if is_video(path) else "")
    return False


def _check_file(path: Path) -> tuple[bool, str | None]:
    """Return whether the file needs shrinking, and its own caption."""
    return _needs_shrinking(path), read_caption(path, (CAPTION_SUFFIX,))


class Publisher:
    def __init__(self, client: WahaClient, store: StatusStore, session: str) -> None:
        self._client = client
        self._store = store
        self._session = session

    def select(self, source: Path) -> list[SelectedFile]:
        """List the file, or the files of the folder in posting order, and mark those that were already posted."""
        checked = check_files(list_media(source, IGNORED_SUFFIXES), _check_file)
        last_posted = self._store.last_posted(self._session)
        live_after = int(time.time()) - STATUS_LIFETIME_SECONDS
        seen: set[str] = set()
        selection = []
        for path, (oversized, caption) in checked.items():
            sha256 = hash_file(path)
            already_posted, expired_post_at = check_repeat(sha256, seen, last_posted.get(sha256), live_after)
            selection.append(SelectedFile(path, sha256, already_posted, oversized, expired_post_at, caption))
        return selection

    def publish(
        self, selection: Iterable[SelectedFile], caption: str | None = None, *, again: bool = False
    ) -> Generator[Post, None, None]:
        """Post each new file and yield it once recorded; stop at the first failure to keep the order.

        Videos are shrunk before the first post, so that a failed conversion posts nothing.
        Only the first new file gets the caption. A file with a caption file gets that text instead.
        A file whose earlier post has expired is an error without again, before anything is posted.
        For a multi-file action, each recorded send has a position and the lock stays held until the iterator closes.
        """
        files = [file for file in selection if not file.already_posted]
        if not again:
            reject_repeats((file.path.name, file.expired_post_at) for file in files)
        self._client.require_working()
        with tempfile.TemporaryDirectory() as folder, ExitStack() as publication:
            shrunk = {file.path: Path(folder, file.path.name) for file in files if file.needs_shrinking}
            for source, target in shrunk.items():
                shrink_video(
                    source,
                    target,
                    max_bytes=MAX_FILE_BYTES,
                    max_short_side_px=MAX_VIDEO_SHORT_SIDE_PX,
                    log=AppLogger.info,
                )
            publication_id = None
            if len(files) > 1:
                try:
                    publication.enter_context(self._store.publication_lock())
                except PublicationBusyError as error:
                    raise PublishError(str(error)) from error
                publication_id = uuid4().hex
            for position, file in enumerate(files, start=1):
                text = caption if file.caption is None else file.caption
                try:
                    with report_progress(AppLogger.info, "Sending to WAHA", file=file.path.name):
                        message_id = self._client.post_media(shrunk.get(file.path, file.path), caption=text)
                except WahaError as error:
                    raise PublishError(
                        f"Stopped at {file.path.name}: {error}. The file may be online anyway, "
                        "so check the status on your phone before you run publish again."
                    ) from error
                caption = None
                post = Post(message_id, self._session, str(file.path.resolve()), file.sha256, int(time.time()))
                membership = PublicationMembership(publication_id, position) if publication_id is not None else None
                self._store.add_post(post, membership=membership)
                yield post

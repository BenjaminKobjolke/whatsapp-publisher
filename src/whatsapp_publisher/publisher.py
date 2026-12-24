"""Post a single image or video, or those of a folder in filename order, as status."""

import hashlib
import time
from collections.abc import Iterable, Iterator
from pathlib import Path

from whatsapp_publisher.constants import IGNORED_FILES, MAX_FILE_BYTES, MEDIA_MIMETYPES
from whatsapp_publisher.errors import PublishError, WahaError
from whatsapp_publisher.models import Post, SelectedFile
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.waha_client import WahaClient


def _find_problem(path: Path) -> str | None:
    """Say why WAHA would not accept the file, or None when it can be posted."""
    if path.suffix.lower() not in MEDIA_MIMETYPES:
        return f"format is not supported, only {', '.join(MEDIA_MIMETYPES)}"
    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        return f"too large, {size / 1024**2:.1f} MB of at most {MAX_FILE_BYTES / 1024**2:.1f} MB"
    return None


class Publisher:
    def __init__(self, client: WahaClient, store: StatusStore, session: str) -> None:
        self._client = client
        self._store = store
        self._session = session

    def select(self, source: Path) -> list[SelectedFile]:
        """List the file, or the files of the folder in posting order, and mark those that are already online.

        One file that cannot be posted rejects the whole folder, so that a run does not stop halfway.
        """
        if source.is_file():
            paths = [source]
        elif source.is_dir():
            paths = sorted(
                (
                    path
                    for path in source.iterdir()
                    if path.is_file() and not path.name.startswith(".") and path.name.lower() not in IGNORED_FILES
                ),
                key=lambda path: path.name,
            )
        else:
            raise PublishError(f"Not a file or folder: {source}")
        if not paths:
            raise PublishError(f"No {', '.join(MEDIA_MIMETYPES)} files in {source}")
        problems = [f"{path.name}: {problem}" for path in paths if (problem := _find_problem(path))]
        if problems:
            raise PublishError(f"Nothing was posted. Fix or remove these files: {'; '.join(problems)}")

        seen = {post.sha256 for post in self._store.live_posts(self._session, int(time.time()))}
        selection = []
        for path in paths:
            sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
            selection.append(SelectedFile(path, sha256, already_posted=sha256 in seen))
            seen.add(sha256)
        return selection

    def publish(self, selection: Iterable[SelectedFile]) -> Iterator[Post]:
        """Post each new file and yield it once recorded; stop at the first failure to keep the order."""
        self._client.require_working()
        for file in selection:
            if file.already_posted:
                continue
            try:
                message_id = self._client.post_media(file.path)
            except WahaError as error:
                raise PublishError(
                    f"Stopped at {file.path.name}: {error}. The file may be online anyway, "
                    "so check the status on your phone before you run publish again."
                ) from error
            post = Post(message_id, self._session, str(file.path.resolve()), file.sha256, int(time.time()))
            self._store.add_post(post)
            yield post

"""Post the images of a folder as status, in filename order."""

import hashlib
import time
from collections.abc import Iterable, Iterator
from pathlib import Path

from whatsapp_publisher.constants import IMAGE_MIMETYPES
from whatsapp_publisher.errors import PublishError, WahaError
from whatsapp_publisher.models import Post, SelectedImage
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.waha_client import WahaClient


class Publisher:
    def __init__(self, client: WahaClient, store: StatusStore, session: str) -> None:
        self._client = client
        self._store = store
        self._session = session

    def select(self, folder: Path) -> list[SelectedImage]:
        """List the images in posting order and mark those that are already online."""
        if not folder.is_dir():
            raise PublishError(f"Not a folder: {folder}")
        paths = sorted(
            (path for path in folder.iterdir() if path.is_file() and path.suffix.lower() in IMAGE_MIMETYPES),
            key=lambda path: path.name,
        )
        if not paths:
            raise PublishError(f"No {', '.join(IMAGE_MIMETYPES)} files in {folder}")

        seen = {post.sha256 for post in self._store.live_posts(self._session, int(time.time()))}
        selection = []
        for path in paths:
            sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
            selection.append(SelectedImage(path, sha256, already_posted=sha256 in seen))
            seen.add(sha256)
        return selection

    def publish(self, selection: Iterable[SelectedImage]) -> Iterator[Post]:
        """Post each new image and yield it once recorded; stop at the first failure to keep the order."""
        self._client.require_working()
        for image in selection:
            if image.already_posted:
                continue
            try:
                message_id = self._client.post_image(image.path)
            except WahaError as error:
                raise PublishError(
                    f"Stopped at {image.path.name}: {error}. The image may be online anyway, "
                    "so check the status on your phone before you run publish again."
                ) from error
            post = Post(message_id, self._session, str(image.path.resolve()), image.sha256, int(time.time()))
            self._store.add_post(post)
            yield post

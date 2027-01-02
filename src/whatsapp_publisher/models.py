"""Validated WAHA payloads and the typed values shared by operations and storage."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated, Any

from publisher_library.constants import CAPTION_PREVIEW_CHARS
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from whatsapp_publisher.constants import EVENT_MESSAGE, EVENT_REACTION, STATUS_CHAT


@dataclass(frozen=True)
class Post:
    message_id: str
    session: str
    file_path: str  # a label when the status was posted elsewhere
    sha256: str  # empty when the status was posted elsewhere
    posted_at: int

    @property
    def file_name(self) -> str:
        # A label can contain slashes, which are no folders.
        return Path(self.file_path).name if self.sha256 else self.file_path


@dataclass(frozen=True)
class PublicationMembership:
    """The publication and send position associated with a recorded post."""

    publication_id: str
    position: int


@dataclass(frozen=True)
class View:
    message_id: str
    viewer: str
    viewed_at: int


@dataclass(frozen=True)
class Reaction:
    message_id: str
    sender: str
    emoji: str  # empty when the reaction was withdrawn
    reacted_at: int


@dataclass(frozen=True)
class Reply:
    reply_id: str
    message_id: str  # of the post
    sender: str
    text: str
    replied_at: int


@dataclass(frozen=True)
class OwnStatus:
    """A status of this account, posted by this tool or elsewhere."""

    message_id: str
    label: str
    posted_at: int


@dataclass(frozen=True)
class PostStats:
    post: Post
    views: int
    emojis: tuple[str, ...]
    replies: tuple[str, ...]  # their texts


@dataclass(frozen=True)
class SelectedFile:
    path: Path
    sha256: str
    already_posted: bool
    needs_shrinking: bool
    expired_post_at: int | None = None  # set when the file was posted before, but is no longer online
    caption: str | None = None  # of its caption file, None without one


@dataclass(frozen=True)
class SyncResult:
    synced: int
    failed: int
    views: int  # total over the synced posts


@dataclass(frozen=True)
class RunPost:
    message_id: str
    file_name: str
    file_path: str
    posted_at: str
    views: int
    likes: int
    replies: int | None  # None: unknown


@dataclass(frozen=True)
class PartViews:
    """The aggregate views of one part on one UTC viewing day."""

    date: str
    views: int


@dataclass(frozen=True)
class RunSeries:
    id: str
    position: int
    size: int
    daily: tuple[PartViews, ...]


@dataclass(frozen=True)
class SeriesRunPost(RunPost):
    """A submitted post with the series information required for a marked part."""

    series: RunSeries


@dataclass(frozen=True)
class RunDay:
    date: str
    views: int
    likes: int
    replies: int | None  # None: unknown


@dataclass(frozen=True)
class WhatsappRun:
    """Body of POST /api/v1/whatsapp/runs; the dataclass fields define the wire format."""

    fetched_at: str
    posts: list[RunPost]
    daily: list[RunDay]

    def to_json(self) -> str:
        return json.dumps(asdict(self))


def parse_message_id(raw: Any) -> str:
    """Reduce any WAHA message ID to its bare part.

    The full form is true_status@broadcast_<id>_<participant>. The participant can be @lid in one
    payload and @c.us in another, so only the bare part identifies a message reliably.
    """
    if isinstance(raw, dict):
        raw = raw.get("id")
    if not isinstance(raw, str) or not raw:
        raise ValueError("message ID is missing")
    if "_" not in raw:
        return raw
    parts = raw.split("_")
    if len(parts) < 3 or not parts[2]:
        raise ValueError(f"unexpected message ID: {raw}")
    return parts[2]


def _parse_contact_id(raw: Any) -> Any:
    return raw.get("_serialized") if isinstance(raw, dict) else raw


MessageId = Annotated[str, BeforeValidator(parse_message_id)]
ContactId = Annotated[str, BeforeValidator(_parse_contact_id)]


class SessionInfo(BaseModel):
    status: str


class SentMessage(BaseModel):
    id: MessageId


class _Receipt(BaseModel):
    id: ContactId
    t: int


class _Receipts(BaseModel):
    read: list[_Receipt] | None = None


class _MessageData(BaseModel):
    receipts: _Receipts | None = None


class MessageResponse(BaseModel):
    data: _MessageData = Field(alias="_data")

    def views(self, message_id: str) -> list[View] | None:
        """Return the viewers, or None when WAHA could not look up the receipts."""
        if self.data.receipts is None:
            return None
        return [View(message_id, receipt.id, receipt.t) for receipt in self.data.receipts.read or []]


class _ReactionContent(BaseModel):
    text: str
    message_id: MessageId = Field(alias="messageId")


class _ReactionPayload(BaseModel):
    participant: ContactId
    timestamp: float  # seconds, with a fraction
    reaction: _ReactionContent


class _PrivateModel(BaseModel):
    # Validation errors are logged and must not show the text of private chats.
    model_config = ConfigDict(hide_input_in_errors=True)


class _QuotedMessage(_PrivateModel):
    id: MessageId | None = None


class _MessageType(_PrivateModel):
    type: str | None = None


class _MessagePayload(_PrivateModel):
    id: MessageId
    sender: ContactId = Field(alias="from")
    timestamp: float
    body: str | None = None  # missing for some media
    quoted: _QuotedMessage | None = Field(default=None, alias="replyTo")
    from_me: bool = Field(default=False, alias="fromMe")
    to: ContactId | None = None
    has_media: bool = Field(default=False, alias="hasMedia")
    data: _MessageType | None = Field(default=None, alias="_data")

    def own_status(self) -> OwnStatus | None:
        """Return the status labelled with the start of its text, or None when it is another own message."""
        preview = " ".join((self.body or "").split())[:CAPTION_PREVIEW_CHARS]
        if self.to != STATUS_CHAT or not (self.has_media or preview):
            return None
        kind = f" ({self.data.type})" if self.data and self.data.type else ""
        return OwnStatus(self.id, preview or f"Phone post{kind}", int(self.timestamp))


class _Event(_PrivateModel):
    event: str
    payload: Any = None


def parse_event(message: str | bytes) -> Reaction | Reply | OwnStatus | None:
    """Parse a websocket message; None when it is neither a reaction, a reply nor an own status."""
    event = _Event.model_validate_json(message)
    if event.event == EVENT_REACTION:
        payload = _ReactionPayload.model_validate(event.payload)
        return Reaction(payload.reaction.message_id, payload.participant, payload.reaction.text, int(payload.timestamp))
    if event.event == EVENT_MESSAGE:
        chat = _MessagePayload.model_validate(event.payload)
        if chat.from_me:
            return chat.own_status()
        if chat.quoted and chat.quoted.id:
            return Reply(chat.id, chat.quoted.id, chat.sender, chat.body or "", int(chat.timestamp))
    return None

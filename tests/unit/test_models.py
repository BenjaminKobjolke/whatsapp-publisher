import pytest
from pydantic import ValidationError

from tests.helpers import NOW, reaction_event
from whatsapp_publisher.models import MessageResponse, Reaction, SentMessage, View, parse_message_id, parse_reaction


@pytest.mark.parametrize(
    "raw",
    [
        "AAA",
        "true_status@broadcast_AAA",
        "true_status@broadcast_AAA_9@lid",
        "true_status@broadcast_AAA_49123@c.us",
        {"fromMe": True, "remote": "status@broadcast", "id": "AAA", "_serialized": "true_status@broadcast_AAA_9@lid"},
    ],
)
def test_parse_message_id_ignores_participant_format(raw: object) -> None:
    assert parse_message_id(raw) == "AAA"
    assert SentMessage.model_validate({"id": raw}).id == "AAA"


@pytest.mark.parametrize("raw", [None, "", {}, 5, "true_status@broadcast"])
def test_sent_message_without_usable_id_is_rejected(raw: object) -> None:
    with pytest.raises(ValidationError):
        SentMessage.model_validate({"id": raw})


def test_views_accept_string_and_object_ids() -> None:
    read = [{"id": "1@c.us", "t": NOW}, {"id": {"user": "2", "_serialized": "2@lid"}, "t": NOW + 1}]
    response = MessageResponse.model_validate({"_data": {"receipts": {"read": read}}})
    assert response.views("AAA") == [View("AAA", "1@c.us", NOW), View("AAA", "2@lid", NOW + 1)]


@pytest.mark.parametrize("receipts", [{}, {"read": None}, {"read": []}])
def test_no_viewers(receipts: object) -> None:
    assert MessageResponse.model_validate({"_data": {"receipts": receipts}}).views("AAA") == []


def test_failed_receipt_lookup_is_not_zero_views() -> None:
    assert MessageResponse.model_validate({"_data": {"receipts": None}}).views("AAA") is None
    assert MessageResponse.model_validate({"_data": {}}).views("AAA") is None


def test_parse_reaction() -> None:
    assert parse_reaction(reaction_event()) == Reaction("AAA", "1@c.us", "💚", NOW)


def test_parse_reaction_ignores_other_events() -> None:
    assert parse_reaction('{"event": "session.status", "payload": {}}') is None


def test_parse_reaction_rejects_malformed_payload() -> None:
    with pytest.raises(ValidationError):
        parse_reaction('{"event": "message.reaction", "payload": {}}')

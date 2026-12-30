"""Contract: the JSON this tool submits matches the whatsappSubmitRun request schema."""

import json
from pathlib import Path

import pytest
from statistics_api_supplier.testing import validate_against_contract

from tests.helpers import NOW, make_post
from whatsapp_publisher.models import PublicationMembership, Reaction, Reply, View
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.submitter import build_run

OPENAPI = Path(__file__).parents[2] / "contract" / "openapi.json"


@pytest.mark.skipif(not OPENAPI.exists(), reason="contract/ is not checked out")
@pytest.mark.parametrize("series_enabled", [False, True], ids=["legacy", "series"])
def test_submitted_run_matches_the_contract(store: StatusStore, series_enabled: bool) -> None:
    series_id = "a" * 32
    store.add_post(make_post(), membership=PublicationMembership(series_id, 1))
    store.add_post(make_post("BBB"), membership=PublicationMembership(series_id, 2))
    store.add_post(make_post("single"))
    store.save_views([View("AAA", "1", NOW)])
    store.save_reaction(Reaction("AAA", "1", "💚", NOW))
    store.save_reply(Reply("R1", "AAA", "1", "😂", NOW))
    fetched_at = "2027-01-15T10:00:00+00:00"
    run = (
        build_run(store, "test", fetched_at, series_enabled=True)
        if series_enabled
        else build_run(store, "test", fetched_at)
    )
    payload = json.loads(run.to_json())
    assert len(payload["posts"]) == 3 and payload["daily"]
    assert [post["message_id"] for post in payload["posts"] if "series" in post] == (
        ["AAA", "BBB"] if series_enabled else []
    )
    validate_against_contract(payload, OPENAPI, "whatsappSubmitRun")

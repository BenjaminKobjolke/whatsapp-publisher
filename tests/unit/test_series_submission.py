"""Published series in the supplier payload and deferral during publication."""

import json
import re
import time
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from statistics_api_supplier import StatisticsApiClient, SupplierConfig
from statistics_api_supplier.testing import api_stub

from tests.helpers import make_files, make_post
from whatsapp_publisher.errors import PublishError, SubmitError, WahaError
from whatsapp_publisher.models import PublicationMembership, Reaction, Reply, View
from whatsapp_publisher.publisher import Publisher
from whatsapp_publisher.store import StatusStore
from whatsapp_publisher.submitter import Submitter, build_run
from whatsapp_publisher.waha_client import WahaClient

FETCHED_AT = "2026-12-26T21:00:00+00:00"
BEFORE_MIDNIGHT = "2026-12-24T23:59:59+00:00"
MIDNIGHT = "2026-12-25T00:00:00+00:00"
SERIES_ID = "a" * 32
SUPPLIER_KEY = "test-supplier-key"


def _at(iso_time: str) -> int:
    return int(datetime.fromisoformat(iso_time).timestamp())


def test_wire_adds_only_series_data_and_preserves_raw_totals(store: StatusStore) -> None:
    for position, posted_at in enumerate((BEFORE_MIDNIGHT, BEFORE_MIDNIGHT, MIDNIGHT), start=1):
        store.add_post(
            make_post(str(position), posted_at=_at(posted_at)), membership=PublicationMembership(SERIES_ID, position)
        )
    store.add_post(make_post("history", posted_at=_at(BEFORE_MIDNIGHT)))
    store.add_post(make_post("lone", posted_at=_at(MIDNIGHT)), membership=PublicationMembership("b" * 32, 1))
    for message_id, views in (("1", 40), ("2", 30), ("history", 7)):
        store.save_views([View(message_id, f"viewer-{i}", _at(BEFORE_MIDNIGHT)) for i in range(views)])
    for message_id in ("1", "2"):
        store.save_views([View(message_id, "viewer-40", _at(BEFORE_MIDNIGHT))])
        store.save_views([View(message_id, f"viewer-{i}", _at(MIDNIGHT)) for i in range(40, 50)])
    store.save_reaction(Reaction("1", "private-sender", "heart", _at(BEFORE_MIDNIGHT)))
    store.save_reply(Reply("private-reply-id", "2", "private-sender", "private-text", _at(MIDNIGHT)))

    with store.publication_lock():
        legacy = build_run(store, "test", FETCHED_AT).to_json()
    enabled = build_run(store, "test", FETCHED_AT, series_enabled=True).to_json()
    payload = json.loads(enabled)
    assert set(payload) == {"fetched_at", "posts", "daily"}
    assert [(day["views"], day["likes"], day["replies"]) for day in payload["daily"]] == [
        (77, 1, None),
        (20, 0, 1),
        (0, 0, 0),
    ]
    assert [(post["message_id"], post["views"], post["likes"], post["replies"]) for post in payload["posts"]] == [
        ("1", 50, 1, None),
        ("2", 40, 0, 1),
        ("3", 0, 0, 0),
        ("history", 7, 0, None),
        ("lone", 0, 0, 0),
    ]
    raw_views = {day["date"]: day["views"] for day in payload["daily"]}
    marked_views: Counter[str] = Counter()
    for position, (post, counts) in enumerate(
        zip(payload["posts"][:3], ([40, 10], [30, 10], []), strict=True), start=1
    ):
        part = post.pop("series")
        daily = part["daily"]
        assert part == {
            "id": SERIES_ID,
            "position": position,
            "size": 3,
            "daily": [{"date": date, "views": views} for date, views in zip(raw_views, counts)],
        }
        dates = [day["date"] for day in daily]
        assert dates == sorted(set(dates))
        assert set(dates) <= raw_views.keys()
        assert all(day["views"] > 0 for day in daily)
        assert sum(day["views"] for day in daily) <= post["views"]
        marked_views.update({day["date"]: day["views"] for day in daily})
    assert all(views <= raw_views[date] for date, views in marked_views.items())
    for post in payload["posts"]:
        assert set(post) == {"message_id", "file_name", "file_path", "posted_at", "views", "likes", "replies"}
        assert post["file_name"] == post["file_path"] == "01.jpg"
    first, second, third, history, lone = payload["posts"]
    payload["posts"] = [first, second, history, third, lone]
    assert json.dumps(payload) == legacy
    assert "viewer-" not in enabled and "private-" not in enabled


@pytest.mark.parametrize("trigger", ["post", "view"])
def test_series_includes_every_part_across_cutoff(store: StatusStore, trigger: str) -> None:
    old = _at("2026-11-26T23:59:59+00:00")
    first_day = old + 1
    store.add_post(make_post("first", posted_at=old), membership=PublicationMembership(SERIES_ID, 1))
    store.add_post(
        make_post("last", posted_at=first_day if trigger == "post" else old),
        membership=PublicationMembership(SERIES_ID, 2),
    )
    store.add_post(make_post("old-history", posted_at=old))
    store.save_views([View("old-history", "viewer", first_day)])
    if trigger == "view":
        store.save_views([View("last", "viewer", first_day)])
    legacy = json.loads(build_run(store, "test", FETCHED_AT).to_json())
    enabled = json.loads(build_run(store, "test", FETCHED_AT, series_enabled=True).to_json())

    assert [post["message_id"] for post in legacy["posts"]] == (["last"] if trigger == "post" else [])
    assert all("series" not in post for post in legacy["posts"])
    assert [post["message_id"] for post in enabled["posts"]] == ["first", "last"]
    assert [post["series"]["position"] for post in enabled["posts"]] == [1, 2]
    assert enabled["daily"] == legacy["daily"]
    assert enabled["daily"][0]["views"] == (2 if trigger == "view" else 1)


@pytest.mark.parametrize("finish", ["complete", "failure", "close", "interrupt"])
def test_submit_defers_without_an_upload_then_sends_the_committed_roster(
    store: StatusStore, db_path: Path, images: Path, monkeypatch: pytest.MonkeyPatch, finish: str
) -> None:
    monkeypatch.setattr(time, "time", lambda: _at(MIDNIGHT))
    monkeypatch.setattr("whatsapp_publisher.submitter.fetched_at_now", lambda: FETCHED_AT)
    make_files(images, "1.jpg", "2.jpg", "3.jpg")
    client = MagicMock(spec=WahaClient)
    last_result = {"failure": WahaError("failed send"), "interrupt": KeyboardInterrupt()}.get(finish, "three")
    client.post_media.side_effect = ["one", "two", last_result]
    publisher = Publisher(client, store, "test")
    real_submit_run = StatisticsApiClient.submit_run

    def submit_after_lock_release(api_client: StatisticsApiClient, body: str) -> None:
        with store.publication_lock():
            real_submit_run(api_client, body)

    monkeypatch.setattr(StatisticsApiClient, "submit_run", submit_after_lock_release)
    with (
        api_stub(201, {"stored": True}) as (url, requests),
        StatusStore(db_path) as reader,
        closing(publisher.publish(publisher.select(images))) as posts,
    ):
        next(posts)
        next(posts)
        reader.save_views([View("two", "viewer", _at(MIDNIGHT))])
        submitter = Submitter(SupplierConfig(url, SUPPLIER_KEY), reader, "test", series_enabled=True)
        with pytest.raises(SubmitError, match="publication lock"):
            submitter.submit()
        assert requests == []
        if finish == "complete":
            assert [post.message_id for post in posts] == ["three"]
        elif finish == "close":
            posts.close()
        else:
            with pytest.raises(PublishError if finish == "failure" else KeyboardInterrupt):
                next(posts)
        run = submitter.submit()

    (request,) = requests
    assert request.path == "/api/v1/whatsapp/runs"
    headers = {name.lower(): value for name, value in request.headers.items()}
    assert headers["x-supplier-key"] == SUPPLIER_KEY
    assert headers["content-type"] == "application/json"
    assert request.body == json.loads(run.to_json())
    expected_ids = ["one", "two", "three"] if finish == "complete" else ["one", "two"]
    sent = request.body["posts"]
    assert [part["message_id"] for part in sent] == expected_ids
    series_ids = {part["series"]["id"] for part in sent}
    (series_id,) = series_ids
    assert re.fullmatch(r"[0-9a-f]{32}", series_id)
    assert [part["series"]["position"] for part in sent] == list(range(1, len(expected_ids) + 1))
    assert all(part["series"]["size"] == len(expected_ids) for part in sent)
    assert sent[1]["series"]["daily"] == [{"date": "2026-12-25", "views": 1}]
    assert client.post_media.call_count == (2 if finish == "close" else 3)

"""Typed storage values for a statistics submission and its UTC days."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from whatsapp_publisher.constants import SUBMIT_DAYS
from whatsapp_publisher.models import PartViews, PostStats, PublicationMembership, RunDay


@dataclass(frozen=True)
class SubmissionWindow:
    first_day: date
    last_day: date

    @classmethod
    def from_first_post(cls, today: date, posted_at: int) -> "SubmissionWindow":
        earliest = today - timedelta(days=SUBMIT_DAYS - 1)
        first_post_day = datetime.fromtimestamp(posted_at, UTC).date()
        return cls(max(earliest, first_post_day), today)

    @property
    def start_at(self) -> int:
        return int(datetime.combine(self.first_day, time.min, UTC).timestamp())

    @property
    def end_at(self) -> int:
        return int(datetime.combine(self.last_day + timedelta(days=1), time.min, UTC).timestamp())

    def fill_days(self, daily: Iterable[RunDay]) -> tuple[RunDay, ...]:
        """Include zeros so a withdrawn reaction can lower a previously submitted count."""
        counts = {day.date: day for day in daily}
        dates = (
            (self.first_day + timedelta(days=offset)).isoformat()
            for offset in range((self.last_day - self.first_day).days + 1)
        )
        return tuple(counts.get(day, RunDay(day, 0, 0, 0)) for day in dates)


@dataclass(frozen=True)
class SubmissionSeriesPart:
    membership: PublicationMembership
    size: int
    daily: tuple[PartViews, ...]


@dataclass(frozen=True)
class SubmissionPost:
    stats: PostStats
    series: SubmissionSeriesPart | None = None


@dataclass(frozen=True)
class SubmissionSnapshot:
    posts: tuple[SubmissionPost, ...]
    daily: tuple[RunDay, ...]


def select_submission_posts(
    stats: Iterable[PostStats],
    memberships: dict[str, PublicationMembership],
    part_views: dict[str, list[PartViews]],
    since: int,
) -> tuple[SubmissionPost, ...]:
    """Keep every part of a qualifying publication and preserve its send order."""
    groups: dict[tuple[str, str], list[PostStats]] = {}
    for entry in stats:
        message_id = entry.post.message_id
        membership = memberships.get(message_id)
        key = ("post", message_id) if membership is None else ("publication", membership.publication_id)
        groups.setdefault(key, []).append(entry)

    posts: list[SubmissionPost] = []
    for group in groups.values():
        if len(group) == 1:
            (entry,) = group
            if entry.post.posted_at >= since:
                posts.append(SubmissionPost(entry))
            continue
        if not any(entry.post.posted_at >= since or entry.post.message_id in part_views for entry in group):
            continue

        for entry in sorted(group, key=lambda member: memberships[member.post.message_id].position):
            message_id = entry.post.message_id
            series = SubmissionSeriesPart(memberships[message_id], len(group), tuple(part_views.get(message_id, ())))
            posts.append(SubmissionPost(entry, series))
    return tuple(posts)

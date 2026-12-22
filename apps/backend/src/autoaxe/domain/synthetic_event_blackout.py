"""Point-in-time blackout classification for one pinned, supplied synthetic calendar."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import islice
from typing import Literal

from autoaxe.domain.types import utc_datetime

MAX_CALENDAR_REVISIONS = 1024
MAX_CALENDAR_EVENTS = 1024
MAX_BLACKOUT_SECONDS = 31 * 24 * 60 * 60
_MAX_REVISION = 9_007_199_254_740_991


@dataclass(frozen=True)
class SyntheticScheduledEvent:
    event_id: str
    scheduled_at: datetime


@dataclass(frozen=True)
class SyntheticCalendarRevision:
    """One asserted calendar snapshot, not a patch or a provider receipt."""

    source_id: str
    calendar_id: str
    revision: int
    available_at: datetime
    ingested_at: datetime
    coverage_start: datetime
    coverage_end: datetime
    complete: bool
    events: Sequence[SyntheticScheduledEvent]


@dataclass(frozen=True)
class SyntheticEventBlackoutResult:
    """A schedule finding, not permission to submit an order."""

    status: Literal["BLOCKED", "CLEAR", "UNKNOWN"]
    revision: int | None
    blocking_event_ids: tuple[str, ...]


def _id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value):
        raise ValueError("invalid synthetic calendar identifier")
    return str.__str__(value)


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("timezone-aware calendar datetime required")
    if type(value) is not datetime:
        value = datetime.combine(datetime.date(value), datetime.timetz(value))
    try:
        return utc_datetime(value)
    except OverflowError as exc:
        raise ValueError("calendar timestamp outside UTC datetime range") from exc


def _bounded[T](rows: Sequence[T], limit: int, name: str) -> Iterator[T]:
    if not isinstance(rows, Sequence) or isinstance(rows, str | bytes | bytearray):
        raise ValueError(f"calendar {name} must be an ordered sequence")
    for index, row in enumerate(islice(rows, limit + 1)):
        if index == limit:
            raise ValueError(f"calendar {name} exceeds fixture bound")
        yield row


def classify_synthetic_event_blackout(
    *,
    source_id: str,
    calendar_id: str,
    cutoff: datetime,
    before_seconds: int,
    after_seconds: int,
    revisions: Sequence[SyntheticCalendarRevision],
) -> SyntheticEventBlackoutResult:
    """Use the latest exact-pin snapshot known at the decision instant.

    Known active events block even if the coverage edge leaves other event times
    unknown. Absence is evidence only on a complete calendar whose coverage
    encloses the entire candidate interval. An incomplete newer snapshot is
    never replaced by an older complete one.
    """
    pins = _id(source_id), _id(calendar_id)
    cut = _utc(cutoff)
    for seconds in (before_seconds, after_seconds):
        if type(seconds) is not int or not 0 <= seconds <= MAX_BLACKOUT_SECONDS:
            raise ValueError("blackout duration must be a bounded nonnegative integer")
    if not (before_seconds or after_seconds):
        raise ValueError("blackout window must have nonzero duration")
    left, right = -timedelta(seconds=after_seconds), timedelta(seconds=before_seconds)

    known: dict[int, SyntheticCalendarRevision] = {}
    for row in _bounded(revisions, MAX_CALENDAR_REVISIONS, "revisions"):
        if not isinstance(row, SyntheticCalendarRevision):
            raise ValueError("synthetic calendar revision required")
        if (
            not isinstance(row.source_id, str)
            or not isinstance(row.calendar_id, str)
            or (str.__str__(row.source_id), str.__str__(row.calendar_id)) != pins
        ):
            continue
        if _utc(row.available_at) > cut or _utc(row.ingested_at) > cut:
            continue
        version = row.revision
        if type(version) is not int or not 1 <= version <= _MAX_REVISION:
            raise ValueError("invalid visible synthetic calendar revision")
        if version in known:
            raise ValueError("duplicate visible synthetic calendar revision")
        known[version] = row
    if not known:
        return SyntheticEventBlackoutResult("UNKNOWN", None, ())
    version = max(known)
    selected = known[version]
    if type(selected.complete) is not bool:
        raise ValueError("calendar snapshot completeness must be an explicit bool")
    if not selected.complete:
        return SyntheticEventBlackoutResult("UNKNOWN", version, ())

    start, end = _utc(selected.coverage_start), _utc(selected.coverage_end)
    if start >= end:
        raise ValueError("calendar event-time coverage must be nonempty")
    seen: set[str] = set()
    active: list[str] = []
    for event in _bounded(selected.events, MAX_CALENDAR_EVENTS, "events"):
        if not isinstance(event, SyntheticScheduledEvent):
            raise ValueError("synthetic scheduled event required")
        event_id = _id(event.event_id)
        if event_id in seen:
            raise ValueError("duplicate scheduled event identifier")
        seen.add(event_id)
        when = _utc(event.scheduled_at)
        if not start <= when < end:
            raise ValueError("scheduled event outside snapshot coverage")
        # Invert [event-before, event+after) around cut without datetime overflow.
        if left < when - cut <= right:
            active.append(event_id)
    if active:
        return SyntheticEventBlackoutResult("BLOCKED", version, tuple(sorted(active)))
    if start - cut <= left and right < end - cut:
        return SyntheticEventBlackoutResult("CLEAR", version, ())
    return SyntheticEventBlackoutResult("UNKNOWN", version, ())

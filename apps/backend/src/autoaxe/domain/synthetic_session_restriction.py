"""Combine a reviewed fixture session and a synthetic economic blackout at one cut."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from autoaxe.domain import workflow_calendar
from autoaxe.domain.synthetic_event_blackout import (
    SyntheticCalendarRevision,
    SyntheticEventBlackoutResult,
    _id,
    _utc,
    classify_synthetic_event_blackout,
)

VenueStatus = Literal["OPEN", "CLOSED", "UNKNOWN"]
RestrictionStatus = Literal["BLOCKED", "CLEAR", "UNKNOWN"]


@dataclass(frozen=True)
class SyntheticSessionRestrictionResult:
    """Retain both independent findings; CLEAR is not permission to place an order."""

    status: RestrictionStatus
    venue_status: VenueStatus
    venue_version: str
    economic: SyntheticEventBlackoutResult


def _venue(cut: datetime, version: str) -> VenueStatus:
    if version != workflow_calendar.XNYS_VERSION:
        return "UNKNOWN"
    try:
        day = cut.astimezone(workflow_calendar.NY).date()
    except OverflowError:
        return "UNKNOWN"
    # Do not extrapolate beyond the local-date horizon reviewed for this pin.
    if not 2024 <= day.year <= 2028:
        return "UNKNOWN"
    session = workflow_calendar.bounds(day, version)
    if session is not None and session[0] <= cut < session[1]:
        return "OPEN"
    return "CLOSED"


def classify_synthetic_session_restriction(
    *,
    venue_version: str,
    source_id: str,
    calendar_id: str,
    cutoff: datetime,
    before_seconds: int,
    after_seconds: int,
    revisions: Sequence[SyntheticCalendarRevision],
) -> SyntheticSessionRestrictionResult:
    """Classify raw fixture evidence, never substituting a calendar or a cached verdict."""
    version, cut = _id(venue_version), _utc(cutoff)
    venue = _venue(cut, version)
    economic = classify_synthetic_event_blackout(
        source_id=source_id,
        calendar_id=calendar_id,
        cutoff=cut,
        before_seconds=before_seconds,
        after_seconds=after_seconds,
        revisions=revisions,
    )
    status: RestrictionStatus
    if venue == "CLOSED" or economic.status == "BLOCKED":
        status = "BLOCKED"
    elif venue == "UNKNOWN" or economic.status == "UNKNOWN":
        status = "UNKNOWN"
    else:
        status = "CLEAR"
    return SyntheticSessionRestrictionResult(status, venue, version, economic)

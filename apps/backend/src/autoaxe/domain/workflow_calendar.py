"""Pinned regular-session cycle clock for the fixture evaluator.

Use the reviewed US equity seed and the NYSE Group's published 2027–2028
schedule (confirmed 2026-11-29 as covering XNYS as well as ARCA).
https://ir.theice.com/press/news-details/2025/NYSE-Group-Announces-2026-2027-and-2028-Holiday-and-Early-Closings-Calendar/
Do not extrapolate holidays, use environment overrides or roll versions
forward implicitly. Legacy fixture-1 remains limited to 2024–2026.
"""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from autoaxe.domain.equity_calendar import ARCA_VERSION, CALENDAR_VERSION, ReviewedCalendar, _base
from autoaxe.domain.stock_groups import Model, Time

NY = ZoneInfo("America/New_York")
XNYS_VERSION = "xnys_regular_2024_2028_reviewed_20261129"
SUPPORTED_VERSIONS = frozenset({CALENDAR_VERSION, "fixture-1", XNYS_VERSION})
_CALENDAR = ReviewedCalendar(_base())


class Cycle(Model):
    first_open: Time
    last_close: Time


def bounds(day: date, version: str) -> tuple[datetime, datetime] | None:
    if version not in SUPPORTED_VERSIONS:
        raise ValueError("unverified workflow calendar version")
    # NYSE Group's release explicitly covers both XNYS and ARCA. Keep the
    # earlier instrument-specific versions unchanged in the market domain.
    schedule = _CALENDAR.year("QLD", day)
    if schedule.version != CALENDAR_VERSION and not (
        version == XNYS_VERSION and schedule.version == ARCA_VERSION
    ):
        raise ValueError("workflow calendar coverage exhausted")
    close = _CALENDAR.close("QLD", day)
    if close is None:
        return None
    opening = datetime.combine(day, time(9, 30), tzinfo=NY).astimezone(UTC)
    return opening, close


def in_regular_session(at: datetime, version: str) -> bool:
    session = bounds(at.astimezone(NY).date(), version)
    return bool(session and session[0] <= at < session[1])


def new_cycle(start: datetime, days: int, version: str) -> Cycle:
    """Find first eligible session, count the requested sessions inclusively."""
    day = start.astimezone(NY).date()
    opening: datetime | None = None
    remaining = days
    # A fixed bound is independent of user-provided time gaps.
    for _ in range(800):
        session = bounds(day, version)
        if session is not None and start < session[1]:
            opening = opening or session[0]
            remaining -= 1
            if remaining == 0:
                return Cycle(first_open=opening, last_close=session[1])
        day += timedelta(days=1)
    raise ValueError("workflow cycle outside supported horizon")


def business_expiry(start: datetime, days: int, version: str, cycle: Cycle) -> datetime:
    """Inclusive attainment session, capped at the current pinned cycle close."""
    if not 1 <= days <= 250 or not in_regular_session(start, version):
        raise ValueError("business expiry requires a valid attainment session")
    day = start.astimezone(NY).date()
    final_day = cycle.last_close.astimezone(NY).date()
    for _ in range(800):
        if day > final_day:
            return cycle.last_close
        session = bounds(day, version)
        if session is not None:
            days -= 1
            if days == 0 or session[1] >= cycle.last_close:
                return min(session[1], cycle.last_close)
        day += timedelta(days=1)
    raise ValueError("business expiry outside supported horizon")


def advance(
    cycle: Cycle | None, epoch: int, at: datetime, days: int, version: str
) -> tuple[Cycle, int, bool]:
    """Catch up every missed cycle; [open, close) excludes the close boundary."""
    current = cycle or new_cycle(at, days, version)
    for _ in range(800):
        if at < current.last_close:
            session = bounds(at.astimezone(NY).date(), version)
            active = bool(at >= current.first_open and session and session[0] <= at < session[1])
            return current, epoch, active
        epoch += 1
        current = new_cycle(current.last_close, days, version)
    raise ValueError("too many missed workflow cycles")

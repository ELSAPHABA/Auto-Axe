"""Describe close activity in explicitly covered synthetic seven-day UTC buckets."""

import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

from autoaxe.domain.realized_equity import MAX_TRADES
from autoaxe.domain.types import utc_datetime
from autoaxe.domain.weekly_realized_returns import (
    MAX_WEEKS,
    WeeklyRealizedReturn,
    WeeklyRealizedReturns,
)

CloseActivityStatus = Literal["ACTIVE", "CONFIRMED_IDLE", "UNKNOWN"]


@dataclass(frozen=True)
class WeeklyCloseActivity:
    """One left-exclusive, right-inclusive interval; unknown has no close count."""

    start_at: datetime
    end_at: datetime
    status: CloseActivityStatus
    trade_count: int | None


@dataclass(frozen=True)
class WeeklyCloseActivityReport:
    """Runs count consecutive weeks of the same status, zero if absent."""

    currency: str
    weeks: tuple[WeeklyCloseActivity, ...]
    active_count: int
    confirmed_idle_count: int
    unknown_count: int
    longest_active_run: int
    longest_confirmed_idle_run: int
    longest_unknown_run: int


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("weekly interval requires timezone-aware datetimes")
    try:
        return utc_datetime(value)
    except OverflowError as exc:
        raise ValueError("weekly timestamp outside UTC datetime range") from exc


def summarize_weekly_close_activity(*, returns: WeeklyRealizedReturns) -> WeeklyCloseActivityReport:
    """Count completed synthetic trades, not open positions or time in the market.

    Validate the calendar and close-count evidence used by this projection,
    not valuation or the provenance of fixture assertions. Incomplete weeks
    disclose no count and interrupt active and idle runs. Later complete weeks
    have known close activity even if the equity chain cannot be restored.
    """
    if (
        not isinstance(returns, WeeklyRealizedReturns)
        or not isinstance(returns.currency, str)
        or not re.fullmatch(r"[A-Z]{3}", returns.currency)
        or not isinstance(returns.weeks, tuple)
        or not 1 <= len(returns.weeks) <= MAX_WEEKS
    ):
        raise ValueError("invalid synthetic weekly report")

    timeline: list[WeeklyCloseActivity] = []
    counts: Counter[CloseActivityStatus] = Counter()
    longest: Counter[CloseActivityStatus] = Counter()
    previous_end: datetime | None = None
    previous_status: CloseActivityStatus | None = None
    run_length = disclosed_closes = 0
    for row in returns.weeks:
        if not isinstance(row, WeeklyRealizedReturn) or type(row.complete) is not bool:
            raise ValueError("an explicit synthetic week is required")
        start, end = _utc(row.start_at), _utc(row.end_at)
        if end - start != timedelta(days=7) or (previous_end is not None and start != previous_end):
            raise ValueError("weekly intervals must be contiguous seven-day UTC periods")
        count = row.trade_count
        status: CloseActivityStatus
        if not row.complete:
            if count is not None or row.net is not None:
                raise ValueError("incomplete weeks must not disclose settled close evidence")
            status = "UNKNOWN"
        else:
            if type(count) is not int or not 0 <= count <= MAX_TRADES - disclosed_closes:
                raise ValueError("complete-week close count invalid or above synthetic trade cap")
            if not isinstance(row.net, Decimal) or not row.net.is_finite():
                raise ValueError("complete week requires finite net")
            if count == 0 and not row.net.is_zero():
                raise ValueError("a complete week with no closes cannot have nonzero net")
            disclosed_closes += count
            status = "ACTIVE" if count else "CONFIRMED_IDLE"
        counts[status] += 1
        run_length = run_length + 1 if previous_status == status else 1
        longest[status] = max(longest[status], run_length)
        timeline.append(WeeklyCloseActivity(start, end, status, count))
        previous_end, previous_status = end, status

    return WeeklyCloseActivityReport(
        currency=returns.currency,
        weeks=tuple(timeline),
        active_count=counts["ACTIVE"],
        confirmed_idle_count=counts["CONFIRMED_IDLE"],
        unknown_count=counts["UNKNOWN"],
        longest_active_run=longest["ACTIVE"],
        longest_confirmed_idle_run=longest["CONFIRMED_IDLE"],
        longest_unknown_run=longest["UNKNOWN"],
    )

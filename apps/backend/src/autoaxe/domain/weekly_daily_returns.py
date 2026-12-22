"""Five synthetic close-to-close returns, all using one Friday knowledge cutoff."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from autoaxe.domain.synthetic_weekly_sharpe import _decimal, _report_context
from autoaxe.domain.weekly_cumulative_return import (
    ReturnStatus,
    WeeklyCumulativeReturn,
    _admit,
    build_weekly_cumulative_return,
)
from autoaxe.domain.weekly_dataset import MAX_DATASET_ROWS, _bounded
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.domain.workflow_calendar import bounds


@dataclass(frozen=True)
class DailyCloseReturn:
    day: date
    prior_close_at: datetime | None
    current_close_at: datetime | None
    prior_fix: PriceFix | None
    current_fix: PriceFix | None
    status: ReturnStatus
    reason: str | None
    return_exact: Fraction | None
    return_ratio: Decimal | None


@dataclass(frozen=True)
class WeeklyDailyReturns:
    weekly: WeeklyCumulativeReturn
    days: tuple[DailyCloseReturn, ...]
    compounded_return_exact: Fraction | None


def _leg(
    day: date,
    prior_at: datetime,
    current_at: datetime,
    prior: PriceFix | None,
    current: PriceFix | None,
) -> DailyCloseReturn:
    reason: str | None
    exact: Fraction | None = None
    if prior is None:
        reason = "both_closes_unavailable" if current is None else "prior_close_unavailable"
    elif current is None:
        reason = "current_close_unavailable"
    elif (prior.currency, prior.adjustment, prior.generation) != (
        current.currency,
        current.adjustment,
        current.generation,
    ):
        reason = "price_basis_mismatch"
    else:
        reason = None
        exact = Fraction(current.price) / Fraction(prior.price) - 1
    return DailyCloseReturn(
        day,
        prior_at,
        current_at,
        prior,
        current,
        "AVAILABLE" if reason is None else "UNKNOWN",
        reason,
        exact,
        _decimal(exact, _report_context()) if exact is not None else None,
    )


def build_weekly_daily_returns(
    *, series_id: str, anchor: WeeklyAnchor, rows: Sequence[PriceFix]
) -> WeeklyDailyReturns:
    """Keep the independent weekly return even if some adjacent daily evidence is absent.

    All ratios are unitless. There is no carry-forward, partial-week product or
    fallback to another session, series or price basis.
    """
    # Read the caller's tape only once; S54 and the interior legs see the same snapshot.
    tape = _bounded(rows, MAX_DATASET_ROWS, "price rows")
    weekly = build_weekly_cumulative_return(series_id=series_id, anchor=anchor, rows=tape)
    weekdays = tuple(weekly.anchor.friday - timedelta(days=i) for i in range(4, -1, -1))
    if weekly.prior_close_at is None or weekly.current_close_at is None:
        gated = tuple(
            DailyCloseReturn(day, None, None, None, None, weekly.status, weekly.reason, None, None)
            for day in weekdays
        )
        return WeeklyDailyReturns(weekly, gated, None)

    # The two scheduled endpoints certify that S54 passed all calendar/pre-close gates.
    # Resolve only Monday through Thursday. Friday and the prior week's last session
    # must use the very same selected fixes as the independently computed S54 return.
    middle: list[datetime] = []
    for day in weekdays[:-1]:
        session = bounds(day, weekly.calendar_version)
        if session is None:
            raise ValueError("inconsistent weekly calendar for daily returns")
        middle.append(session[1])
    by_event: dict[datetime, list[PriceFix]] = {event: [] for event in middle}
    for row in tape:
        if row.series_id == series_id and row.event_at in by_event:
            by_event[row.event_at].append(row)
    times = (weekly.prior_close_at, *middle, weekly.current_close_at)
    fixes = (
        weekly.prior_fix,
        *(_admit(by_event, event, series_id, weekly.anchor.cutoff) for event in middle),
        weekly.current_fix,
    )
    days = tuple(
        _leg(day, times[i], times[i + 1], fixes[i], fixes[i + 1]) for i, day in enumerate(weekdays)
    )
    ratios = tuple(d.return_exact for d in days if d.return_exact is not None)
    if len(ratios) != len(days):
        return WeeklyDailyReturns(weekly, days, None)
    factor = Fraction(1)
    for ratio in ratios:
        factor *= 1 + ratio
    compounded = factor - 1
    if compounded != weekly.return_exact:
        raise ValueError("daily return product differs from its independent weekly endpoints")
    return WeeklyDailyReturns(weekly, days, compounded)

"""Compose a frozen report for a bounded, supplied synthetic close tape."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from itertools import islice
from typing import Literal

from autoaxe.domain.realized_equity import (
    MAX_TRADES,
    RealizedEquity,
    RealizedTrade,
    summarize_realized_equity,
)
from autoaxe.domain.realized_payoff import RealizedPayoff, summarize_realized_payoff
from autoaxe.domain.synthetic_weekly_sharpe import WeeklySharpe, summarize_weekly_sharpe
from autoaxe.domain.types import utc_datetime
from autoaxe.domain.weekly_close_activity import (
    WeeklyCloseActivityReport,
    summarize_weekly_close_activity,
)
from autoaxe.domain.weekly_realized_returns import (
    MAX_WEEKS,
    WeekCoverage,
    WeeklyRealizedReturn,
    WeeklyRealizedReturns,
    summarize_weekly_realized_returns,
)

RealizedReportStatus = Literal["COMPLETE", "INCOMPLETE_COVERAGE"]


@dataclass(frozen=True)
class CoverageGap:
    """One unconfirmed left-exclusive, right-inclusive interval in UTC."""

    start_at: datetime
    end_at: datetime


@dataclass(frozen=True)
class SyntheticRealizedReport:
    """Supplied realized closes only; COMPLETE describes coverage, not every metric."""

    currency: str
    start_at: datetime
    end_at: datetime
    opening_balance: Decimal
    status: RealizedReportStatus
    gaps: tuple[CoverageGap, ...]
    trade_log: tuple[RealizedTrade, ...]
    weekly_returns: WeeklyRealizedReturns
    weekly_sharpe: WeeklySharpe
    close_activity: WeeklyCloseActivityReport
    equity: RealizedEquity | None
    payoff: RealizedPayoff | None


def _snapshot[T](
    values: Sequence[T], limit: int, name: str, copy_row: Callable[[T], T]
) -> tuple[T, ...]:
    if not isinstance(values, Sequence) or isinstance(values, str | bytes | bytearray):
        raise ValueError(f"{name} must be an ordered sequence")
    snapshot: list[T] = []
    for value in islice(values, limit + 1):
        if len(snapshot) == limit:
            raise ValueError(f"{name} exceeds synthetic report cap of {limit}")
        snapshot.append(copy_row(value))
    return tuple(snapshot)


def _fixture_time(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("timezone-aware fixture timestamp required")
    if type(value) is not datetime:
        # Retain microseconds and fold while discarding any subclass metadata.
        value = datetime.combine(datetime.date(value), datetime.timetz(value))
    try:
        return utc_datetime(value)
    except OverflowError as exc:
        raise ValueError("fixture timestamp outside the UTC datetime range") from exc


def _fixture_decimal(value: Decimal) -> Decimal:
    if not isinstance(value, Decimal):
        raise ValueError("fixture amount or rate must be a Decimal")
    return Decimal(value)


def _fixture_currency(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("fixture currency must be text")
    return str.__str__(value)


def _copy_coverage(row: WeekCoverage) -> WeekCoverage:
    if not isinstance(row, WeekCoverage):
        raise ValueError("each week requires explicit fixture coverage")
    return WeekCoverage(_fixture_time(row.end_at), row.complete)


def _copy_trade(row: RealizedTrade) -> RealizedTrade:
    if not isinstance(row, RealizedTrade):
        raise ValueError("trade log requires completed synthetic trade results")
    return RealizedTrade(
        _fixture_time(row.closed_at), _fixture_currency(row.currency), _fixture_decimal(row.net)
    )


def _covered_trades(
    weeks: tuple[WeeklyRealizedReturn, ...], trades: tuple[RealizedTrade, ...]
) -> tuple[RealizedTrade, ...]:
    """Project an already validated tape onto complete buckets, without reordering."""
    visible: list[RealizedTrade] = []
    week_index = 0
    for trade in trades:
        while trade.closed_at > weeks[week_index].end_at:
            week_index += 1
        if weeks[week_index].complete:
            visible.append(trade)
    return tuple(visible)


def summarize_synthetic_realized_report(
    *,
    start_at: datetime,
    opening_balance: Decimal,
    currency: str,
    coverage: Sequence[WeekCoverage],
    trades: Sequence[RealizedTrade],
    weekly_risk_free: Decimal,
    periods_per_year: int,
) -> SyntheticRealizedReport:
    """Use one bounded fixture snapshot for all panels; no valuation or persistence.

    A gap withholds both full-period panels. Only complete-week closes enter the
    emitted trade log, while incomplete intervals stay visible even when no
    subset of closes was supplied. A close at a cutoff belongs to the interval
    ending there. Fixture rows are copied by declared values, not subclass fields.
    """
    start_at = _fixture_time(start_at)
    opening_balance = _fixture_decimal(opening_balance)
    currency = _fixture_currency(currency)
    weekly_risk_free = _fixture_decimal(weekly_risk_free)
    covered_weeks = _snapshot(coverage, MAX_WEEKS, "coverage", _copy_coverage)
    tape = _snapshot(trades, MAX_TRADES, "trades", _copy_trade)
    weekly = summarize_weekly_realized_returns(
        start_at=start_at,
        opening_balance=opening_balance,
        currency=currency,
        coverage=covered_weeks,
        trades=tape,
    )
    sharpe = summarize_weekly_sharpe(
        returns=weekly,
        weekly_risk_free=weekly_risk_free,
        periods_per_year=periods_per_year,
    )
    activity = summarize_weekly_close_activity(returns=weekly)
    gaps = tuple(CoverageGap(row.start_at, row.end_at) for row in weekly.weeks if not row.complete)
    start = weekly.weeks[0].start_at
    equity: RealizedEquity | None = None
    payoff: RealizedPayoff | None = None
    if gaps:
        trade_log = _covered_trades(weekly.weeks, tape)
    else:
        trade_log = tape
        equity = summarize_realized_equity(
            initial_at=start,
            initial_balance=opening_balance,
            currency=currency,
            trades=tape,
        )
        payoff = summarize_realized_payoff(currency=currency, trades=tape)
    return SyntheticRealizedReport(
        currency=currency,
        start_at=start,
        end_at=weekly.weeks[-1].end_at,
        opening_balance=opening_balance,
        status="INCOMPLETE_COVERAGE" if gaps else "COMPLETE",
        gaps=gaps,
        trade_log=trade_log,
        weekly_returns=weekly,
        weekly_sharpe=sharpe,
        close_activity=activity,
        equity=equity,
        payoff=payoff,
    )

"""Build synthetic realized-return buckets on consecutive seven-day UTC intervals."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    Inexact,
    InvalidOperation,
    Overflow,
)
from itertools import islice

from autoaxe.domain.realized_equity import MAX_TRADES, RealizedTrade
from autoaxe.domain.types import utc_datetime

MAX_WEEKS = 256
_WEEK = timedelta(days=7)


def _time(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("timezone-aware fixture timestamp required")
    try:
        return utc_datetime(value)
    except OverflowError as exc:
        raise ValueError("fixture timestamp outside the UTC datetime range") from exc


def _validate_opening(balance: Decimal) -> None:
    if not isinstance(balance, Decimal) or not balance.is_finite() or balance <= 0:
        raise ValueError("opening balance must be a positive finite Decimal")
    # Admit the same magnitude and scale as S20 realized amounts.
    exponent = balance.as_tuple().exponent
    if not isinstance(exponent, int) or exponent < -512 or balance.adjusted() > 260:
        raise ValueError("opening balance exceeds realized amount bounds")


@dataclass(frozen=True)
class WeekCoverage:
    """Fixture assertion about completeness for the period ending at end_at."""

    end_at: datetime
    complete: bool

    def __post_init__(self) -> None:
        if not isinstance(self.complete, bool):
            raise ValueError("week coverage must be an explicit bool")
        object.__setattr__(self, "end_at", _time(self.end_at))


@dataclass(frozen=True)
class WeeklyRealizedReturn:
    """One left-exclusive, right-inclusive week; None means unknown or undefined."""

    start_at: datetime
    end_at: datetime
    complete: bool
    trade_count: int | None
    net: Decimal | None
    opening_balance: Decimal | None
    ending_balance: Decimal | None
    return_fraction: Decimal | None


@dataclass(frozen=True)
class WeeklyRealizedReturns:
    """A single-currency ordered synthetic report, not a marked equity series."""

    currency: str
    weeks: tuple[WeeklyRealizedReturn, ...]


def summarize_weekly_realized_returns(
    *,
    start_at: datetime,
    opening_balance: Decimal,
    currency: str,
    coverage: Sequence[WeekCoverage],
    trades: Sequence[RealizedTrade],
) -> WeeklyRealizedReturns:
    """Use explicitly covered seven-day UTC periods, without sorting or filling gaps.

    Incomplete periods suppress even a supplied subset of closes and break the
    balance chain. Later complete periods still have their own net and count
    but cannot restore a known balance. Nonpositive known openings still
    accumulate net changes; only positive known openings define a return.
    """
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("invalid fixture currency")
    start = _time(start_at)
    _validate_opening(opening_balance)
    if not isinstance(coverage, Sequence):
        raise ValueError("coverage must be an ordered sequence")
    weeks = tuple(islice(coverage, MAX_WEEKS + 1))
    if not 1 <= len(weeks) <= MAX_WEEKS:
        raise ValueError(f"coverage requires 1 to {MAX_WEEKS} weeks")

    end = start
    for week in weeks:
        if not isinstance(week, WeekCoverage):
            raise ValueError("each week requires explicit fixture coverage")
        if week.end_at - end != _WEEK:
            raise ValueError("coverage ends must be consecutive seven-day UTC cuts")
        end = week.end_at

    if not isinstance(trades, Sequence) or isinstance(trades, str | bytes | bytearray):
        raise ValueError("trades must be an ordered sequence")

    # At most 1024 admitted trade amounts and an opening amount, each within
    # adjusted exponent 260 and exponent -512; 1024 digits preserve exact sums.
    exact = Context(
        prec=1024,
        rounding=ROUND_HALF_EVEN,
        Emin=-999_999,
        Emax=999_999,
        clamp=0,
        flags=[],
        traps=[Inexact, InvalidOperation, Overflow],
    )
    totals = [Decimal(0)] * len(weeks)
    counts = [0] * len(weeks)
    previous = start
    week_index = 0
    for index, trade in enumerate(islice(trades, MAX_TRADES + 1)):
        if index == MAX_TRADES:
            raise ValueError(f"at most {MAX_TRADES} realized trades are supported")
        if not isinstance(trade, RealizedTrade):
            raise ValueError("weekly returns require completed synthetic trade results")
        if trade.currency != currency:
            raise ValueError("trade currency differs from report currency")
        if trade.closed_at <= previous:
            raise ValueError("realized trade close times must strictly increase after start")
        if trade.closed_at > end:
            raise ValueError("realized trade close time after final coverage cut")
        previous = trade.closed_at
        while trade.closed_at > weeks[week_index].end_at:
            week_index += 1
        if weeks[week_index].complete:
            totals[week_index] = exact.add(totals[week_index], trade.net)
            counts[week_index] += 1

    report = Context(
        prec=34,
        rounding=ROUND_HALF_EVEN,
        Emin=-999_999,
        Emax=999_999,
        clamp=0,
        flags=[],
        traps=[DivisionByZero, InvalidOperation, Overflow],
    )
    rows: list[WeeklyRealizedReturn] = []
    left = start
    balance: Decimal | None = opening_balance
    for week, total, count in zip(weeks, totals, counts, strict=True):
        before = balance if week.complete else None
        net = total if week.complete else None
        ending = return_fraction = None
        if before is not None and net is not None:
            ending = exact.add(before, net)
            if before > 0:
                return_fraction = report.divide(net, before)
        rows.append(
            WeeklyRealizedReturn(
                start_at=left,
                end_at=week.end_at,
                complete=week.complete,
                trade_count=count if week.complete else None,
                net=net,
                opening_balance=before,
                ending_balance=ending,
                return_fraction=return_fraction,
            )
        )
        left = week.end_at
        balance = ending
    return WeeklyRealizedReturns(currency, tuple(rows))

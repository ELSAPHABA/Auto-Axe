"""Track realized balances and drawdowns for supplied synthetic closed trades only."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    Inexact,
    InvalidOperation,
    Overflow,
)
from fractions import Fraction
from itertools import islice

from autoaxe.domain.types import utc_datetime

MAX_TRADES = 1024
_MIN_EXPONENT = -512
_MAX_ADJUSTED = 260


def _currency(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z]{3}", value):
        raise ValueError("invalid fixture currency")


def _time(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("timezone-aware fixture timestamp required")
    try:
        return utc_datetime(value)
    except OverflowError as exc:
        raise ValueError("fixture timestamp outside the UTC datetime range") from exc


def _amount(value: Decimal, name: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")
    if value.is_zero():
        return Decimal(0)
    exponent = value.as_tuple().exponent
    if (
        not isinstance(exponent, int)
        or exponent < _MIN_EXPONENT
        or value.adjusted() > _MAX_ADJUSTED
    ):
        raise ValueError(f"{name} exceeds realized amount bounds")
    return value


@dataclass(frozen=True)
class RealizedTrade:
    """Fixture-provided close time and signed net quote-currency result, after costs."""

    closed_at: datetime
    currency: str
    net: Decimal

    def __post_init__(self) -> None:
        _currency(self.currency)
        object.__setattr__(self, "closed_at", _time(self.closed_at))
        object.__setattr__(self, "net", _amount(self.net, "net"))


@dataclass(frozen=True)
class EquityPoint:
    """The opening balance or balance immediately after a supplied close."""

    at: datetime
    balance: Decimal


@dataclass(frozen=True)
class Drawdown:
    """A running peak and later trough, with exact loss amount and relative fraction."""

    peak_at: datetime
    trough_at: datetime
    peak_balance: Decimal
    trough_balance: Decimal
    amount: Decimal
    fraction: Decimal


@dataclass(frozen=True)
class RealizedEquity:
    """Ordered realized-only points and independently selected drawdown extrema."""

    currency: str
    points: tuple[EquityPoint, ...]
    max_absolute_drawdown: Drawdown
    max_relative_drawdown: Drawdown


@dataclass(frozen=True)
class _Decline:
    peak: EquityPoint
    trough: EquityPoint
    amount: Decimal

    def report(self, context: Context) -> Drawdown:
        return Drawdown(
            peak_at=self.peak.at,
            trough_at=self.trough.at,
            peak_balance=self.peak.balance,
            trough_balance=self.trough.balance,
            amount=self.amount,
            fraction=context.divide(self.amount, self.peak.balance),
        )


def summarize_realized_equity(
    *,
    initial_at: datetime,
    initial_balance: Decimal,
    currency: str,
    trades: Sequence[RealizedTrade],
) -> RealizedEquity:
    """Add already-net synthetic results at strictly increasing UTC closes.

    No open positions, valuation, or external time evidence is modeled.
    Equal highs and equal drawdowns keep the earliest attained point or pair.
    With no decline, both extrema are zero at the opening point. A negative
    realized balance can imply a relative drawdown greater than one.
    """
    _currency(currency)
    opening = EquityPoint(_time(initial_at), _amount(initial_balance, "initial balance"))
    if opening.balance <= 0:
        raise ValueError("initial balance must be positive")
    if not isinstance(trades, Sequence) or isinstance(trades, str | bytes | bytearray):
        raise ValueError("trades must be an ordered sequence")
    closed = tuple(islice(trades, MAX_TRADES + 1))
    if len(closed) > MAX_TRADES:
        raise ValueError(f"at most {MAX_TRADES} realized trades are supported")

    # S18/S19 net amounts can be products and sums of bounded fill amounts.
    # Up to 1024 sums from adjusted exponent 260 and exponent -512 need fewer
    # than 800 places; trap inexact amount arithmetic rather than rounding.
    exact = Context(
        prec=1024,
        rounding=ROUND_HALF_EVEN,
        Emin=-999_999,
        Emax=999_999,
        clamp=0,
        flags=[],
        traps=[Inexact, InvalidOperation, Overflow],
    )
    points = [opening]
    peak = opening
    largest_absolute = largest_relative = _Decline(opening, opening, Decimal(0))
    largest_fraction = Fraction(0)
    for trade in closed:
        if not isinstance(trade, RealizedTrade):
            raise ValueError("realized equity requires completed synthetic trade results")
        if trade.currency != currency:
            raise ValueError("trade currency differs from initial balance currency")
        previous = points[-1]
        if trade.closed_at <= previous.at:
            raise ValueError("realized trade close times must strictly increase after opening")
        point = EquityPoint(trade.closed_at, exact.add(previous.balance, trade.net))
        points.append(point)
        if point.balance > peak.balance:
            peak = point
        elif point.balance < peak.balance:
            amount = exact.subtract(peak.balance, point.balance)
            decline = _Decline(peak, point, amount)
            if amount > largest_absolute.amount:
                largest_absolute = decline
            fraction = Fraction(amount) / Fraction(peak.balance)
            if fraction > largest_fraction:
                largest_relative = decline
                largest_fraction = fraction

    # Compare the true ratios above; round only the two selected ratios here.
    report = Context(
        prec=34,
        rounding=ROUND_HALF_EVEN,
        Emin=-999_999,
        Emax=999_999,
        clamp=0,
        flags=[],
        traps=[DivisionByZero, InvalidOperation, Overflow],
    )
    return RealizedEquity(
        currency=currency,
        points=tuple(points),
        max_absolute_drawdown=largest_absolute.report(report),
        max_relative_drawdown=largest_relative.report(report),
    )

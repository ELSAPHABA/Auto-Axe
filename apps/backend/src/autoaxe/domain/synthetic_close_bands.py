"""Offline synthetic close MACD and Bollinger bands on actual S84 evidence.

MACD uses a declared contiguous seed, not a sliding or implicit history.
Bollinger uses an independent contiguous 20-close suffix. Every output is
in price units except population variance (squared price units). There is
no source fallback, provider, order, or trading decision.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from math import isqrt
from typing import Literal

from autoaxe.domain.synthetic_close_indicators import (
    CloseIndicatorEvidence,
    MetricStatus,
    SyntheticCloseIndicators,
    derive_synthetic_close_indicators,
)
from autoaxe.domain.synthetic_weekly_sharpe import _decimal, _report_context, _sqrt34
from autoaxe.domain.weekly_preprocessing import PriceBasis
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.domain.workflow_calendar import XNYS_VERSION

BandName = Literal[
    "MACD_LINE",
    "MACD_SIGNAL",
    "MACD_HISTOGRAM",
    "BOLLINGER_MEAN",
    "BOLLINGER_VARIANCE",
    "BOLLINGER_STDDEV",
    "BOLLINGER_LOWER",
    "BOLLINGER_UPPER",
]
_State = tuple[MetricStatus, str | None]


@dataclass(frozen=True)
class CloseBandValue:
    """An available irrational value has a Decimal34 view but no rational exact value."""

    name: BandName
    status: MetricStatus
    reason: str | None
    value_exact: Fraction | None
    value: Decimal | None
    required_sessions: tuple[date, ...]


@dataclass(frozen=True)
class SyntheticCloseBands:
    close_indicators: SyntheticCloseIndicators
    macd: tuple[CloseBandValue, ...]
    bollinger: tuple[CloseBandValue, ...]


def _support(
    points: tuple[CloseIndicatorEvidence, ...], minimum: int, gate: _State | None
) -> _State:
    if gate is not None:
        return gate
    if len(points) < minimum:
        return "WARMUP", "insufficient_declared_history"
    for point in points:
        if point.status != "AVAILABLE":
            return "UNKNOWN", point.reason
    return "AVAILABLE", None


def _value(
    name: BandName,
    state: _State,
    points: tuple[CloseIndicatorEvidence, ...],
    exact: Fraction | None = None,
    shown: Decimal | None = None,
) -> CloseBandValue:
    if exact is not None:
        shown = _decimal(exact, _report_context())
    return CloseBandValue(name, *state, exact, shown, tuple(point.session for point in points))


def _prices(points: tuple[CloseIndicatorEvidence, ...]) -> tuple[Fraction, ...]:
    prices = tuple(Fraction(point.fix.price) for point in points if point.fix is not None)
    if len(prices) != len(points):
        raise ValueError("inconsistent available close proof")
    return prices


def _ema(prices: tuple[Fraction, ...], period: int) -> tuple[Fraction, ...]:
    seed = sum(prices[:period], Fraction(0)) / period
    alpha = Fraction(2, period + 1)
    values = [seed]
    for price in prices[period:]:
        values.append((1 - alpha) * values[-1] + alpha * price)
    return tuple(values)


def _macd(
    history: tuple[CloseIndicatorEvidence, ...], gate: _State | None
) -> tuple[CloseBandValue, ...]:
    line_state = _support(history, 26, gate)
    signal_state = _support(history, 34, gate)
    line = signal = hist = None
    if line_state[0] == "AVAILABLE":
        prices = _prices(history)
        fast, slow = _ema(prices, 12), _ema(prices, 26)
        # The first slow EMA corresponds to close 26, i.e. fast index 14.
        lines = tuple(f - s for f, s in zip(fast[14:], slow, strict=True))
        line = lines[-1]
        if signal_state[0] == "AVAILABLE":
            signal = _ema(lines, 9)[-1]
            hist = line - signal
    return (
        _value("MACD_LINE", line_state, history, line),
        _value("MACD_SIGNAL", signal_state, history, signal),
        _value("MACD_HISTOGRAM", signal_state, history, hist),
    )


def _rational_root(square: Fraction) -> Fraction | None:
    n, d = isqrt(square.numerator), isqrt(square.denominator)
    return Fraction(n, d) if n * n == square.numerator and d * d == square.denominator else None


def _band_side(mean: Fraction, square: Fraction, threshold: Fraction, *, upper: bool) -> Fraction:
    """Sign of mean +/- sqrt(square) minus threshold, with rational operations."""
    delta = threshold - mean
    if upper:
        return Fraction(1) if delta <= 0 else square - delta * delta
    return Fraction(-1) if delta >= 0 else delta * delta - square


def _rounded_band(mean: Fraction, square: Fraction, estimate: Decimal, *, upper: bool) -> Decimal:
    """Verify the 34-digit rounding interval with exact squared-midpoint tests.

    Called only for irrational roots: an exact rational midpoint cannot tie.
    The guarded estimate only proposes a candidate; no estimate is returned
    unless the exact band is inside that candidate's nearest-rounding interval.
    """
    context = _report_context()
    candidate = context.plus(estimate)
    for _ in range(2):
        prev = context.next_minus(candidate)
        next_ = context.next_plus(candidate)
        lo = (Fraction(prev) + Fraction(candidate)) / 2
        hi = (Fraction(next_) + Fraction(candidate)) / 2
        if _band_side(mean, square, lo, upper=upper) < 0:
            candidate = prev
        elif _band_side(mean, square, hi, upper=upper) > 0:
            candidate = next_
        else:
            return candidate
    raise ArithmeticError("guarded synthetic band outside verified rounding interval")


def _bollinger(
    points: tuple[CloseIndicatorEvidence, ...], gate: _State | None
) -> tuple[CloseBandValue, ...]:
    state = _support(points, 20, gate)
    names: tuple[BandName, ...] = (
        "BOLLINGER_MEAN",
        "BOLLINGER_VARIANCE",
        "BOLLINGER_STDDEV",
        "BOLLINGER_LOWER",
        "BOLLINGER_UPPER",
    )
    if state[0] != "AVAILABLE":
        return tuple(_value(name, state, points) for name in names)

    prices = _prices(points)
    mean = sum(prices, Fraction(0)) / 20
    variance = sum(((p - mean) ** 2 for p in prices), Fraction(0)) / 20
    sd = _rational_root(variance)
    if sd is not None:
        exact = (mean, variance, sd, mean - 2 * sd, mean + 2 * sd)
        return tuple(_value(name, state, points, x) for name, x in zip(names, exact, strict=True))

    # Irrational bands must not subtract a rounded mean and standard
    # deviation: a tiny signed lower band can suffer total cancellation.
    # Rationalize the lower estimate using an exact rational numerator.
    square = 4 * variance
    guard = _report_context()
    guard.prec = 1200
    upper = guard.add(_decimal(mean, guard), guard.sqrt(_decimal(square, guard)))
    lower = guard.divide(_decimal(mean * mean - square, guard), upper)
    return (
        _value("BOLLINGER_MEAN", state, points, mean),
        _value("BOLLINGER_VARIANCE", state, points, variance),
        _value("BOLLINGER_STDDEV", state, points, shown=_sqrt34(variance, negative=False)),
        _value(
            "BOLLINGER_LOWER", state, points, shown=_rounded_band(mean, square, lower, upper=False)
        ),
        _value(
            "BOLLINGER_UPPER", state, points, shown=_rounded_band(mean, square, upper, upper=True)
        ),
    )


def derive_synthetic_close_bands(
    *,
    basis: PriceBasis,
    seed_start: date,
    target_session: date,
    as_of: datetime,
    rows: tuple[PriceFix, ...],
    calendar_version: str = XNYS_VERSION,
) -> SyntheticCloseBands:
    """Reuse one actual S84 result, including its reviewed calendar and close proof.

    MACD12/26 uses SMA initialization then exact EMA recurrence, with a
    separate SMA-seeded signal9. Bollinger20 uses population variance and
    two standard deviations; irrational views are rounded to Decimal34
    with exact rational rounding-interval checks.
    """
    source = derive_synthetic_close_indicators(
        basis=basis,
        seed_start=seed_start,
        target_session=target_session,
        as_of=as_of,
        rows=rows,
        calendar_version=calendar_version,
    )
    history = source.history
    gate = None
    if not history or (
        source.target_close_at is not None and source.as_of < source.target_close_at
    ):
        # The S84 calendar/target-close gate is shared by every metric. An
        # ordinary RSI missing/seed status is NOT a gate for this suffix.
        gate = source.rsi14.status, source.rsi14.reason
    return SyntheticCloseBands(source, _macd(history, gate), _bollinger(history[-20:], gate))

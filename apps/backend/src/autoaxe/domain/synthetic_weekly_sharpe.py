"""Sharpe on complete, explicitly covered synthetic closed-trade weeks only."""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, DivisionByZero, InvalidOperation, Overflow
from fractions import Fraction
from math import isqrt
from typing import Literal

from autoaxe.domain.realized_equity import MAX_TRADES
from autoaxe.domain.types import utc_datetime
from autoaxe.domain.weekly_realized_returns import (
    MAX_WEEKS,
    WeeklyRealizedReturn,
    WeeklyRealizedReturns,
)

SharpeStatus = Literal[
    "OK", "INCOMPLETE_COVERAGE", "NONPOSITIVE_OPENING", "INSUFFICIENT_WEEKS", "ZERO_VARIANCE"
]


@dataclass(frozen=True)
class WeeklySharpe:
    """Ratios use sample SD and the explicit weekly risk-free rate; displayed at 34 digits."""

    currency: str
    week_count: int
    weekly_risk_free: Decimal
    periods_per_year: int
    status: SharpeStatus
    mean_excess_return: Decimal | None
    sample_variance: Decimal | None
    weekly_sharpe: Decimal | None
    annualized_sharpe: Decimal | None


def _report_context() -> Context:
    return Context(
        prec=34,
        rounding=ROUND_HALF_EVEN,
        Emin=-999_999,
        Emax=999_999,
        clamp=0,
        flags=[],
        traps=[InvalidOperation, Overflow, DivisionByZero],
    )


def _decimal(value: Fraction, context: Context) -> Decimal:
    return context.divide(Decimal(value.numerator), Decimal(value.denominator))


def _sqrt34(square: Fraction, *, negative: bool) -> Decimal:
    """Round the nonnegative rational's root once, including exact half-even midpoints."""
    if not square:
        return Decimal(0)
    n, d = square.numerator, square.denominator
    order = Decimal(n).adjusted() - Decimal(d).adjusted()
    if n * 10 ** max(-order, 0) < d * 10 ** max(order, 0):
        order -= 1
    # floor(log10(sqrt(square))) = floor(floor(log10(square)) / 2).
    unit = order // 2 - 33
    n *= 10 ** max(-2 * unit, 0)
    d *= 10 ** max(2 * unit, 0)
    coefficient = isqrt(n // d)
    midpoint = (2 * coefficient + 1) ** 2 * d
    if 4 * n > midpoint or (4 * n == midpoint and coefficient % 2):
        coefficient += 1
    if coefficient == 10**34:
        coefficient //= 10
        unit += 1
    return Decimal((int(negative), tuple(map(int, str(coefficient))), unit))


def _money(value: Decimal | None) -> Decimal:
    """Bounds cover S22's sums of up to 1,024 trades and the opening amount."""
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("finite weekly money required")
    if value.is_zero():
        return Decimal(0)
    exp = value.as_tuple().exponent
    if not isinstance(exp, int) or exp < -512 or value.adjusted() > 264:
        raise ValueError("weekly money outside fixture bounds")
    return value


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("weekly interval requires timezone-aware datetimes")
    try:
        return utc_datetime(value)
    except OverflowError as exc:
        raise ValueError("weekly timestamp outside UTC datetime range") from exc


def _cohort(ledger: WeeklyRealizedReturns, context: Context) -> tuple[list[Fraction], SharpeStatus]:
    """Validate S22 row evidence before deciding whether the whole cohort is scoreable."""
    if (
        not isinstance(ledger, WeeklyRealizedReturns)
        or not isinstance(ledger.currency, str)
        or not re.fullmatch(r"[A-Z]{3}", ledger.currency)
        or not isinstance(ledger.weeks, tuple)
        or len(ledger.weeks) > MAX_WEEKS
    ):
        raise ValueError("invalid synthetic weekly report")

    rates: list[Fraction] = []
    previous_end: datetime | None = None
    previous_balance: Decimal | None = None
    gap = nonpositive = False
    trade_count = 0
    for row in ledger.weeks:
        if not isinstance(row, WeeklyRealizedReturn) or type(row.complete) is not bool:
            raise ValueError("an explicit synthetic week is required")
        start, end = _utc(row.start_at), _utc(row.end_at)
        if end - start != timedelta(days=7) or (previous_end is not None and start != previous_end):
            raise ValueError("weekly intervals must be contiguous seven-day UTC periods")
        previous_end = end
        evidence = (
            row.trade_count,
            row.net,
            row.opening_balance,
            row.ending_balance,
            row.return_fraction,
        )
        if not row.complete:
            if any(item is not None for item in evidence):
                raise ValueError("incomplete weeks must not report settled data")
            gap = True
            continue
        if type(row.trade_count) is not int or row.trade_count < 0:
            raise ValueError("invalid complete-week trade count")
        trade_count += row.trade_count
        if trade_count > MAX_TRADES:
            raise ValueError("weekly ledger exceeds synthetic trade cap")
        net = _money(row.net)
        if row.trade_count == 0 and not net.is_zero():
            raise ValueError("empty complete week cannot report nonzero net")
        if gap:
            if any(item is not None for item in evidence[2:]):
                raise ValueError("a missing balance cannot be restored by a later week")
            continue
        opening, ending = _money(row.opening_balance), _money(row.ending_balance)
        if previous_balance is not None and opening != previous_balance:
            raise ValueError("weekly opening must equal the previous close")
        if Fraction(opening) + Fraction(net) != Fraction(ending):
            raise ValueError("settled weekly balances do not reconcile")
        previous_balance = ending
        if opening <= 0:
            if row.return_fraction is not None:
                raise ValueError("nonpositive opening cannot support a return")
            nonpositive = True
            continue
        rate = Fraction(net) / Fraction(opening)
        # Validate the derived display, but never feed it into the moments.
        shown = row.return_fraction
        if (
            not isinstance(shown, Decimal)
            or not shown.is_finite()
            or shown != _decimal(rate, context)
        ):
            raise ValueError("displayed weekly return inconsistent with cash evidence")
        rates.append(rate)

    if gap:
        return rates, "INCOMPLETE_COVERAGE"
    if nonpositive:
        return rates, "NONPOSITIVE_OPENING"
    return rates, "INSUFFICIENT_WEEKS" if len(rates) < 2 else "OK"


def summarize_weekly_sharpe(
    *, returns: WeeklyRealizedReturns, weekly_risk_free: Decimal, periods_per_year: int
) -> WeeklySharpe:
    """Equal-weight weekly excess returns; annual multiplier is sqrt(periods_per_year).

    Neither the risk-free rate nor the convention for annualization is inferred.
    There is no market valuation, source verification, external action or treatment
    of an unknown week as a zero. Positive closing balances are not required:
    the return denominator is the known positive opening balance of that week.
    """
    if not isinstance(weekly_risk_free, Decimal) or not weekly_risk_free.is_finite():
        raise ValueError("weekly risk-free policy requires a finite Decimal")
    exp = weekly_risk_free.as_tuple().exponent
    if not weekly_risk_free.is_zero() and (
        weekly_risk_free.copy_abs() > 1 or not isinstance(exp, int) or exp < -128
    ):
        raise ValueError("weekly risk-free policy exceeds fixture bounds")
    if type(periods_per_year) is not int or not 1 <= periods_per_year <= 366:
        raise ValueError("periods per year must be an integer from 1 to 366")
    policy = Decimal(0) if weekly_risk_free.is_zero() else weekly_risk_free
    context = _report_context()
    rates, status = _cohort(returns, context)
    n = len(returns.weeks)
    mean_value = variance_value = weekly = annual = None
    if status == "OK":
        # Shift the mean by the constant risk-free rate; variance is shift invariant.
        # Sum first and second moments exactly. Do not subtract rounded mean returns.
        total = sum(rates, Fraction(0))
        mean = total / n - Fraction(policy)
        squares = sum((rate * rate for rate in rates), Fraction(0))
        variance = (n * squares - total * total) / (n * (n - 1))
        mean_value, variance_value = _decimal(mean, context), _decimal(variance, context)
        if variance:
            squared_ratio = mean * mean / variance
            weekly = _sqrt34(squared_ratio, negative=mean < 0)
            annual = _sqrt34(periods_per_year * squared_ratio, negative=mean < 0)
        else:
            status = "ZERO_VARIANCE"
    return WeeklySharpe(
        returns.currency,
        n,
        policy,
        periods_per_year,
        status,
        mean_value,
        variance_value,
        weekly,
        annual,
    )

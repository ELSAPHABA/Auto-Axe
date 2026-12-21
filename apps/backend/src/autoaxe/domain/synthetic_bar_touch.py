"""Classify only what a supplied, completed synthetic OHLC bar can establish."""

from decimal import Decimal
from typing import Literal

from autoaxe.domain.types import decimal_string

BarTouchStatus = Literal["LOWER_FIRST", "UPPER_FIRST", "AMBIGUOUS", "NO_TOUCH"]


def _price(value: Decimal, name: str) -> Decimal:
    if not isinstance(value, Decimal):
        raise ValueError(f"{name} must be a positive finite Decimal")
    number = Decimal(value)
    if not number.is_finite() or number <= 0:
        raise ValueError(f"{name} must be a positive finite Decimal")
    try:
        decimal_string(number)
    except ValueError as exc:
        raise ValueError(f"{name} exceeds fixture decimal bounds") from exc
    # Keep the original Decimal value: fixed-point display can exceed the input
    # width at an admitted exponent, and no arithmetic is needed here.
    return number


def classify_synthetic_bar_touch(
    *,
    open: Decimal,
    high: Decimal,
    low: Decimal,
    close: Decimal,
    lower: Decimal,
    upper: Decimal,
) -> BarTouchStatus:
    """Compare a completed bar to two preselected boundaries, inclusively.

    Opening already at or beyond a boundary identifies the first supplied
    observation, not an intrabar fill, boundary price, or prior-bar crossing.
    With an interior opening, extrema prove the sides reached, not their
    order. The close is part of the bar-shape validation, not a tie-breaker.
    """
    opening = _price(open, "open")
    maximum = _price(high, "high")
    minimum = _price(low, "low")
    ending = _price(close, "close")
    lower = _price(lower, "lower")
    upper = _price(upper, "upper")
    if not (minimum <= opening <= maximum and minimum <= ending <= maximum):
        raise ValueError("inconsistent synthetic OHLC")
    if lower >= upper:
        raise ValueError("lower boundary must be strictly below upper boundary")

    if opening <= lower:
        return "LOWER_FIRST"
    if opening >= upper:
        return "UPPER_FIRST"
    reached_lower, reached_upper = minimum <= lower, maximum >= upper
    if reached_lower and reached_upper:
        return "AMBIGUOUS"
    if reached_lower:
        return "LOWER_FIRST"
    if reached_upper:
        return "UPPER_FIRST"
    return "NO_TOUCH"

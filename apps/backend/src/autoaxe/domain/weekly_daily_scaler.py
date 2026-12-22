"""Train-only population scaling of synthetic five-day return vectors."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from autoaxe.domain.synthetic_weekly_sharpe import _decimal, _report_context, _sqrt34
from autoaxe.domain.weekly_daily_feature_fold import (
    Basis,
    WeeklyDailyFeatureFold,
    WeeklyDailyTrainRow,
    build_weekly_daily_feature_fold,
)
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_research import PriceFix, Target

SCALER_VERSION = "weekly-daily-population-scaler-v1"
MAX_RATIONAL_BITS = 32_768
type GlobalReason = Literal["no_training_rows", "training_numeric_limit"]
type RowReason = Literal["no_training_rows", "training_numeric_limit", "validation_numeric_limit"]


@dataclass(frozen=True)
class DailyScaleColumn:
    mean_exact: Fraction
    variance_exact: Fraction  # population variance, divisor n
    scale: Decimal  # report only; 1 for a constant training column


@dataclass(frozen=True)
class WeeklyDailyScaler:
    version: str
    fit_at: datetime
    basis: Basis
    n_train: int
    columns: tuple[DailyScaleColumn, ...]  # Monday through Friday


@dataclass(frozen=True)
class ScaledDailyRow:
    anchor: WeeklyAnchor
    z: tuple[Decimal, ...] | None
    reason: RowReason | None


@dataclass(frozen=True)
class WeeklyDailyScaling:
    fold: WeeklyDailyFeatureFold
    fit: WeeklyDailyScaler | None
    train: tuple[ScaledDailyRow, ...]
    validation: tuple[ScaledDailyRow, ...]
    reason: GlobalReason | None


class _NumericLimit(Exception):
    """A reduced rational exceeds this synthetic calculation's declared bound."""


def _guard(value: Fraction) -> Fraction:
    if (
        value.numerator.bit_length() > MAX_RATIONAL_BITS
        or value.denominator.bit_length() > MAX_RATIONAL_BITS
    ):
        raise _NumericLimit
    return value


def _column(train: tuple[WeeklyDailyTrainRow, ...], i: int) -> DailyScaleColumn:
    total, squares = Fraction(0), Fraction(0)
    for row in train:  # S56 fixes chronological order, including for intermediate bounds.
        x = _guard(row.x[i])
        total = _guard(total + x)
        squares = _guard(squares + _guard(x * x))
    mean = _guard(total / len(train))
    moment2 = _guard(squares / len(train))
    variance = _guard(moment2 - _guard(mean * mean))
    scale = _sqrt34(variance, negative=False) if variance else Decimal(1)
    return DailyScaleColumn(mean, variance, scale)


def _transform(
    x: tuple[Fraction, ...], columns: tuple[DailyScaleColumn, ...]
) -> tuple[Decimal, ...]:
    values: list[Decimal] = []
    for raw, c in zip(x, columns, strict=True):
        delta = _guard(_guard(raw) - c.mean_exact)
        if not c.variance_exact:
            # Unit scale: validation may differ from this constant training value.
            values.append(_decimal(delta, _report_context()))
        else:
            squared_z = _guard(_guard(delta * delta) / c.variance_exact)
            values.append(_sqrt34(squared_z, negative=delta < 0))
    return tuple(values)


def _abstain(fold: WeeklyDailyFeatureFold, reason: GlobalReason) -> WeeklyDailyScaling:
    return WeeklyDailyScaling(
        fold,
        None,
        tuple(ScaledDailyRow(r.anchor, None, reason) for r in fold.train),
        tuple(ScaledDailyRow(r.anchor, None, reason) for r in fold.validation),
        reason,
    )


def prepare_weekly_daily_scaling(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: Sequence[WeeklyAnchor],
    rows: Sequence[PriceFix],
) -> WeeklyDailyScaling:
    """Freeze five exact train-only column moments; use one final Decimal34 projection.

    Preserve the raw S56 fold and reasons. Validation cannot change training statistics.
    This fits a numeric transform, not a predictive model.
    """
    fold = build_weekly_daily_feature_fold(
        series_id=series_id, target=target, plan=plan, anchors=anchors, rows=rows
    )
    if not fold.train:
        return _abstain(fold, "no_training_rows")
    if fold.basis is None:
        raise ValueError("admitted training rows require a daily feature basis")
    try:
        columns = tuple(_column(fold.train, i) for i in range(5))
        train = tuple(ScaledDailyRow(r.anchor, _transform(r.x, columns), None) for r in fold.train)
    except _NumericLimit:
        return _abstain(fold, "training_numeric_limit")
    fit = WeeklyDailyScaler(
        SCALER_VERSION, fold.window.fit_at, fold.basis, len(fold.train), columns
    )
    validation: list[ScaledDailyRow] = []
    for r in fold.validation:
        try:
            z = _transform(r.x, columns)
        except _NumericLimit:
            validation.append(ScaledDailyRow(r.anchor, None, "validation_numeric_limit"))
        else:
            validation.append(ScaledDailyRow(r.anchor, z, None))
    return WeeklyDailyScaling(fold, fit, train, tuple(validation), None)

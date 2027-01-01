"""Prepare one synthetic development fold's inputs without fitting a logistic model."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from math import isfinite
from typing import Literal

from autoaxe.domain.synthetic_weekly_sharpe import _report_context
from autoaxe.domain.types import utc_datetime
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_correlation import _development_pairs
from autoaxe.domain.weekly_fold import ValidationWeek, WeeklyAnchor, build_weekly_fold
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_preprocessing import (
    WeeklyPreprocessing,
    _basis,
    fit_weekly_preprocessing,
    transform_weekly_validation,
)
from autoaxe.domain.weekly_research import PriceFix, Target
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

LogisticInputReason = Literal[
    "insufficient_training_rows",
    "single_training_class",
    "constant_training_feature",
    "unsupported_projection",
]


@dataclass(frozen=True)
class WeeklyLogisticTrainRow:
    anchor: WeeklyAnchor
    feature_ref: str
    label_refs: tuple[str, str]
    known_at: datetime
    x: float
    y: int


@dataclass(frozen=True)
class WeeklyLogisticValidationRow:
    """Only the feature is available; there is no validation target field."""

    anchor: WeeklyAnchor
    feature_ref: str
    x: float | None
    reason: Literal["unsupported_projection"] | None


@dataclass(frozen=True)
class WeeklyLogisticInputs:
    series_id: str
    target: Target
    window: BaselineWindow
    holdout_start: datetime
    n_train: int
    n_validation: int
    preprocessing: WeeklyPreprocessing | None
    train: tuple[WeeklyLogisticTrainRow, ...]
    validation: tuple[WeeklyLogisticValidationRow, ...]
    reason: LogisticInputReason | None


def _validation_features(
    series_id: str,
    target: Target,
    window: BaselineWindow,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
) -> tuple[ValidationWeek, ...]:
    candidates = tuple(a for a in anchors if window.fit_at <= a.cutoff < window.validation_end)
    closes = {
        session[1] for a in candidates if (session := bounds(a.friday, XNYS_VERSION)) is not None
    }
    # A validation Monday outcome is not even offered to the fold builder.
    tape = tuple(
        r
        for r in rows
        if r.series_id == series_id
        and r.event_at in closes
        and r.available_at < window.validation_end
        and r.ingested_at < window.validation_end
    )
    return build_weekly_fold(
        series_id, target, candidates, tape, window.fit_at, window.validation_end
    ).validation


def _project(value: Decimal) -> float | None:
    if not value.is_finite():
        return None
    try:
        projected = float(value)
    except OverflowError:
        return None
    if not isfinite(projected) or (projected == 0 and not value.is_zero()):
        return None
    return projected


def _validation_projection(fitted: WeeklyPreprocessing, candidate: ValidationWeek) -> float | None:
    """Apply the same frozen transform and binary64 admission to one Friday."""
    try:
        scaled_close = transform_weekly_validation(fitted, (candidate,))[0].scaled_close
        return _project(scaled_close) if scaled_close is not None else None
    except ArithmeticError:
        return None


def prepare_development_logistic_inputs(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
) -> WeeklyLogisticInputs:
    """Freeze ordered train-only standardized inputs; do not fit, predict or score."""
    window, train, prices, returns = _development_pairs(
        series_id=series_id, target=target, plan=plan, anchors=anchors, rows=rows
    )
    validation = _validation_features(series_id, target, window, anchors, rows)
    if train and any(_basis(v.feature) != _basis(train[0].feature) for v in validation):
        raise ValueError("validation price basis differs from training")

    def abstain(reason: LogisticInputReason) -> WeeklyLogisticInputs:
        return WeeklyLogisticInputs(
            series_id,
            target,
            window,
            plan.holdout_start,
            len(train),
            len(validation),
            None,
            (),
            (),
            reason,
        )

    if len(train) < 2:
        return abstain("insufficient_training_rows")
    labels = tuple(int(value > 0) for value in returns)
    if len(set(labels)) == 1:
        return abstain("single_training_class")
    if len(set(prices)) == 1:
        return abstain("constant_training_feature")

    fitted = fit_weekly_preprocessing(train, window.fit_at)
    if fitted.mean is None or fitted.scale is None:
        raise ValueError("missing training preprocessing statistics")
    # Distinct floats can still all be shifted: a large price offset can round
    # away a meaningful part of the S10 mean. Admit at most 2^-48 in z units.
    exact_mean = sum(prices, Fraction()) / len(prices)
    if abs(Fraction(fitted.mean) - exact_mean) > Fraction(fitted.scale) / 2**48:
        return abstain("unsupported_projection")
    work = _report_context()
    seen: dict[float, Fraction] = {}
    training_rows: list[WeeklyLogisticTrainRow] = []
    for week, price, label in zip(train, prices, labels, strict=True):
        scaled = work.divide(work.subtract(week.feature.price, fitted.mean), fitted.scale)
        x = _project(scaled)
        if x is None or (x in seen and seen[x] != price):
            return abstain("unsupported_projection")
        seen[x] = price
        training_rows.append(
            WeeklyLogisticTrainRow(
                week.anchor,
                week.feature.ref,
                week.label.refs,
                utc_datetime(week.label.known_at),
                x,
                label,
            )
        )
    validation_rows: list[WeeklyLogisticValidationRow] = []
    for candidate in validation:
        projected = _validation_projection(fitted, candidate)
        validation_rows.append(
            WeeklyLogisticValidationRow(
                candidate.anchor,
                candidate.feature.ref,
                projected,
                "unsupported_projection" if projected is None else None,
            )
        )
    return WeeklyLogisticInputs(
        series_id,
        target,
        window,
        plan.holdout_start,
        len(train),
        len(validation),
        fitted,
        tuple(training_rows),
        tuple(validation_rows),
        None,
    )

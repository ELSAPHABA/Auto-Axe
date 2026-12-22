"""Offline k=3 comparator over five frozen daily-return features."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from autoaxe.domain.synthetic_weekly_sharpe import _decimal, _report_context
from autoaxe.domain.weekly_daily_feature_fold import WeeklyDailyTrainRow
from autoaxe.domain.weekly_daily_scaler import (
    DailyScaleColumn,
    WeeklyDailyScaling,
    _guard,
    _NumericLimit,
    prepare_weekly_daily_scaling,
)
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_research import PriceFix, Target

KNN_VERSION = "weekly-daily-knn-k3-v1"
_K = 3
type GlobalReason = Literal["training_numeric_limit", "insufficient_training_rows"]
type PredictionReason = Literal[
    "training_numeric_limit",
    "insufficient_training_rows",
    "validation_numeric_limit",
    "distance_numeric_limit",
]


@dataclass(frozen=True)
class DailyKNNNeighbor:
    anchor: WeeklyAnchor
    feature_refs: tuple[str, ...]
    label_refs: tuple[str, str]
    known_at: datetime
    up: bool
    distance_squared: Fraction


@dataclass(frozen=True)
class DailyKNNPrediction:
    series_id: str
    target: Target
    anchor: WeeklyAnchor
    feature_fixes: tuple[PriceFix, ...]
    fit_at: datetime
    validation_end: datetime
    probability_exact: Fraction | None
    probability: Decimal | None
    neighbors: tuple[DailyKNNNeighbor, ...]
    reason: PredictionReason | None


@dataclass(frozen=True)
class WeeklyDailyKNN:
    scaling: WeeklyDailyScaling
    version: str
    k: int
    predictions: tuple[DailyKNNPrediction, ...]
    reason: GlobalReason | None


def _distance(
    query: tuple[Fraction, ...],
    candidate: tuple[Fraction, ...],
    columns: tuple[DailyScaleColumn, ...],
) -> Fraction:
    total = Fraction(0)
    for v, t, column in zip(query, candidate, columns, strict=True):
        # The common fitted mean cancels. Rounded z-scores and displayed scales
        # never enter either the ranking or its exact tie break.
        delta = _guard(_guard(v) - _guard(t))
        square = _guard(delta * delta)
        divisor = _guard(column.variance_exact or Fraction(1))
        total = _guard(total + _guard(square / divisor))
    return total


def _neighbors(
    query: tuple[Fraction, ...],
    train: tuple[WeeklyDailyTrainRow, ...],
    columns: tuple[DailyScaleColumn, ...],
) -> tuple[DailyKNNNeighbor, ...]:
    ranked = sorted(
        ((_distance(query, r.x, columns), r) for r in train),
        key=lambda item: (
            item[0],
            item[1].anchor.cutoff,
            tuple(f.ref for f in item[1].feature_fixes),
        ),
    )
    return tuple(
        DailyKNNNeighbor(
            r.anchor,
            tuple(f.ref for f in r.feature_fixes),
            r.label.refs,
            r.label.known_at,
            r.label.up,
            distance,
        )
        for distance, r in ranked[:_K]
    )


def predict_weekly_daily_knn(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: Sequence[WeeklyAnchor],
    rows: Sequence[PriceFix],
) -> WeeklyDailyKNN:
    """Return synthetic development-only neighbor votes; never score validation truth.

    A single unsupported candidate prevents ranking that query. Dropped S56
    validation rows remain visible in the fold; they are not fabricated predictions.
    """
    scaling = prepare_weekly_daily_scaling(
        series_id=series_id, target=target, plan=plan, anchors=anchors, rows=rows
    )
    fold = scaling.fold
    global_reason: GlobalReason | None = None
    if scaling.reason == "training_numeric_limit":
        global_reason = "training_numeric_limit"
    elif len(fold.train) < _K:
        global_reason = "insufficient_training_rows"

    results: list[DailyKNNPrediction] = []
    for query, scaled in zip(fold.validation, scaling.validation, strict=True):
        if query.anchor != scaled.anchor:
            raise ValueError("daily k-NN validation identities differ")
        reason: PredictionReason | None = global_reason
        neighbors: tuple[DailyKNNNeighbor, ...] = ()
        if reason is None:
            if scaled.reason == "validation_numeric_limit":
                reason = "validation_numeric_limit"
            elif scaled.z is None or scaling.fit is None:
                raise ValueError("expected an admitted five-column scaling")
            else:
                try:
                    neighbors = _neighbors(query.x, fold.train, scaling.fit.columns)
                except _NumericLimit:
                    reason = "distance_numeric_limit"
        share = Fraction(sum(n.up for n in neighbors), _K) if neighbors else None
        results.append(
            DailyKNNPrediction(
                series_id,
                target,
                query.anchor,
                query.feature_fixes,
                fold.window.fit_at,
                fold.window.validation_end,
                share,
                _decimal(share, _report_context()) if share is not None else None,
                neighbors,
                reason,
            )
        )
    return WeeklyDailyKNN(scaling, KNN_VERSION, _K, tuple(results), global_reason)

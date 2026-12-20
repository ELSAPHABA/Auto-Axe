"""Fixed synthetic 1D k=3 comparator for development windows only."""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from fractions import Fraction
from itertools import pairwise
from typing import Literal

from autoaxe.domain.types import decimal_string
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_fold import WeeklyAnchor, build_weekly_fold
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_preprocessing import (
    WeeklyPreprocessing,
    fit_weekly_preprocessing,
    transform_weekly_validation,
)
from autoaxe.domain.weekly_research import PriceFix, Target

KNN_NEIGHBORS = 3


@dataclass(frozen=True)
class KNNPrediction:
    series_id: str
    target: Target
    anchor: WeeklyAnchor
    feature: PriceFix
    fit_at: datetime
    validation_end: datetime
    probability: Decimal
    neighbor_refs: tuple[str, ...]


@dataclass(frozen=True)
class KNNFold:
    series_id: str
    target: Target
    window: BaselineWindow
    holdout_start: datetime
    train_count: int
    preprocessing: WeeklyPreprocessing | None
    validation_anchors: tuple[WeeklyAnchor, ...]
    predictions: tuple[KNNPrediction, ...]
    abstention: Literal["insufficient_training_rows"] | None


def fit_development_knn(
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
) -> tuple[KNNFold, ...]:
    """Independently refit on each window's mature development-side training rows."""
    if any(left.validation_end > right.fit_at for left, right in pairwise(plan.windows)):
        raise ValueError("k-NN windows must be ordered and disjoint")
    boundary = plan.holdout_start
    development_anchors = tuple(anchor for anchor in anchors if anchor.cutoff < boundary)
    development_rows = tuple(
        row for row in rows if row.available_at < boundary and row.ingested_at < boundary
    )

    results: list[KNNFold] = []
    for window in plan.windows:
        fold = build_weekly_fold(
            series_id,
            target,
            development_anchors,
            development_rows,
            window.fit_at,
            window.validation_end,
        )
        train_count = len(fold.train)
        validation_anchors = tuple(week.anchor for week in fold.validation)
        if train_count < KNN_NEIGHBORS:
            results.append(
                KNNFold(
                    series_id,
                    target,
                    window,
                    boundary,
                    train_count,
                    None,
                    validation_anchors,
                    (),
                    "insufficient_training_rows",
                )
            )
            continue

        training = tuple(
            (Fraction(decimal_string(week.feature.price)), week) for week in fold.train
        )
        fitted = fit_weekly_preprocessing(fold.train, window.fit_at)
        transformed = transform_weekly_validation(fitted, fold.validation)
        predictions: list[KNNPrediction] = []
        for week, scaled in zip(fold.validation, transformed, strict=True):
            if scaled.scaled_close is None or not scaled.scaled_close.is_finite():
                raise ValueError("invalid standardized k-NN validation feature")
            query = Fraction(decimal_string(week.feature.price))
            # Distance order under a shared positive 1D scale is exactly the
            # raw distance order; subtracting rounded z-scores can invent ties.
            neighbors = sorted(
                training,
                key=lambda item: (
                    abs(item[0] - query),
                    item[1].anchor.cutoff,
                    item[1].feature.ref,
                ),
            )[:KNN_NEIGHBORS]
            with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
                probability = Decimal(sum(item.label.up for _, item in neighbors)) / KNN_NEIGHBORS
            predictions.append(
                KNNPrediction(
                    series_id,
                    target,
                    week.anchor,
                    week.feature,
                    window.fit_at,
                    window.validation_end,
                    probability,
                    tuple(item.feature.ref for _, item in neighbors),
                )
            )
        results.append(
            KNNFold(
                series_id,
                target,
                window,
                boundary,
                train_count,
                fitted,
                validation_anchors,
                tuple(predictions),
                None,
            )
        )
    return tuple(results)

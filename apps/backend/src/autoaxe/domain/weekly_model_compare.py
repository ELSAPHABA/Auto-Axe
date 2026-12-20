"""Paired, synthetic development scoring on the intersection of model support."""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from fractions import Fraction
from typing import get_args

from autoaxe.domain.types import decimal_string, utc_datetime
from autoaxe.domain.weekly_baseline import BaselineFold, BaselinePrediction, BaselineWindow
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_knn import KNN_NEIGHBORS, KNNFold, KNNPrediction
from autoaxe.domain.weekly_research import PriceFix, Target, resolve_weekly_inputs

Prediction = BaselinePrediction | KNNPrediction


@dataclass(frozen=True)
class MatchedModelScore:
    abstained_count: int
    brier_score: Decimal | None
    accuracy: Decimal | None


@dataclass(frozen=True)
class MatchedDevelopmentScore:
    series_id: str
    target: Target
    window: BaselineWindow
    score_at: datetime
    holdout_start: datetime
    validation_count: int
    mutual_prediction_count: int
    scored_count: int
    pending_target_count: int
    baseline: MatchedModelScore
    knn: MatchedModelScore


def _valid_probability(p: Decimal | None) -> bool:
    return isinstance(p, Decimal) and p.is_finite() and 0 <= p <= 1


def _issued(
    predictions: tuple[Prediction, ...],
    cohort: set[WeeklyAnchor],
    series_id: str,
    target: Target,
    window: BaselineWindow,
    abstained: bool,
) -> dict[WeeklyAnchor, Prediction]:
    result = {p.anchor: p for p in predictions}
    if (
        len(result) != len(predictions)
        or set(result) != (set() if abstained else cohort)
        or any(
            p.series_id != series_id
            or p.feature.series_id != series_id
            or p.target != target
            or p.fit_at != window.fit_at
            or p.validation_end != window.validation_end
            or not _valid_probability(p.probability)
            for p in predictions
        )
    ):
        raise ValueError("invalid comparison predictions")
    return result


def _metrics(rows: list[tuple[Decimal, bool]], abstained: int) -> MatchedModelScore:
    if not rows:
        return MatchedModelScore(abstained, None, None)
    loss = sum(((Fraction(decimal_string(p)) - int(up)) ** 2 for p, up in rows), Fraction(0))
    loss /= len(rows)
    correct = sum((p > Decimal("0.5")) == up for p, up in rows)
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        return MatchedModelScore(
            abstained,
            Decimal(loss.numerator) / Decimal(loss.denominator),
            Decimal(correct) / len(rows),
        )


def score_matched_development(
    baseline: BaselineFold,
    knn: KNNFold,
    rows: tuple[PriceFix, ...],
    score_at: datetime,
    holdout_start: datetime,
) -> MatchedDevelopmentScore:
    """Compare both frozen models at one cut, without fitting or final holdout access."""
    cut, holdout = utc_datetime(score_at), utc_datetime(holdout_start)
    if holdout != utc_datetime(knn.holdout_start):
        raise ValueError("comparison holdout differs from fitted boundary")
    series, target, window = baseline.series_id, baseline.target, baseline.window
    if (
        not series
        or target not in get_args(Target)
        or (knn.series_id, knn.target, knn.window) != (series, target, window)
    ):
        raise ValueError("comparison scopes differ")

    cohort = set(baseline.validation_anchors)
    if (
        len({item.friday for item in cohort}) != len(baseline.validation_anchors)
        or len(cohort) != len(knn.validation_anchors)
        or cohort != set(knn.validation_anchors)
    ):
        raise ValueError("comparison validation cohorts differ")
    if (
        not window.fit_at < cut < holdout
        or window.fit_at >= window.validation_end
        or window.validation_end > holdout
        or any(
            not window.fit_at <= anchor.cutoff < window.validation_end or anchor.cutoff >= cut
            for anchor in cohort
        )
    ):
        raise ValueError("comparison must follow predictions and precede final holdout")

    constant_abstained = baseline.fit.abstention is not None
    knn_abstained = knn.abstention is not None
    if (
        knn.train_count != baseline.fit.train_count
        or knn.train_count < 0
        or (
            constant_abstained
            and (
                baseline.fit.abstention != "no_training_rows"
                or baseline.fit.probability is not None
            )
        )
        or (not constant_abstained and not _valid_probability(baseline.fit.probability))
        or constant_abstained != (baseline.fit.train_count == 0)
        or knn_abstained != (knn.train_count < KNN_NEIGHBORS)
        or (knn_abstained and knn.abstention != "insufficient_training_rows")
    ):
        raise ValueError("invalid comparison fit status")
    constants = _issued(baseline.predictions, cohort, series, target, window, constant_abstained)
    neighbors = _issued(knn.predictions, cohort, series, target, window, knn_abstained)
    if any(p.probability != baseline.fit.probability for p in constants.values()):
        raise ValueError("invalid constant comparison probabilities")

    mutual = sorted(constants.keys() & neighbors.keys(), key=lambda item: item.cutoff)
    if any(constants[a].feature != neighbors[a].feature for a in mutual):
        raise ValueError("frozen Friday features differ between predictions")

    visible = (
        tuple(
            row
            for row in rows
            if row.series_id == series and max(row.available_at, row.ingested_at) <= cut
        )
        if mutual
        else ()
    )
    constant_rows: list[tuple[Decimal, bool]] = []
    neighbor_rows: list[tuple[Decimal, bool]] = []
    for anchor in mutual:
        fixed = resolve_weekly_inputs(anchor.friday, series, anchor.cutoff, cut, visible)
        if fixed.excluded_reason is not None or fixed.friday_close != constants[anchor].feature:
            raise ValueError("frozen Friday feature differs from point-in-time evidence")
        actual = next(
            (label.up for label in fixed.research().labels if label.target_id == target), None
        )
        if actual is not None:
            constant_rows.append((constants[anchor].probability, actual))
            neighbor_rows.append((neighbors[anchor].probability, actual))

    return MatchedDevelopmentScore(
        series,
        target,
        window,
        cut,
        holdout,
        len(cohort),
        len(mutual),
        len(constant_rows),
        len(mutual) - len(constant_rows),
        _metrics(constant_rows, len(cohort) - len(constants)),
        _metrics(neighbor_rows, len(cohort) - len(neighbors)),
    )

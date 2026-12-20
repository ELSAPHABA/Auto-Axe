"""Paired, synthetic development scoring on the intersection of model support."""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from fractions import Fraction
from itertools import pairwise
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


@dataclass(frozen=True)
class PooledMatchedModelScore(MatchedModelScore):
    correct_count: int


@dataclass(frozen=True)
class MatchedDevelopmentReport:
    series_id: str
    target: Target
    score_at: datetime
    holdout_start: datetime
    fold_scores: tuple[MatchedDevelopmentScore, ...]
    validation_count: int
    mutual_prediction_count: int
    scored_count: int
    pending_target_count: int
    baseline: PooledMatchedModelScore
    knn: PooledMatchedModelScore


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


@dataclass(frozen=True)
class _PreparedPair:
    baseline: BaselineFold
    mutual: tuple[tuple[Prediction, Prediction], ...]
    baseline_abstained_count: int
    knn_abstained_count: int


@dataclass(frozen=True)
class _MetricTally:
    loss_sum: Fraction
    correct_count: int


def _tally(rows: list[tuple[Decimal, bool]]) -> _MetricTally:
    loss = sum(((Fraction(decimal_string(p)) - int(up)) ** 2 for p, up in rows), Fraction(0))
    correct = sum((p > Decimal("0.5")) == up for p, up in rows)
    return _MetricTally(loss, correct)


def _normalize(tally: _MetricTally, scored_count: int) -> tuple[Decimal | None, Decimal | None]:
    if not scored_count:
        return None, None
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        return (
            Decimal(tally.loss_sum.numerator) / Decimal(tally.loss_sum.denominator * scored_count),
            Decimal(tally.correct_count) / scored_count,
        )


def _prepare_pair(
    baseline: BaselineFold, knn: KNNFold, cut: datetime, holdout: datetime
) -> _PreparedPair:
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
    return _PreparedPair(
        baseline,
        tuple((constants[anchor], neighbors[anchor]) for anchor in mutual),
        len(cohort) - len(constants),
        len(cohort) - len(neighbors),
    )


def _visible_rows(rows: tuple[PriceFix, ...], series: str, cut: datetime) -> tuple[PriceFix, ...]:
    return tuple(
        row
        for row in rows
        if row.series_id == series and max(row.available_at, row.ingested_at) <= cut
    )


def _score_pair(
    pair: _PreparedPair, visible: tuple[PriceFix, ...], cut: datetime, holdout: datetime
) -> tuple[MatchedDevelopmentScore, _MetricTally, _MetricTally]:
    baseline = pair.baseline
    series, target = baseline.series_id, baseline.target
    constant_rows: list[tuple[Decimal, bool]] = []
    neighbor_rows: list[tuple[Decimal, bool]] = []
    for constant, neighbor in pair.mutual:
        anchor = constant.anchor
        fixed = resolve_weekly_inputs(anchor.friday, series, anchor.cutoff, cut, visible)
        if fixed.excluded_reason is not None or fixed.friday_close != constant.feature:
            raise ValueError("frozen Friday feature differs from point-in-time evidence")
        actual = next(
            (label.up for label in fixed.research().labels if label.target_id == target), None
        )
        if actual is not None:
            constant_rows.append((constant.probability, actual))
            neighbor_rows.append((neighbor.probability, actual))

    constant_tally, neighbor_tally = _tally(constant_rows), _tally(neighbor_rows)
    scored_count = len(constant_rows)
    return (
        MatchedDevelopmentScore(
            series,
            target,
            baseline.window,
            cut,
            holdout,
            len(baseline.validation_anchors),
            len(pair.mutual),
            scored_count,
            len(pair.mutual) - scored_count,
            MatchedModelScore(
                pair.baseline_abstained_count, *_normalize(constant_tally, scored_count)
            ),
            MatchedModelScore(pair.knn_abstained_count, *_normalize(neighbor_tally, scored_count)),
        ),
        constant_tally,
        neighbor_tally,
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
    prepared = _prepare_pair(baseline, knn, cut, holdout)
    visible = _visible_rows(rows, baseline.series_id, cut) if prepared.mutual else ()
    return _score_pair(prepared, visible, cut, holdout)[0]


def _pool(
    scores: tuple[MatchedModelScore, ...], counts: tuple[_MetricTally, ...], scored_count: int
) -> PooledMatchedModelScore:
    tally = _MetricTally(
        sum((count.loss_sum for count in counts), Fraction(0)),
        sum(count.correct_count for count in counts),
    )
    brier, accuracy = _normalize(tally, scored_count)
    return PooledMatchedModelScore(
        sum(score.abstained_count for score in scores), brier, accuracy, tally.correct_count
    )


def score_matched_development_report(
    pairs: tuple[tuple[BaselineFold, KNNFold], ...],
    rows: tuple[PriceFix, ...],
    score_at: datetime,
    holdout_start: datetime,
) -> MatchedDevelopmentReport:
    """Pool exact losses across matched development windows without refitting."""
    cut, holdout = utc_datetime(score_at), utc_datetime(holdout_start)
    if not pairs:
        raise ValueError("comparison report requires at least one pair")
    first = pairs[0][0]
    series, target = first.series_id, first.target
    if any((baseline.series_id, baseline.target) != (series, target) for baseline, _ in pairs):
        raise ValueError("comparison report scopes differ")
    if any(
        left.window.validation_end > right.window.fit_at
        for (left, _), (right, _) in pairwise(pairs)
    ):
        raise ValueError("comparison report windows must be ordered and disjoint")
    fridays = [anchor.friday for baseline, _ in pairs for anchor in baseline.validation_anchors]
    if len(set(fridays)) != len(fridays):
        raise ValueError("duplicate comparison validation week")

    # Validate every frozen pair before consulting any outcome, including when
    # the malformed pair lies beyond otherwise valid early development folds.
    prepared = tuple(_prepare_pair(baseline, knn, cut, holdout) for baseline, knn in pairs)
    visible = _visible_rows(rows, series, cut) if any(pair.mutual for pair in prepared) else ()
    evaluated = tuple(_score_pair(pair, visible, cut, holdout) for pair in prepared)
    scores = tuple(score for score, _, _ in evaluated)
    scored_count = sum(score.scored_count for score in scores)
    return MatchedDevelopmentReport(
        series,
        target,
        cut,
        holdout,
        scores,
        sum(score.validation_count for score in scores),
        sum(score.mutual_prediction_count for score in scores),
        scored_count,
        sum(score.pending_target_count for score in scores),
        _pool(
            tuple(score.baseline for score in scores),
            tuple(constant for _, constant, _ in evaluated),
            scored_count,
        ),
        _pool(
            tuple(score.knn for score in scores),
            tuple(neighbor for _, _, neighbor in evaluated),
            scored_count,
        ),
    )

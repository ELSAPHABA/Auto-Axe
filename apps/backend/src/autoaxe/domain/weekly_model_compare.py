"""Paired, synthetic development scoring on the intersection of model support."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)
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


@dataclass(frozen=True)
class MatchedModelLogLoss:
    """Mean natural log loss; None is empty, Infinity is a wrong exact endpoint."""

    abstained_count: int
    unbounded_count: int
    log_loss: Decimal | None


@dataclass(frozen=True)
class MatchedDevelopmentLogLossScore:
    series_id: str
    target: Target
    window: BaselineWindow
    score_at: datetime
    holdout_start: datetime
    validation_count: int
    mutual_prediction_count: int
    scored_count: int
    pending_target_count: int
    baseline: MatchedModelLogLoss
    knn: MatchedModelLogLoss


@dataclass(frozen=True)
class MatchedDevelopmentLogLossReport:
    series_id: str
    target: Target
    score_at: datetime
    holdout_start: datetime
    fold_scores: tuple[MatchedDevelopmentLogLossScore, ...]
    validation_count: int
    mutual_prediction_count: int
    scored_count: int
    pending_target_count: int
    baseline: MatchedModelLogLoss
    knn: MatchedModelLogLoss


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


def _matched_outcomes(
    pair: _PreparedPair, visible: tuple[PriceFix, ...], cut: datetime
) -> list[tuple[Decimal, Decimal, bool]]:
    series, target = pair.baseline.series_id, pair.baseline.target
    outcomes: list[tuple[Decimal, Decimal, bool]] = []
    for constant, neighbor in pair.mutual:
        anchor = constant.anchor
        fixed = resolve_weekly_inputs(anchor.friday, series, anchor.cutoff, cut, visible)
        if fixed.excluded_reason is not None or fixed.friday_close != constant.feature:
            raise ValueError("frozen Friday feature differs from point-in-time evidence")
        actual = next(
            (label.up for label in fixed.research().labels if label.target_id == target), None
        )
        if actual is not None:
            outcomes.append((constant.probability, neighbor.probability, actual))
    return outcomes


def _score_pair(
    pair: _PreparedPair, visible: tuple[PriceFix, ...], cut: datetime, holdout: datetime
) -> tuple[MatchedDevelopmentScore, _MetricTally, _MetricTally]:
    baseline = pair.baseline
    series, target = baseline.series_id, baseline.target
    outcomes = _matched_outcomes(pair, visible, cut)
    constant_tally = _tally([(constant, up) for constant, _, up in outcomes])
    neighbor_tally = _tally([(neighbor, up) for _, neighbor, up in outcomes])
    scored_count = len(outcomes)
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


@dataclass(frozen=True)
class _PreparedReport:
    series_id: str
    target: Target
    cut: datetime
    holdout: datetime
    pairs: tuple[_PreparedPair, ...]
    visible: tuple[PriceFix, ...]


def _prepare_report(
    pairs: tuple[tuple[BaselineFold, KNNFold], ...],
    rows: tuple[PriceFix, ...],
    score_at: datetime,
    holdout_start: datetime,
) -> _PreparedReport:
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
    return _PreparedReport(series, target, cut, holdout, prepared, visible)


def score_matched_development_report(
    pairs: tuple[tuple[BaselineFold, KNNFold], ...],
    rows: tuple[PriceFix, ...],
    score_at: datetime,
    holdout_start: datetime,
) -> MatchedDevelopmentReport:
    """Pool exact losses across matched development windows without refitting."""
    report = _prepare_report(pairs, rows, score_at, holdout_start)
    evaluated = tuple(
        _score_pair(pair, report.visible, report.cut, report.holdout) for pair in report.pairs
    )
    scores = tuple(score for score, _, _ in evaluated)
    scored_count = sum(score.scored_count for score in scores)
    return MatchedDevelopmentReport(
        report.series_id,
        report.target,
        report.cut,
        report.holdout,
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


@dataclass(frozen=True)
class _LogLossTally:
    finite_sum: Fraction
    unbounded_count: int


def _log_context(precision: int) -> Context:
    return Context(
        prec=precision,
        rounding=ROUND_HALF_EVEN,
        Emin=-999_999,
        Emax=999_999,
        traps=[InvalidOperation, DivisionByZero, Overflow],
    )


def _log_loss_tally(rows: Iterable[tuple[Decimal, bool]]) -> _LogLossTally:
    work = _log_context(80)
    finite_sum = Fraction(0)
    unbounded_count = 0
    for probability, up in rows:
        canonical = decimal_string(probability)
        p = Decimal(canonical)
        if p in (0, 1):
            unbounded_count += bool(p) != up
            continue

        # The fixed-point spelling is long enough to compute the exact complement.
        # Subtraction at output precision would erase e.g. 1 - 1E-128 before ln.
        q = p if up else _log_context(len(canonical)).subtract(Decimal(1), p)
        # Retain each guarded log exactly while summing, including across folds.
        finite_sum += Fraction(work.ln(q).copy_negate())
    return _LogLossTally(finite_sum, unbounded_count)


def _model_log_loss(
    abstained_count: int, tally: _LogLossTally, scored_count: int
) -> MatchedModelLogLoss:
    if not scored_count:
        mean: Decimal | None = None
    elif tally.unbounded_count:
        mean = Decimal("Infinity")
    else:
        mean = _log_context(34).divide(
            Decimal(tally.finite_sum.numerator),
            Decimal(tally.finite_sum.denominator * scored_count),
        )
    return MatchedModelLogLoss(abstained_count, tally.unbounded_count, mean)


def _score_log_loss_pair(
    pair: _PreparedPair, visible: tuple[PriceFix, ...], cut: datetime, holdout: datetime
) -> tuple[MatchedDevelopmentLogLossScore, _LogLossTally, _LogLossTally]:
    outcomes = _matched_outcomes(pair, visible, cut)
    constant_tally = _log_loss_tally((constant, up) for constant, _, up in outcomes)
    neighbor_tally = _log_loss_tally((neighbor, up) for _, neighbor, up in outcomes)
    baseline = pair.baseline
    scored = len(outcomes)
    return (
        MatchedDevelopmentLogLossScore(
            baseline.series_id,
            baseline.target,
            baseline.window,
            cut,
            holdout,
            len(baseline.validation_anchors),
            len(pair.mutual),
            scored,
            len(pair.mutual) - scored,
            _model_log_loss(pair.baseline_abstained_count, constant_tally, scored),
            _model_log_loss(pair.knn_abstained_count, neighbor_tally, scored),
        ),
        constant_tally,
        neighbor_tally,
    )


def _pool_log_loss(
    scores: tuple[MatchedModelLogLoss, ...], tallies: tuple[_LogLossTally, ...], scored_count: int
) -> MatchedModelLogLoss:
    return _model_log_loss(
        sum(score.abstained_count for score in scores),
        _LogLossTally(
            sum((tally.finite_sum for tally in tallies), Fraction(0)),
            sum(tally.unbounded_count for tally in tallies),
        ),
        scored_count,
    )


def score_matched_development_log_loss_report(
    pairs: tuple[tuple[BaselineFold, KNNFold], ...],
    rows: tuple[PriceFix, ...],
    score_at: datetime,
    holdout_start: datetime,
) -> MatchedDevelopmentLogLossReport:
    """Pool log loss on the same matched development support as Brier, with no clipping."""
    report = _prepare_report(pairs, rows, score_at, holdout_start)
    evaluated = tuple(
        _score_log_loss_pair(pair, report.visible, report.cut, report.holdout)
        for pair in report.pairs
    )
    scores = tuple(score for score, _, _ in evaluated)
    scored_count = sum(score.scored_count for score in scores)
    return MatchedDevelopmentLogLossReport(
        report.series_id,
        report.target,
        report.cut,
        report.holdout,
        scores,
        sum(score.validation_count for score in scores),
        sum(score.mutual_prediction_count for score in scores),
        scored_count,
        sum(score.pending_target_count for score in scores),
        _pool_log_loss(
            tuple(score.baseline for score in scores),
            tuple(constant for _, constant, _ in evaluated),
            scored_count,
        ),
        _pool_log_loss(
            tuple(score.knn for score in scores),
            tuple(neighbor for _, _, neighbor in evaluated),
            scored_count,
        ),
    )

"""Matched synthetic scoring across separately pinned, disjoint development windows."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction

from autoaxe.domain.weekly_daily_comparison import (
    DailyComparisonMetrics,
    WeeklyDailyComparisonScore,
    _cut,
    _metrics,
    _score_frozen,
    _ScoreInput,
)
from autoaxe.domain.weekly_daily_feature_fold import Basis
from autoaxe.domain.weekly_daily_issue_artifact import MAX_ARTIFACT_BYTES, _verify_pinned
from autoaxe.domain.weekly_dataset import MAX_DATASET_ROWS, _bounded
from autoaxe.domain.weekly_research import PriceFix, Target

MAX_FOLDS = 32
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_VALIDATION_WEEKS = 4096


@dataclass(frozen=True)
class PinnedWeeklyDailyIssue:
    payload: bytes
    trusted_sha256: str


@dataclass(frozen=True)
class WeeklyDailyPooledScore:
    series_id: str
    target: Target
    basis: Basis | None
    holdout_start: datetime
    score_at: datetime
    fold_pins: tuple[str, ...]
    fold_scores: tuple[WeeklyDailyComparisonScore, ...]
    validation_count: int
    not_yet_issued_count: int
    feature_dropped_count: int
    baseline_abstained_count: int
    knn_abstained_count: int
    paired_count: int
    unresolved_count: int
    scored_count: int
    baseline: DailyComparisonMetrics
    knn: DailyComparisonMetrics


def _validate_cohort(
    issues: tuple[PinnedWeeklyDailyIssue, ...], cut: datetime
) -> tuple[Basis | None, tuple[_ScoreInput, ...]]:
    if not issues:
        raise ValueError("at least one pinned daily issue is required")
    seen: set[str] = set()
    size = 0
    for issue in issues:
        if (
            type(issue) is not PinnedWeeklyDailyIssue
            or type(issue.payload) is not bytes
            or not 1 <= len(issue.payload) <= MAX_ARTIFACT_BYTES
            or type(issue.trusted_sha256) is not str
            or len(issue.trusted_sha256) != 64
            or issue.trusted_sha256 in seen
        ):
            raise ValueError("expected distinct pinned daily issue payloads")
        seen.add(issue.trusted_sha256)
        size += len(issue.payload)
        if size > MAX_TOTAL_BYTES:
            raise ValueError("pooled daily issues exceed total byte limit")

    folds: list[_ScoreInput] = []
    basis: Basis | None = None
    dates: set[date] = set()
    previous_end: datetime | None = None
    for issue in issues:
        current_basis, frozen = _verify_pinned(issue.payload, issue.trusted_sha256)
        if not folds:
            basis = current_basis
        elif (frozen.series_id, frozen.target, current_basis, frozen.holdout_start) != (
            folds[0].series_id,
            folds[0].target,
            basis,
            folds[0].holdout_start,
        ):
            raise ValueError("pooled daily issue series, target, basis or holdout differs")
        # Each individual window has positive length. End <= next fit also
        # enforces strictly increasing fit times; touching endpoints are valid.
        if previous_end is not None and previous_end > frozen.window.fit_at:
            raise ValueError("pooled daily issue windows must be supplied in disjoint time order")
        if not frozen.window.fit_at < cut < frozen.holdout_start:
            raise ValueError("pooled score cut must follow every fit and precede the holdout")
        previous_end = frozen.window.validation_end
        if len(dates) + len(frozen.forecasts) > MAX_VALIDATION_WEEKS:
            raise ValueError("pooled daily issues exceed validation-week limit")
        for forecast in frozen.forecasts:
            # Compare civil Friday, not timestamps: one Friday can be assigned
            # two different cutoffs in two disjoint windows. Drops/future rows count too.
            day = forecast.anchor.friday
            if day in dates:
                raise ValueError("duplicate pooled validation Friday")
            dates.add(day)
        folds.append(frozen)
    return basis, tuple(folds)


def _pool(
    scores: tuple[WeeklyDailyComparisonScore, ...],
) -> tuple[DailyComparisonMetrics, DailyComparisonMetrics]:
    baseline_loss = knn_loss = Fraction(0)
    baseline_correct = knn_correct = scored = 0
    half = Fraction(1, 2)
    for report in scores:
        for row in report.rows:
            if row.status != "SCORED":
                continue
            base, knn, label = row.baseline_probability_exact, row.knn_probability_exact, row.label
            assert base is not None and knn is not None and label is not None
            up = int(label.up)
            baseline_loss += (base - up) ** 2
            knn_loss += (knn - up) ** 2
            baseline_correct += (base > half) == label.up
            knn_correct += (knn > half) == label.up
            scored += 1
    return _metrics(baseline_loss, baseline_correct, scored), _metrics(
        knn_loss, knn_correct, scored
    )


def score_pooled_weekly_daily_issues(
    *, issues: Sequence[PinnedWeeklyDailyIssue], score_at: datetime, rows: Sequence[PriceFix]
) -> WeeklyDailyPooledScore:
    """Pool only mutually scored rows. Multiple issue files do not establish training expansion."""
    cut = _cut(score_at)
    requested = _bounded(issues, MAX_FOLDS, "daily issue folds")
    basis, folds = _validate_cohort(requested, cut)
    # Only now consult the outcome source. Every fold sees the same snapshot;
    # scoring does not reselect any retained training neighbor or Friday fix.
    tape = _bounded(rows, MAX_DATASET_ROWS, "score price rows")
    scores = tuple(_score_frozen(fold, cut, tape) for fold in folds)
    baseline, knn = _pool(scores)
    first = folds[0]
    return WeeklyDailyPooledScore(
        first.series_id,
        first.target,
        basis,
        first.holdout_start,
        cut,
        tuple(issue.trusted_sha256 for issue in requested),
        scores,
        sum(s.validation_count for s in scores),
        sum(s.not_yet_issued_count for s in scores),
        sum(s.feature_dropped_count for s in scores),
        sum(s.baseline_abstained_count for s in scores),
        sum(s.knn_abstained_count for s in scores),
        sum(s.paired_count for s in scores),
        sum(s.unresolved_count for s in scores),
        sum(s.scored_count for s in scores),
        baseline,
        knn,
    )

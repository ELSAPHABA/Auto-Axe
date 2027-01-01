"""Pool exact matched synthetic logistic reports across disjoint development windows.

Every fold is recomputed by S80 from the same independent issuance/outcome
tapes. Compare known admitted price bases, including raw training cohorts
whose fit was withheld. Unknown basis is not silently filled in.
"""

from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction
from itertools import pairwise

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_correlation import _development_pairs
from autoaxe.domain.weekly_daily_comparison import _cut
from autoaxe.domain.weekly_dataset import MAX_DATASET_ANCHORS, MAX_DATASET_ROWS
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_comparison import (
    WeeklyLogisticComparisonMetrics,
    WeeklyLogisticComparisonScore,
    _metrics,
    _negative_log,
    score_development_logistic_comparison,
)
from autoaxe.domain.weekly_model_compare import _log_context
from autoaxe.domain.weekly_preprocessing import PriceBasis, _basis
from autoaxe.domain.weekly_research import PriceFix, Target

MAX_FOLDS = 16


@dataclass(frozen=True)
class WeeklyLogisticPooledReport:
    series_id: str
    target: Target
    basis: PriceBasis | None
    holdout_start: datetime
    score_at: datetime
    fold_bases: tuple[PriceBasis | None, ...]
    fold_scores: tuple[WeeklyLogisticComparisonScore, ...]
    validation_count: int
    not_yet_issued_count: int
    feature_dropped_count: int
    baseline_abstained_count: int
    logistic_abstained_count: int
    paired_count: int
    unresolved_count: int
    scored_count: int
    baseline: WeeklyLogisticComparisonMetrics
    logistic: WeeklyLogisticComparisonMetrics


def _plans(
    plan: DevelopmentPlan, anchors: tuple[WeeklyAnchor, ...], cut: datetime
) -> tuple[DevelopmentPlan, ...]:
    if (
        not isinstance(plan, DevelopmentPlan)
        or type(plan.windows) is not tuple
        or not 1 <= len(plan.windows) <= MAX_FOLDS
        or any(not isinstance(w, BaselineWindow) for w in plan.windows)
    ):
        raise ValueError(f"pooled logistic comparison requires 1 to {MAX_FOLDS} windows")
    if any(
        not (
            w.fit_at < w.validation_end <= plan.holdout_start
            and w.fit_at < cut < plan.holdout_start
        )
        for w in plan.windows
    ):
        raise ValueError("pooled score cut must follow every fit and precede the final holdout")
    if any(left.validation_end > right.fit_at for left, right in pairwise(plan.windows)):
        raise ValueError("pooled logistic windows must be supplied in disjoint time order")
    days: set[date] = set()
    for window in plan.windows:
        for anchor in anchors:
            if window.fit_at <= anchor.cutoff < window.validation_end:
                # Count all declarations, including dropped and future weeks.
                if anchor.friday in days:
                    raise ValueError("duplicate pooled validation Friday")
                days.add(anchor.friday)
    return tuple(DevelopmentPlan(plan.holdout_start, (w,)) for w in plan.windows)


def _merge_basis(known: PriceBasis | None, candidate: PriceBasis | None) -> PriceBasis | None:
    if known is not None and candidate is not None and known != candidate:
        raise ValueError("pooled logistic price bases differ")
    return candidate if known is None else known


def _pool(
    scores: tuple[WeeklyLogisticComparisonScore, ...],
) -> tuple[WeeklyLogisticComparisonMetrics, WeeklyLogisticComparisonMetrics]:
    ratio, logs = _log_context(1200), _log_context(100)
    loss_b = loss_l = log_b = log_l = Fraction(0)
    good_b = good_l = scored = 0
    half = Fraction(1, 2)
    for score in scores:
        for row in score.rows:
            if row.status != "SCORED":
                continue
            base, logistic, label = (
                row.baseline_probability_exact,
                row.logistic_probability_exact,
                row.label,
            )
            if (
                type(base) is not Fraction
                or type(logistic) is not Fraction
                or not (0 < base < 1 and 0 < logistic < 1)
                or label is None
            ):
                raise ValueError("invalid paired pooled logistic score row")
            up = int(label.up)
            loss_b += (base - up) ** 2
            loss_l += (logistic - up) ** 2
            good_b += (base > half) == label.up
            good_l += (logistic > half) == label.up
            term_b = _negative_log(base, label.up, ratio, logs)
            term_l = _negative_log(logistic, label.up, ratio, logs)
            if term_b <= 0 or term_l <= 0:
                raise ValueError("invalid nonpositive pooled logistic log loss")
            log_b += term_b
            log_l += term_l
            scored += 1
    if scored != sum(s.scored_count for s in scores):
        raise ValueError("pooled logistic matched support differs from fold reports")
    return (
        _metrics(loss_b, good_b, log_b, scored),
        _metrics(loss_l, good_l, log_l, scored),
    )


def score_pooled_development_logistic_comparison(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    issue_rows: tuple[PriceFix, ...],
    outcome_rows: tuple[PriceFix, ...],
    score_at: datetime,
) -> WeeklyLogisticPooledReport:
    """Score each fixed window once via S80, then pool only mutually scored rows."""
    cut = _cut(score_at)
    if (
        type(anchors) is not tuple
        or len(anchors) > MAX_DATASET_ANCHORS
        or any(not isinstance(a, WeeklyAnchor) for a in anchors)
    ):
        raise ValueError("invalid bounded pooled logistic anchors")
    for tape in (issue_rows, outcome_rows):
        if (
            type(tape) is not tuple
            or len(tape) > MAX_DATASET_ROWS
            or any(not isinstance(r, PriceFix) for r in tape)
        ):
            raise ValueError("invalid bounded pooled logistic price tape")
    plans = _plans(plan, anchors, cut)

    # Preflight all admitted raw training cohorts before any S80 outcome
    # scoring. A withheld fit has no scaler but can still have a known basis.
    # Never inspect withheld validation payload merely to invent a basis.
    visible_anchors = tuple(a for a in anchors if a.cutoff <= cut)
    visible_issue = tuple(
        r
        for r in issue_rows
        if r.series_id == series_id and r.available_at <= cut and r.ingested_at <= cut
    )
    basis: PriceBasis | None = None
    fold_bases: list[PriceBasis | None] = []
    train_counts: list[int] = []
    for single in plans:
        _, train, _, _ = _development_pairs(
            series_id=series_id,
            target=target,
            plan=single,
            anchors=visible_anchors,
            rows=visible_issue,
        )
        current_basis = _basis(train[0].feature) if train else None
        basis = _merge_basis(basis, current_basis)
        fold_bases.append(current_basis)
        train_counts.append(len(train))

    scores: list[WeeklyLogisticComparisonScore] = []
    for i, single in enumerate(plans):
        score = score_development_logistic_comparison(
            series_id=series_id,
            target=target,
            plan=single,
            anchors=anchors,
            issue_rows=issue_rows,
            outcome_rows=outcome_rows,
            score_at=cut,
        )
        if score.n_train != train_counts[i]:
            raise ValueError("pooled logistic training cohort differs from preflight")
        current_basis = fold_bases[i]
        for row in score.rows:
            # S80 has selected these exact current Friday facts already.
            # Include a retained feature even if its probability was withheld.
            if row.feature is not None:
                current_basis = _merge_basis(current_basis, _basis(row.feature))
        fold_bases[i] = current_basis
        basis = _merge_basis(basis, current_basis)
        scores.append(score)

    frozen_scores = tuple(scores)
    baseline, logistic = _pool(frozen_scores)
    return WeeklyLogisticPooledReport(
        series_id,
        target,
        basis,
        plan.holdout_start,
        cut,
        tuple(fold_bases),
        frozen_scores,
        sum(s.validation_count for s in scores),
        sum(s.not_yet_issued_count for s in scores),
        sum(s.feature_dropped_count for s in scores),
        sum(s.baseline_abstained_count for s in scores),
        sum(s.logistic_abstained_count for s in scores),
        sum(s.paired_count for s in scores),
        sum(s.unresolved_count for s in scores),
        sum(s.scored_count for s in scores),
        baseline,
        logistic,
    )

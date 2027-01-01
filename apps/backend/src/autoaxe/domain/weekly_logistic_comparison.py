"""Matched synthetic prevalence and logistic scoring at a separate knowledge cut.

Only the declared issuance tape can supply the actual S79 fit and forecasts.
The independent outcome tape resolves already-issued, paired Monday targets.
No prediction at a later anchor, holdout scoring, or external action.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Context, Decimal
from fractions import Fraction
from typing import Literal

from autoaxe.domain.synthetic_weekly_sharpe import _decimal, _report_context
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_correlation import _development_pairs
from autoaxe.domain.weekly_daily_comparison import ScoreStatus, _cut, _events, _truth
from autoaxe.domain.weekly_dataset import MAX_DATASET_ANCHORS, MAX_DATASET_ROWS
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_fit import WeeklyLogisticFitResult
from autoaxe.domain.weekly_logistic_issue import issue_development_logistic
from autoaxe.domain.weekly_model_compare import _log_context
from autoaxe.domain.weekly_research import PriceFix, ResearchLabel, Target

BaselineReason = Literal["no_training_rows", "single_training_class"]


@dataclass(frozen=True)
class WeeklyLogisticComparisonRow:
    anchor: WeeklyAnchor
    status: ScoreStatus
    reason: str | None
    feature: PriceFix | None
    baseline_probability_exact: Fraction | None
    logistic_probability_exact: Fraction | None
    label: ResearchLabel | None

    @property
    def feature_ref(self) -> str | None:
        return self.feature.ref if self.feature is not None else None


@dataclass(frozen=True)
class WeeklyLogisticComparisonMetrics:
    brier_exact: Fraction | None
    accuracy_exact: Fraction | None
    brier: Decimal | None
    accuracy: Decimal | None
    log_loss: Decimal | None


@dataclass(frozen=True)
class WeeklyLogisticComparisonScore:
    series_id: str
    target: Target
    window: BaselineWindow
    holdout_start: datetime
    score_at: datetime
    fit: WeeklyLogisticFitResult
    n_train: int
    up_count: int
    baseline_probability_exact: Fraction | None
    baseline_reason: BaselineReason | None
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
    rows: tuple[WeeklyLogisticComparisonRow, ...]


def _negative_log(probability: Fraction, up: bool, ratio: Context, logs: Context) -> Fraction:
    # Exact dyadic complements can have 1074 fractional decimal places.
    # Guard the rational conversion BEFORE taking the log; rounding p to a
    # short decimal or subtracting at reporting precision can turn a correct
    # subnormal-tail prediction into a false zero loss.
    q = probability if up else 1 - probability
    if not 0 < q < 1:
        raise ValueError("matched logistic comparison requires interior probabilities")
    exact = ratio.divide(Decimal(q.numerator), Decimal(q.denominator))
    return Fraction(logs.ln(exact).copy_negate())


def _metrics(
    loss: Fraction, correct: int, log_sum: Fraction, n: int
) -> WeeklyLogisticComparisonMetrics:
    if not n:
        return WeeklyLogisticComparisonMetrics(None, None, None, None, None)
    brier, accuracy = loss / n, Fraction(correct, n)
    return WeeklyLogisticComparisonMetrics(
        brier,
        accuracy,
        _decimal(brier, _report_context()),
        _decimal(accuracy, _report_context()),
        _decimal(log_sum / n, _report_context()),
    )


def score_development_logistic_comparison(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    issue_rows: tuple[PriceFix, ...],
    outcome_rows: tuple[PriceFix, ...],
    score_at: datetime,
) -> WeeklyLogisticComparisonScore:
    """Recompute S79 once on the visible issuance prefix; score only matched support."""
    cut = _cut(score_at)
    if not isinstance(plan, DevelopmentPlan) or len(plan.windows) != 1:
        raise ValueError("logistic comparison requires exactly one development window")
    window = plan.windows[0]
    if not isinstance(window, BaselineWindow) or not (
        window.fit_at < window.validation_end <= plan.holdout_start
        and window.fit_at < cut < plan.holdout_start
    ):
        raise ValueError("score cut must follow fitting and precede the final holdout")
    if (
        type(anchors) is not tuple
        or len(anchors) > MAX_DATASET_ANCHORS
        or any(not isinstance(a, WeeklyAnchor) for a in anchors)
    ):
        raise ValueError("invalid bounded logistic comparison anchors")
    for tape in (issue_rows, outcome_rows):
        if (
            type(tape) is not tuple
            or len(tape) > MAX_DATASET_ROWS
            or any(not isinstance(r, PriceFix) for r in tape)
        ):
            raise ValueError("invalid bounded logistic comparison price tape")

    validation = tuple(
        sorted(
            (a for a in anchors if window.fit_at <= a.cutoff < window.validation_end),
            key=lambda a: a.cutoff,
        )
    )
    if len({a.friday for a in validation}) != len(validation):
        raise ValueError("duplicate validation week")

    # No outcome rows, future anchor payload, or not-yet-known issuance
    # revision is offered to the model (including malformed future conflicts).
    visible_anchors = tuple(a for a in anchors if a.cutoff <= cut)
    visible_issue = tuple(
        r
        for r in issue_rows
        if r.series_id == series_id and r.available_at <= cut and r.ingested_at <= cut
    )
    issue = issue_development_logistic(
        series_id=series_id,
        target=target,
        plan=plan,
        anchors=visible_anchors,
        rows=visible_issue,
    )
    # This is the exact raw mature cohort used by S49 before its numerical
    # feasibility tests. A descriptive count is still knowable if fitting is
    # withheld; single-class prevalence endpoints are never issued or scored.
    _, train, _, returns = _development_pairs(
        series_id=series_id,
        target=target,
        plan=plan,
        anchors=visible_anchors,
        rows=visible_issue,
    )
    n_train, up_count = len(train), sum(value > 0 for value in returns)
    if n_train != issue.fit.n_train or len(returns) != n_train:
        raise ValueError("logistic prevalence differs from its training cohort")
    baseline_reason: BaselineReason | None = (
        "no_training_rows"
        if not n_train
        else "single_training_class"
        if up_count in (0, n_train)
        else None
    )
    base = Fraction(up_count, n_train) if baseline_reason is None else None
    if issue.fit.reason is None and (
        base is None
        or issue.fit.preprocessing is None
        or issue.fit.preprocessing.train_refs != tuple(w.feature.ref for w in train)
    ):
        raise ValueError("fitted logistic training provenance differs from prevalence")

    current = tuple(a for a in validation if a.cutoff <= cut)
    if issue.n_validation != len(current) or tuple(p.anchor for p in issue.predictions) != current:
        raise ValueError("logistic issue differs from current validation anchors")
    predictions = {p.anchor: p for p in issue.predictions}
    paired: dict[WeeklyAnchor, Fraction] = {}
    for p in issue.predictions:
        if p.probability is None:
            continue
        if (
            type(p.probability) is not float
            or not 0.0 < p.probability < 1.0
            or p.reason is not None
            or p.feature is None
            or base is None
        ):
            raise ValueError("invalid matched logistic probability")
        paired[p.anchor] = Fraction(p.probability)
    slots = {a: _events(a, target) for a in paired}
    index: dict[datetime, list[PriceFix]] = {at: [] for events in slots.values() for at in events}
    if index:
        for r in outcome_rows:
            if (
                r.series_id == series_id
                and r.event_at in index
                and r.available_at <= cut
                and r.ingested_at <= cut
            ):
                index[r.event_at].append(r)

    ratio, logs = _log_context(1200), _log_context(100)
    results: list[WeeklyLogisticComparisonRow] = []
    base_abstained = logistic_abstained = 0
    loss_b = loss_l = log_b = log_l = Fraction(0)
    good_b = good_l = 0
    for anchor in validation:
        if anchor.cutoff > cut:
            row = WeeklyLogisticComparisonRow(
                anchor, "NOT_YET_ISSUED", None, None, None, None, None
            )
        else:
            pred = predictions[anchor]
            feature = pred.feature
            other = paired.get(anchor)
            if pred.reason == "feature_unavailable":
                row = WeeklyLogisticComparisonRow(
                    anchor, "FEATURE_DROPPED", pred.reason, None, None, None, None
                )
            elif other is None:
                row_base = base if feature is not None else None
                base_abstained += row_base is None
                logistic_abstained += 1
                row = WeeklyLogisticComparisonRow(
                    anchor, "ABSTAINED", pred.reason, feature, row_base, None, None
                )
            else:
                assert base is not None and feature is not None
                try:
                    actual = _truth(feature, target, slots[anchor], index, cut)
                except ArithmeticError:
                    # S79 can admit a finite projection of a very small raw
                    # Friday price whose S02 return is not representable.
                    # Withhold the paired target, not just one model's score.
                    actual = "target_unsupported_arithmetic"
                if not isinstance(actual, str) and not actual.return_pct.is_finite():
                    actual = "target_unsupported_arithmetic"
                if isinstance(actual, str):
                    row = WeeklyLogisticComparisonRow(
                        anchor, "UNRESOLVED", actual, feature, base, other, None
                    )
                else:
                    up = int(actual.up)
                    loss_b += (base - up) ** 2
                    loss_l += (other - up) ** 2
                    good_b += (base > Fraction(1, 2)) == actual.up
                    good_l += (other > Fraction(1, 2)) == actual.up
                    log_b += _negative_log(base, actual.up, ratio, logs)
                    log_l += _negative_log(other, actual.up, ratio, logs)
                    row = WeeklyLogisticComparisonRow(
                        anchor, "SCORED", None, feature, base, other, actual
                    )
        results.append(row)
    output = tuple(results)
    scored = sum(row.status == "SCORED" for row in output)
    unresolved = sum(row.status == "UNRESOLVED" for row in output)
    return WeeklyLogisticComparisonScore(
        series_id,
        target,
        window,
        plan.holdout_start,
        cut,
        issue.fit,
        n_train,
        up_count,
        base,
        baseline_reason,
        len(output),
        sum(row.status == "NOT_YET_ISSUED" for row in output),
        sum(row.status == "FEATURE_DROPPED" for row in output),
        base_abstained,
        logistic_abstained,
        scored + unresolved,
        unresolved,
        scored,
        _metrics(loss_b, good_b, log_b, scored),
        _metrics(loss_l, good_l, log_l, scored),
        output,
    )

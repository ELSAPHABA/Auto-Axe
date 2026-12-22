"""Frozen synthetic daily-feature comparison with a separate point-in-time scoring cut."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
from typing import Literal, get_args

from autoaxe.domain.synthetic_weekly_sharpe import _decimal, _report_context
from autoaxe.domain.types import utc_datetime
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_cumulative_return import _admit
from autoaxe.domain.weekly_daily_feature_fold import (
    WeeklyDailyDroppedRow,
    WeeklyDailyFeatureFold,
    WeeklyDailyTrainRow,
    WeeklyDailyValidationRow,
    _basis,
)
from autoaxe.domain.weekly_daily_knn import (
    KNN_VERSION,
    DailyKNNNeighbor,
    DailyKNNPrediction,
    WeeklyDailyKNN,
    predict_weekly_daily_knn,
)
from autoaxe.domain.weekly_daily_scaler import (
    MAX_RATIONAL_BITS,
    SCALER_VERSION,
    ScaledDailyRow,
    WeeklyDailyScaling,
)
from autoaxe.domain.weekly_dataset import MAX_DATASET_ANCHORS, MAX_DATASET_ROWS, _bounded
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_research import PriceFix, ResearchLabel, Target, _label
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

type ScoreStatus = Literal["NOT_YET_ISSUED", "FEATURE_DROPPED", "ABSTAINED", "UNRESOLVED", "SCORED"]


@dataclass(frozen=True)
class WeeklyDailyComparisonIssue:
    knn: WeeklyDailyKNN
    train_count: int
    up_count: int
    baseline_probability_exact: Fraction | None


@dataclass(frozen=True)
class DailyComparisonRow:
    anchor: WeeklyAnchor
    status: ScoreStatus
    reason: str | None
    baseline_probability_exact: Fraction | None
    knn_probability_exact: Fraction | None
    label: ResearchLabel | None


@dataclass(frozen=True)
class DailyComparisonMetrics:
    brier_exact: Fraction | None
    accuracy_exact: Fraction | None
    brier: Decimal | None
    accuracy: Decimal | None


@dataclass(frozen=True)
class WeeklyDailyComparisonScore:
    series_id: str
    target: Target
    window: BaselineWindow
    holdout_start: datetime
    score_at: datetime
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
    rows: tuple[DailyComparisonRow, ...]


def issue_weekly_daily_comparison(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: Sequence[WeeklyAnchor],
    rows: Sequence[PriceFix],
) -> WeeklyDailyComparisonIssue:
    """Issue both comparators on the *same* S56 development training cohort, once."""
    knn = predict_weekly_daily_knn(
        series_id=series_id, target=target, plan=plan, anchors=anchors, rows=rows
    )
    train = knn.scaling.fold.train
    n, up = len(train), sum(r.label.up for r in train)
    return WeeklyDailyComparisonIssue(knn, n, up, Fraction(up, n) if n else None)


def _cut(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("aware comparison scoring cut required")
    try:
        return utc_datetime(value)
    except OverflowError as exc:
        raise ValueError("comparison cut outside UTC range") from exc


def _frozen_fixes(
    fixes: tuple[PriceFix, ...], anchor: WeeklyAnchor, fold: WeeklyDailyFeatureFold
) -> None:
    if (
        type(fixes) is not tuple
        or len(fixes) != 6
        or any(
            type(p) is not PriceFix
            or p.series_id != fold.series_id
            or _basis(p) != fold.basis
            or p.final is not True
            or type(p.revision) is not int
            or p.revision < 1
            or type(p.ref) is not str
            or not p.ref.strip()
            or type(p.price) is not Decimal
            or not p.price.is_finite()
            or p.price <= 0
            or p.event_at > min(p.available_at, p.ingested_at)
            or max(p.available_at, p.ingested_at) > anchor.cutoff
            for p in fixes
        )
        or any(left.event_at >= right.event_at for left, right in pairwise(fixes))
    ):
        raise ValueError("invalid frozen six-fix comparison provenance")


def _check_vote(p: DailyKNNPrediction, lookup: dict[WeeklyAnchor, WeeklyDailyTrainRow]) -> None:
    if type(p.neighbors) is not tuple:
        raise ValueError("invalid frozen neighbor list")
    if p.reason is not None:
        if p.neighbors or p.probability_exact is not None or p.probability is not None:
            raise ValueError("abstained comparison row discloses a vote")
        return
    if (
        len(p.neighbors) != 3
        or any(type(n) is not DailyKNNNeighbor for n in p.neighbors)
        or len({n.anchor for n in p.neighbors}) != 3
    ):
        raise ValueError("expected three distinct frozen neighbors")
    keys = []
    for n in p.neighbors:
        if type(n) is not DailyKNNNeighbor or n.anchor not in lookup:
            raise ValueError("unknown frozen comparison neighbor")
        origin = lookup[n.anchor]
        if (
            n.feature_refs != tuple(f.ref for f in origin.feature_fixes)
            or n.label_refs != origin.label.refs
            or n.known_at != origin.label.known_at
            or n.up is not origin.label.up
            or type(n.distance_squared) is not Fraction
            or n.distance_squared < 0
            or max(
                n.distance_squared.numerator.bit_length(),
                n.distance_squared.denominator.bit_length(),
            )
            > MAX_RATIONAL_BITS
        ):
            raise ValueError("comparison neighbor differs from frozen training evidence")
        keys.append((n.distance_squared, n.anchor.cutoff, n.feature_refs))
    share = Fraction(sum(n.up for n in p.neighbors), 3)
    if (
        keys != sorted(keys)
        or type(p.probability_exact) is not Fraction
        or p.probability_exact != share
        or type(p.probability) is not Decimal
        or not p.probability.is_finite()
        or p.probability != _decimal(share, _report_context())
    ):
        raise ValueError("frozen comparison probabilities or distance order disagree")


def _scaled_row(
    row: ScaledDailyRow, anchor: WeeklyAnchor, global_reason: str | None, *, validation: bool
) -> None:
    if type(row) is not ScaledDailyRow or row.anchor != anchor:
        raise ValueError("frozen scaling row identity differs")
    if global_reason is not None or row.reason is not None:
        expected = global_reason or ("validation_numeric_limit" if validation else None)
        if row.reason != expected or row.z is not None:
            raise ValueError("invalid frozen scaling row abstention")
    elif (
        type(row.z) is not tuple
        or len(row.z) != 5
        or any(type(z) is not Decimal or not z.is_finite() for z in row.z)
    ):
        raise ValueError("expected five frozen standardized coordinates")


def _join(
    issue: WeeklyDailyComparisonIssue,
) -> list[tuple[WeeklyAnchor, DailyKNNPrediction | None]]:
    """Check internal identities of a trusted in-process issue, not a durable authentication."""
    if type(issue) is not WeeklyDailyComparisonIssue or type(issue.knn) is not WeeklyDailyKNN:
        raise ValueError("expected frozen daily comparison issue")
    knn = issue.knn
    if (
        type(knn.scaling) is not WeeklyDailyScaling
        or type(knn.scaling.fold) is not WeeklyDailyFeatureFold
    ):
        raise ValueError("expected frozen comparison scaling and fold")
    scaling, fold = knn.scaling, knn.scaling.fold
    w = fold.window
    if (
        knn.version != KNN_VERSION
        or type(knn.k) is not int
        or knn.k != 3
        or type(fold.series_id) is not str
        or not fold.series_id.strip()
        or type(fold.target) is not str
        or fold.target not in get_args(Target)
        or not isinstance(w, BaselineWindow)
        or not w.fit_at < w.validation_end <= fold.holdout_start
        or len(fold.train) + len(fold.validation) + len(fold.dropped) > MAX_DATASET_ANCHORS
    ):
        raise ValueError("invalid frozen comparison scope")
    n = len(fold.train)
    if (
        any(
            type(x) is not tuple
            for x in (
                fold.train,
                fold.validation,
                fold.dropped,
                scaling.train,
                scaling.validation,
                knn.predictions,
            )
        )
        or len(scaling.train) != n
        or len(scaling.validation) != len(fold.validation)
        or len(knn.predictions) != len(fold.validation)
        or any(type(t) is not WeeklyDailyTrainRow for t in fold.train)
        or any(type(v) is not WeeklyDailyValidationRow for v in fold.validation)
        or any(type(d) is not WeeklyDailyDroppedRow for d in fold.dropped)
    ):
        raise ValueError("invalid frozen comparison cohort shape")
    all_anchors = (
        [t.anchor for t in fold.train]
        + [v.anchor for v in fold.validation]
        + [d.anchor for d in fold.dropped]
    )
    if any(type(a) is not WeeklyAnchor for a in all_anchors) or len(
        {a.friday for a in all_anchors}
    ) != len(all_anchors):
        raise ValueError("duplicate or invalid frozen comparison Friday")
    lookup: dict[WeeklyAnchor, WeeklyDailyTrainRow] = {}
    for r, scaled_train in zip(fold.train, scaling.train, strict=True):
        _scaled_row(scaled_train, r.anchor, scaling.reason, validation=False)
        _frozen_fixes(r.feature_fixes, r.anchor, fold)
        if (
            r.anchor.cutoff >= w.fit_at
            or type(r.x) is not tuple
            or len(r.x) != 5
            or any(type(x) is not Fraction for x in r.x)
            or type(r.label) is not ResearchLabel
            or r.label.target_id != fold.target
            or r.label.known_at >= w.fit_at
            or type(r.label.up) is not bool
            or not r.label.return_pct.is_finite()
            or r.label.up != (r.label.return_pct > 0)
        ):
            raise ValueError("invalid frozen comparison training target")
        lookup[r.anchor] = r
    up = sum(r.label.up for r in fold.train)
    if (
        type(issue.train_count) is not int
        or type(issue.up_count) is not int
        or (issue.train_count, issue.up_count) != (n, up)
        or (
            issue.baseline_probability_exact is not None
            and type(issue.baseline_probability_exact) is not Fraction
        )
        or issue.baseline_probability_exact != (Fraction(up, n) if n else None)
    ):
        raise ValueError("comparison prevalence differs from its frozen cohort")
    if scaling.reason is not None:
        if scaling.fit is not None or scaling.reason != (
            "training_numeric_limit" if n else "no_training_rows"
        ):
            raise ValueError("invalid frozen comparison scaling abstention")
    elif (
        not n
        or scaling.fit is None
        or scaling.fit.version != SCALER_VERSION
        or type(scaling.fit.n_train) is not int
        or (scaling.fit.n_train, scaling.fit.fit_at, scaling.fit.basis) != (n, w.fit_at, fold.basis)
        or len(scaling.fit.columns) != 5
    ):
        raise ValueError("invalid frozen comparison scaler")
    global_reason = (
        "training_numeric_limit"
        if scaling.reason == "training_numeric_limit"
        else "insufficient_training_rows"
        if n < 3
        else None
    )
    if knn.reason != global_reason:
        raise ValueError("frozen comparison k-NN support disagrees")
    joined: list[tuple[WeeklyAnchor, DailyKNNPrediction | None]] = []
    for v, s, p in zip(fold.validation, scaling.validation, knn.predictions, strict=True):
        _scaled_row(s, v.anchor, scaling.reason, validation=True)
        _frozen_fixes(v.feature_fixes, v.anchor, fold)
        if (
            type(p) is not DailyKNNPrediction
            or type(v.x) is not tuple
            or len(v.x) != 5
            or any(type(x) is not Fraction for x in v.x)
            or v.anchor != p.anchor
            or p.feature_fixes != v.feature_fixes
            or (p.series_id, p.target) != (fold.series_id, fold.target)
            or (p.fit_at, p.validation_end) != (w.fit_at, w.validation_end)
            or not w.fit_at <= v.anchor.cutoff < w.validation_end
        ):
            raise ValueError("frozen comparison prediction does not match its validation row")
        if p.feature_fixes is not v.feature_fixes:
            _frozen_fixes(p.feature_fixes, p.anchor, fold)
        expected = global_reason or s.reason
        if (expected is not None and p.reason != expected) or (
            expected is None and p.reason not in (None, "distance_numeric_limit")
        ):
            raise ValueError("frozen comparison row abstention disagrees")
        _check_vote(p, lookup)
        joined.append((v.anchor, p))
    for d in fold.dropped:
        if d.split == "TRAIN" and d.anchor.cutoff < w.fit_at:
            continue
        if (
            d.split != "VALIDATION"
            or d.reason != "incomplete_features"
            or not w.fit_at <= d.anchor.cutoff < w.validation_end
        ):
            raise ValueError("invalid comparison drop provenance")
        joined.append((d.anchor, None))
    return sorted(joined, key=lambda item: item[0].cutoff)


@dataclass(frozen=True)
class _Forecast:
    anchor: WeeklyAnchor
    friday: PriceFix | None  # None only for a dropped feature vector.
    probability: Fraction | None
    reason: str | None


@dataclass(frozen=True)
class _ScoreInput:
    series_id: str
    target: Target
    window: BaselineWindow
    holdout_start: datetime
    baseline: Fraction | None
    forecasts: tuple[_Forecast, ...]


def _checked_join(
    issue: WeeklyDailyComparisonIssue,
) -> list[tuple[WeeklyAnchor, DailyKNNPrediction | None]]:
    try:
        return _join(issue)
    except (AttributeError, TypeError, OverflowError) as exc:
        raise ValueError("malformed frozen comparison issue") from exc


def _events(anchor: WeeklyAnchor, target: Target) -> tuple[datetime, ...]:
    monday = bounds(anchor.friday + timedelta(days=3), XNYS_VERSION)
    if monday is None:
        raise ValueError("paired comparison Friday has no reviewed Monday")
    if target == "MONDAY_INTRADAY":
        return monday
    return (monday[0] if target == "MONDAY_GAP" else monday[1],)


def _truth(
    friday: PriceFix,
    target: Target,
    events: tuple[datetime, ...],
    index: dict[datetime, list[PriceFix]],
    cut: datetime,
) -> ResearchLabel | str:
    picks = tuple(_admit(index, at, friday.series_id, cut) for at in events)
    start = picks[0] if target == "MONDAY_INTRADAY" else friday
    end = picks[-1]
    if start is None or end is None:
        return "target_unavailable_at_score"
    basis = _basis(friday)
    if _basis(start) != basis or _basis(end) != basis:
        return "target_basis_mismatch"
    label = _label(target, start, end)
    if label is None or label.known_at > cut:
        raise ValueError("inconsistent comparison target receipts")
    return label


def _metrics(loss: Fraction, correct: int, n: int) -> DailyComparisonMetrics:
    if not n:
        return DailyComparisonMetrics(None, None, None, None)
    brier, accuracy = loss / n, Fraction(correct, n)
    return DailyComparisonMetrics(
        brier, accuracy, _decimal(brier, _report_context()), _decimal(accuracy, _report_context())
    )


def score_weekly_daily_comparison(
    *, issue: WeeklyDailyComparisonIssue, score_at: datetime, rows: Sequence[PriceFix]
) -> WeeklyDailyComparisonScore:
    """Score frozen probabilities on the same mutually issued, knowable outcomes."""
    cut = _cut(score_at)
    joined = _checked_join(issue)
    fold = issue.knn.scaling.fold
    frozen = _ScoreInput(
        fold.series_id,
        fold.target,
        fold.window,
        fold.holdout_start,
        issue.baseline_probability_exact,
        tuple(
            _Forecast(a, p.feature_fixes[-1], p.probability_exact, p.reason)
            if p is not None
            else _Forecast(a, None, None, "incomplete_features")
            for a, p in joined
        ),
    )
    return _score_frozen(frozen, cut, rows)


def _score_frozen(
    frozen: _ScoreInput, cut: datetime, rows: Sequence[PriceFix]
) -> WeeklyDailyComparisonScore:
    """Shared matched-score kernel; callers have already verified their issue representation."""
    if not frozen.window.fit_at < cut < frozen.holdout_start:
        raise ValueError("score cut must follow fitting and precede the final holdout")
    raw = _bounded(rows, MAX_DATASET_ROWS, "score price rows")
    if any(not isinstance(r, PriceFix) for r in raw):
        raise ValueError("weekly comparison requires score price fixes")
    base = frozen.baseline
    # Do not even select target receipts for future, dropped or unpaired rows.
    slots = {
        p.anchor: _events(p.anchor, frozen.target)
        for p in frozen.forecasts
        if p.anchor.cutoff <= cut and base is not None and p.probability is not None
    }
    index: dict[datetime, list[PriceFix]] = {at: [] for events in slots.values() for at in events}
    if index:
        for r in raw:
            if r.series_id == frozen.series_id and r.event_at in index:
                index[r.event_at].append(r)
    results: list[DailyComparisonRow] = []
    base_abstained = knn_abstained = 0
    loss_b = loss_k = Fraction(0)
    good_b = good_k = 0
    for pred in frozen.forecasts:
        anchor = pred.anchor
        if anchor.cutoff > cut:
            row = DailyComparisonRow(anchor, "NOT_YET_ISSUED", None, None, None, None)
        elif pred.friday is None:
            row = DailyComparisonRow(
                anchor, "FEATURE_DROPPED", "incomplete_features", None, None, None
            )
        elif base is None or pred.probability is None:
            base_abstained += base is None
            knn_abstained += pred.probability is None
            row = DailyComparisonRow(
                anchor,
                "ABSTAINED",
                "no_training_rows" if base is None else pred.reason,
                base,
                pred.probability,
                None,
            )
        else:
            other = pred.probability
            actual = _truth(pred.friday, frozen.target, slots[anchor], index, cut)
            if isinstance(actual, str):
                row = DailyComparisonRow(anchor, "UNRESOLVED", actual, base, other, None)
            else:
                up = int(actual.up)
                loss_b += (base - up) ** 2
                loss_k += (other - up) ** 2
                good_b += (base > Fraction(1, 2)) == actual.up
                good_k += (other > Fraction(1, 2)) == actual.up
                row = DailyComparisonRow(anchor, "SCORED", None, base, other, actual)
        results.append(row)
    out = tuple(results)
    scored = sum(r.status == "SCORED" for r in out)
    unresolved = sum(r.status == "UNRESOLVED" for r in out)
    return WeeklyDailyComparisonScore(
        frozen.series_id,
        frozen.target,
        frozen.window,
        frozen.holdout_start,
        cut,
        len(out),
        sum(r.status == "NOT_YET_ISSUED" for r in out),
        sum(r.status == "FEATURE_DROPPED" for r in out),
        base_abstained,
        knn_abstained,
        scored + unresolved,
        unresolved,
        scored,
        _metrics(loss_b, good_b, scored),
        _metrics(loss_k, good_k, scored),
        out,
    )

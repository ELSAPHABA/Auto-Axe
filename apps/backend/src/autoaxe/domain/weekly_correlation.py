"""Descriptive feature/return correlations for one synthetic development training fold."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from typing import Literal, get_args

from autoaxe.domain.synthetic_weekly_sharpe import _sqrt34
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_fold import TrainWeek, WeeklyAnchor, build_weekly_fold
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_research import PriceFix, Target

CorrelationReason = Literal[
    "insufficient_pairs", "constant_feature", "constant_return", "constant_both"
]
_MAX_DIGITS = 1024
_MAX_ADJUSTED = 1024


@dataclass(frozen=True)
class WeeklyCorrelationResult:
    series_id: str
    target: Target
    window: BaselineWindow
    holdout_start: datetime
    n: int
    pearson: Decimal | None
    spearman: Decimal | None
    reason: CorrelationReason | None


def _number(value: Decimal) -> Fraction:
    if not isinstance(value, Decimal):
        raise ValueError("weekly correlation requires finite Decimal values")
    value = Decimal(value)
    if not value.is_finite():
        raise ValueError("weekly correlation requires finite Decimal values")
    if value.is_zero():
        return Fraction(0)
    # A compact exponent must not expand an unbounded integer in this fixture.
    if abs(value.adjusted()) > _MAX_ADJUSTED or len(value.as_tuple().digits) > _MAX_DIGITS:
        raise ValueError("weekly correlation value exceeds synthetic numeric bounds")
    return Fraction(value)


def _ranks(values: tuple[Fraction, ...]) -> tuple[Fraction, ...]:
    counts = Counter(values)
    ranks = {}
    start = 1
    for value, count in sorted(counts.items()):
        ranks[value] = Fraction(2 * start + count - 1, 2)
        start += count
    return tuple(ranks[value] for value in values)


def _correlation(x: tuple[Fraction, ...], y: tuple[Fraction, ...]) -> Decimal:
    n = len(x)
    sx, sy = sum(x, Fraction()), sum(y, Fraction())
    cov = n * sum((a * b for a, b in zip(x, y, strict=True)), Fraction()) - sx * sy
    vx = n * sum((a * a for a in x), Fraction()) - sx * sx
    vy = n * sum((b * b for b in y), Fraction()) - sy * sy
    return _sqrt34(cov * cov / (vx * vy), negative=cov < 0)


def _development_pairs(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
) -> tuple[BaselineWindow, tuple[TrainWeek, ...], tuple[Fraction, ...], tuple[Fraction, ...]]:
    """Resolve raw training evidence once, including the exact guarded feature/return values."""
    if not isinstance(series_id, str) or not series_id or type(target) is not str:
        raise ValueError("weekly correlation requires a series and target")
    if target not in get_args(Target):
        raise ValueError("invalid weekly correlation target")
    if not isinstance(plan, DevelopmentPlan) or len(plan.windows) != 1:
        raise ValueError("weekly correlation requires exactly one development window")
    window = plan.windows[0]
    if not isinstance(window, BaselineWindow) or not (
        window.fit_at < window.validation_end <= plan.holdout_start
    ):
        raise ValueError("weekly correlation window must precede the final holdout")
    fit = window.fit_at
    fold = build_weekly_fold(
        series_id,
        target,
        tuple(a for a in anchors if a.cutoff < fit),
        tuple(
            r
            for r in rows
            if r.series_id == series_id and r.available_at < fit and r.ingested_at < fit
        ),
        fit,
        window.validation_end,
    )
    basis = {(w.feature.currency, w.feature.adjustment, w.feature.generation) for w in fold.train}
    if len(basis) > 1:
        raise ValueError("mixed weekly correlation feature basis")

    x = tuple(_number(w.feature.price) for w in fold.train)
    y = tuple(_number(w.label.return_pct) for w in fold.train)
    return window, fold.train, x, y


def summarize_development_correlation(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
) -> WeeklyCorrelationResult:
    """Pair the frozen Friday close with the S02 target return, not its direction.

    Only facts known strictly before the fit are offered to S05; neither
    validation nor final-holdout features or outcomes enter either statistic.
    Average ranks are computed on the exact admitted values, and each signed
    correlation is rounded once for display. Neither statistic selects a model.
    """
    window, _, x, y = _development_pairs(
        series_id=series_id, target=target, plan=plan, anchors=anchors, rows=rows
    )
    n = len(x)
    reason: CorrelationReason | None = None
    pearson = spearman = None
    if n < 2:
        reason = "insufficient_pairs"
    else:
        flat_x, flat_y = len(set(x)) == 1, len(set(y)) == 1
        if flat_x and flat_y:
            reason = "constant_both"
        elif flat_x:
            reason = "constant_feature"
        elif flat_y:
            reason = "constant_return"
        else:
            pearson = _correlation(x, y)
            spearman = _correlation(_ranks(x), _ranks(y))
    return WeeklyCorrelationResult(
        series_id, target, window, plan.holdout_start, n, pearson, spearman, reason
    )

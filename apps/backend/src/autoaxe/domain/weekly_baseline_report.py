"""Pooled synthetic held-out scores; no fitting, selection, or calibration."""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from fractions import Fraction
from itertools import pairwise

from autoaxe.domain.types import decimal_string, utc_datetime
from autoaxe.domain.weekly_baseline import BaselineFold
from autoaxe.domain.weekly_baseline_score import BaselineScore, _score_with_up_count
from autoaxe.domain.weekly_research import PriceFix, Target


@dataclass(frozen=True)
class BaselineReport:
    series_id: str
    target: Target
    score_at: datetime
    fold_scores: tuple[BaselineScore, ...]
    validation_count: int
    scored_count: int
    unknown_target_count: int
    abstained_count: int
    correct_count: int
    brier_score: Decimal | None
    accuracy: Decimal | None


def score_walk_forward_report(
    folds: tuple[BaselineFold, ...], rows: tuple[PriceFix, ...], score_at: datetime
) -> BaselineReport:
    """Pool scored rows, not fold means; missing targets and abstentions remain visible."""
    cut = utc_datetime(score_at)
    if not folds:
        raise ValueError("baseline report requires at least one fold")
    series_id, target = folds[0].series_id, folds[0].target
    if any((fold.series_id, fold.target) != (series_id, target) for fold in folds):
        raise ValueError("baseline report requires a single series and target")
    if any(left.window.validation_end > right.window.fit_at for left, right in pairwise(folds)):
        raise ValueError("baseline report windows must be ordered and disjoint")
    fridays = [anchor.friday for fold in folds for anchor in fold.validation_anchors]
    if len(set(fridays)) != len(fridays):
        raise ValueError("duplicate baseline report validation week")

    scores: list[BaselineScore] = []
    loss_sum = Fraction()
    correct_count = 0
    for fold in folds:
        score, up = _score_with_up_count(fold, rows, cut)
        scores.append(score)
        if score.scored_count:
            probability = fold.fit.probability
            assert probability is not None
            p = Fraction(decimal_string(probability))
            down = score.scored_count - up
            loss_sum += (1 - p) ** 2 * up + p**2 * down
            correct_count += up if p > Fraction(1, 2) else down

    scored_count = sum(score.scored_count for score in scores)
    brier = accuracy = None
    if scored_count:
        with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
            brier = Decimal(loss_sum.numerator) / Decimal(loss_sum.denominator * scored_count)
            accuracy = Decimal(correct_count) / Decimal(scored_count)
    return BaselineReport(
        series_id,
        target,
        cut,
        tuple(scores),
        sum(score.validation_count for score in scores),
        scored_count,
        sum(score.unknown_target_count for score in scores),
        sum(score.abstained_count for score in scores),
        correct_count,
        brier,
        accuracy,
    )

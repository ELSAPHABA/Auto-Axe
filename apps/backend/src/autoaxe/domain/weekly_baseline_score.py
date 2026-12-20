"""Offline scoring of frozen, synthetic held-out weekly baseline predictions."""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import get_args

from autoaxe.domain.types import utc_datetime
from autoaxe.domain.weekly_baseline import BaselineFold, BaselineWindow
from autoaxe.domain.weekly_research import PriceFix, Target, resolve_weekly_inputs


@dataclass(frozen=True)
class BaselineScore:
    series_id: str
    target: Target
    window: BaselineWindow
    score_at: datetime
    validation_count: int
    scored_count: int
    unknown_target_count: int
    abstained_count: int
    brier_score: Decimal | None
    accuracy: Decimal | None


def score_baseline_fold(
    fold: BaselineFold, rows: tuple[PriceFix, ...], score_at: datetime
) -> BaselineScore:
    """Score only matching held-out targets with facts known at the separate as-of cut."""
    return _score_with_up_count(fold, rows, score_at)[0]


def _score_with_up_count(
    fold: BaselineFold, rows: tuple[PriceFix, ...], score_at: datetime
) -> tuple[BaselineScore, int]:
    cut = utc_datetime(score_at)
    fit = utc_datetime(fold.window.fit_at)
    end = utc_datetime(fold.window.validation_end)
    anchors = fold.validation_anchors
    if (
        not fold.series_id
        or fold.target not in get_args(Target)
        or fit >= end
        or len({anchor.friday for anchor in anchors}) != len(anchors)
        or any(not fit <= anchor.cutoff < end for anchor in anchors)
    ):
        raise ValueError("invalid held-out fold scope")
    if cut <= fit or any(cut <= anchor.cutoff for anchor in anchors):
        raise ValueError("scoring cut must follow the prediction cut")

    probability = fold.fit.probability
    predictions = fold.predictions
    if probability is None:
        if predictions or fold.fit.abstention != "no_training_rows":
            raise ValueError("invalid baseline abstention")
        return (
            BaselineScore(
                fold.series_id,
                fold.target,
                fold.window,
                cut,
                len(anchors),
                0,
                0,
                len(anchors),
                None,
                None,
            ),
            0,
        )
    if (
        fold.fit.abstention is not None
        or not isinstance(probability, Decimal)
        or not probability.is_finite()
        or not 0 <= probability <= 1
        or len(predictions) != len(anchors)
        or {prediction.anchor for prediction in predictions} != set(anchors)
        or any(
            prediction.series_id != fold.series_id
            or prediction.target != fold.target
            or prediction.fit_at != fit
            or prediction.validation_end != end
            or prediction.probability != probability
            for prediction in predictions
        )
    ):
        raise ValueError("invalid held-out predictions")

    scored = up = 0
    for prediction in predictions:
        selected = resolve_weekly_inputs(
            prediction.anchor.friday, fold.series_id, prediction.anchor.cutoff, cut, rows
        )
        if selected.excluded_reason is not None or selected.friday_close != prediction.feature:
            raise ValueError("frozen Friday feature differs from held-out prediction")
        label = next(
            (item for item in selected.research().labels if item.target_id == fold.target), None
        )
        if label is not None:
            scored += 1
            up += int(label.up)

    brier = accuracy = None
    if scored:
        down = scored - up
        with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
            brier = ((1 - probability) ** 2 * up + probability**2 * down) / scored
            # The fixture uses non-up at an exactly even prediction.
            accuracy = Decimal(up if probability > Decimal("0.5") else down) / scored
    return (
        BaselineScore(
            fold.series_id,
            fold.target,
            fold.window,
            cut,
            len(anchors),
            scored,
            len(anchors) - scored,
            0,
            brier,
            accuracy,
        ),
        up,
    )

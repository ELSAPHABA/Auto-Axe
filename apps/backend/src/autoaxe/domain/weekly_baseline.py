"""Synthetic walk-forward constant prevalence from strictly historical training rows."""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from itertools import pairwise
from typing import Literal

from autoaxe.domain.types import utc_datetime
from autoaxe.domain.weekly_fold import WeeklyAnchor, build_weekly_fold
from autoaxe.domain.weekly_research import PriceFix, Target


@dataclass(frozen=True)
class BaselineWindow:
    fit_at: datetime
    validation_end: datetime

    def __post_init__(self) -> None:
        fit_at = utc_datetime(self.fit_at)
        end = utc_datetime(self.validation_end)
        if fit_at >= end:
            raise ValueError("invalid baseline validation window")
        object.__setattr__(self, "fit_at", fit_at)
        object.__setattr__(self, "validation_end", end)


@dataclass(frozen=True)
class BaselineFit:
    train_count: int
    up_count: int
    probability: Decimal | None
    abstention: Literal["no_training_rows"] | None


@dataclass(frozen=True)
class BaselinePrediction:
    series_id: str
    target: Target
    anchor: WeeklyAnchor
    feature: PriceFix
    fit_at: datetime
    validation_end: datetime
    probability: Decimal


@dataclass(frozen=True)
class BaselineFold:
    series_id: str
    target: Target
    window: BaselineWindow
    fit: BaselineFit
    validation_anchors: tuple[WeeklyAnchor, ...]
    predictions: tuple[BaselinePrediction, ...]


def walk_forward_baseline(
    series_id: str,
    target: Target,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
    windows: tuple[BaselineWindow, ...],
) -> tuple[BaselineFold, ...]:
    """Refit at each cutoff and emit no outcomes for held-out validation weeks."""
    if any(left.validation_end > right.fit_at for left, right in pairwise(windows)):
        raise ValueError("baseline windows must be ordered and disjoint")

    result: list[BaselineFold] = []
    for window in windows:
        fold = build_weekly_fold(
            series_id, target, anchors, rows, window.fit_at, window.validation_end
        )
        train_count = len(fold.train)
        up_count = sum(item.label.up for item in fold.train)
        probability = None
        predictions: tuple[BaselinePrediction, ...] = ()
        if train_count:
            with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
                probability = Decimal(up_count) / Decimal(train_count)
            predictions = tuple(
                BaselinePrediction(
                    series_id,
                    target,
                    week.anchor,
                    week.feature,
                    window.fit_at,
                    window.validation_end,
                    probability,
                )
                for week in fold.validation
            )
        result.append(
            BaselineFold(
                series_id,
                target,
                window,
                BaselineFit(
                    train_count,
                    up_count,
                    probability,
                    None if train_count else "no_training_rows",
                ),
                tuple(week.anchor for week in fold.validation),
                predictions,
            )
        )
    return tuple(result)

"""Separate offline development fits from a predeclared final holdout."""

from dataclasses import dataclass
from datetime import datetime

from autoaxe.domain.types import utc_datetime
from autoaxe.domain.weekly_baseline import BaselineFold, BaselineWindow, walk_forward_baseline
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_research import PriceFix, Target


@dataclass(frozen=True)
class DevelopmentPlan:
    holdout_start: datetime
    windows: tuple[BaselineWindow, ...]

    def __post_init__(self) -> None:
        boundary = utc_datetime(self.holdout_start)
        if any(
            window.fit_at >= boundary or window.validation_end > boundary for window in self.windows
        ):
            raise ValueError("development windows must precede the final holdout")
        object.__setattr__(self, "holdout_start", boundary)


def fit_development_baseline(
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
) -> tuple[BaselineFold, ...]:
    """Pass only pre-holdout evidence into development; do not score the holdout."""
    boundary = plan.holdout_start
    development_anchors = tuple(anchor for anchor in anchors if anchor.cutoff < boundary)
    development_rows = tuple(
        row for row in rows if row.available_at < boundary and row.ingested_at < boundary
    )
    return walk_forward_baseline(
        series_id, target, development_anchors, development_rows, plan.windows
    )

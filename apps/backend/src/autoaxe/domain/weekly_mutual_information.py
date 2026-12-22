"""Descriptive mutual information of a predeclared synthetic price bin and return sign."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from autoaxe.domain.synthetic_weekly_sharpe import _report_context
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_conditional_frequency import (
    SyntheticFridayCloseThreshold,
    summarize_development_conditional_frequency,
)
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_research import PriceFix, Target


@dataclass(frozen=True)
class WeeklyUpContingency:
    below_nonpositive: int
    below_positive: int
    at_or_above_nonpositive: int
    at_or_above_positive: int
    below_total: int
    at_or_above_total: int
    nonpositive_total: int
    positive_total: int


@dataclass(frozen=True)
class WeeklyMutualInformationResult:
    series_id: str
    target: Target
    window: BaselineWindow
    holdout_start: datetime
    threshold: SyntheticFridayCloseThreshold
    n: int
    table: WeeklyUpContingency
    bits: Decimal | None


def _bits(table: WeeklyUpContingency, n: int) -> Decimal | None:
    if not n:
        return None
    a, b = table.below_nonpositive, table.below_positive
    c, d = table.at_or_above_nonpositive, table.at_or_above_positive
    if a * d == b * c:
        # Exact independence also covers a constant price bin or return sign.
        return Decimal(0)

    work = _report_context()
    work.prec = 96 + 4 * len(str(n))
    ln_two = work.ln(Decimal(2))
    total = Decimal(0)
    for count, row, col in (
        (a, table.below_total, table.nonpositive_total),
        (b, table.below_total, table.positive_total),
        (c, table.at_or_above_total, table.nonpositive_total),
        (d, table.at_or_above_total, table.positive_total),
    ):
        if count:
            ratio = work.divide(Decimal(n * count), Decimal(row * col))
            log2_ratio = work.divide(work.ln(ratio), ln_two)
            weight = work.divide(Decimal(count), Decimal(n))
            total = work.add(total, work.multiply(weight, log2_ratio))
    return _report_context().plus(total)


def summarize_development_mutual_information(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
    threshold: SyntheticFridayCloseThreshold,
) -> WeeklyMutualInformationResult:
    """Measure association on the same S45 cohort, not prediction, causation, or a trade."""
    cohort = summarize_development_conditional_frequency(
        series_id=series_id,
        target=target,
        plan=plan,
        anchors=anchors,
        rows=rows,
        threshold=threshold,
    )
    below, high, all_rows = cohort.below, cohort.at_or_above, cohort.overall
    table = WeeklyUpContingency(
        below.n - below.up_count,
        below.up_count,
        high.n - high.up_count,
        high.up_count,
        below.n,
        high.n,
        all_rows.n - all_rows.up_count,
        all_rows.up_count,
    )
    return WeeklyMutualInformationResult(
        cohort.series_id,
        cohort.target,
        cohort.window,
        cohort.holdout_start,
        cohort.threshold,
        all_rows.n,
        table,
        _bits(table, all_rows.n),
    )

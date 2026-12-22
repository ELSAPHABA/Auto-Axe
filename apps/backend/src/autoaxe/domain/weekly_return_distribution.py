"""Descriptive distribution of one mature synthetic development target's signed returns."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from fractions import Fraction

from autoaxe.domain.synthetic_weekly_sharpe import _decimal, _report_context
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_correlation import _development_pairs
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_research import PriceFix, Target


@dataclass(frozen=True)
class WeeklyReturnStatistic:
    """Signed percentage points of return, exact on the stored S02 inputs."""

    exact_pct: Fraction
    pct: Decimal


@dataclass(frozen=True)
class WeeklyOutcomeFrequency:
    """A count and its share of the full cohort, not a percentage return."""

    count: int
    exact_rate: Fraction | None
    rate: Decimal | None


@dataclass(frozen=True)
class WeeklyReturnDistributionResult:
    series_id: str
    target: Target
    window: BaselineWindow
    holdout_start: datetime
    n: int
    mean: WeeklyReturnStatistic | None
    median: WeeklyReturnStatistic | None
    p05: WeeklyReturnStatistic | None
    loss: WeeklyOutcomeFrequency
    flat: WeeklyOutcomeFrequency
    up: WeeklyOutcomeFrequency


def _statistic(value: Fraction) -> WeeklyReturnStatistic:
    return WeeklyReturnStatistic(value, _decimal(value, _report_context()))


def _frequency(count: int, n: int) -> WeeklyOutcomeFrequency:
    if not n:
        return WeeklyOutcomeFrequency(0, None, None)
    share = Fraction(count, n)
    return WeeklyOutcomeFrequency(count, share, _decimal(share, _report_context()))


def summarize_development_return_distribution(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
) -> WeeklyReturnDistributionResult:
    """Use all mature returns, including zeros, without estimating future returns or loss risk."""
    window, _, _, returns = _development_pairs(
        series_id=series_id, target=target, plan=plan, anchors=anchors, rows=rows
    )
    n = len(returns)
    mean = median = p05 = None
    if n:
        ordered = sorted(returns)
        mean = _statistic(sum(returns, Fraction()) / n)
        median = _statistic((ordered[(n - 1) // 2] + ordered[n // 2]) / 2)
        # One-based nearest rank ceil(n/20); no interpolation or forced negative sign.
        p05 = _statistic(ordered[(n - 1) // 20])
    loss = sum(value < 0 for value in returns)
    up = sum(value > 0 for value in returns)
    return WeeklyReturnDistributionResult(
        series_id,
        target,
        window,
        plan.holdout_start,
        n,
        mean,
        median,
        p05,
        _frequency(loss, n),
        _frequency(n - loss - up, n),
        _frequency(up, n),
    )

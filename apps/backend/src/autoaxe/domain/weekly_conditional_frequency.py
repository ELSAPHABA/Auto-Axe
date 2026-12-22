"""Historical conditional up-frequencies for one predeclared synthetic Friday-close threshold."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from fractions import Fraction

from autoaxe.domain.synthetic_weekly_sharpe import _report_context
from autoaxe.domain.types import utc_datetime
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_correlation import _development_pairs, _number
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_research import PriceFix, Target


@dataclass(frozen=True)
class SyntheticFridayCloseThreshold:
    """The declaration is a fixture assertion, not an independently timestamped record."""

    series_id: str
    currency: str
    adjustment: str
    generation: str
    value: Decimal
    declared_at: datetime


@dataclass(frozen=True)
class WeeklyUpFrequency:
    n: int
    up_count: int
    exact_rate: Fraction | None
    rate: Decimal | None


@dataclass(frozen=True)
class WeeklyConditionalFrequencyResult:
    series_id: str
    target: Target
    window: BaselineWindow
    holdout_start: datetime
    threshold: SyntheticFridayCloseThreshold
    overall: WeeklyUpFrequency
    below: WeeklyUpFrequency
    at_or_above: WeeklyUpFrequency


def _text(value: str) -> str:
    if not isinstance(value, str) or not str.strip(value):
        raise ValueError("a nonempty threshold series and price basis are required")
    return str.__str__(value)


def _threshold(
    raw: SyntheticFridayCloseThreshold,
) -> tuple[SyntheticFridayCloseThreshold, Fraction]:
    if not isinstance(raw, SyntheticFridayCloseThreshold):
        raise ValueError("an explicit synthetic Friday close threshold is required")
    value = _number(raw.value)
    if value <= 0:
        raise ValueError("Friday close threshold must be positive")
    stamp = raw.declared_at
    if not isinstance(stamp, datetime):
        raise ValueError("timezone-aware threshold declaration required")
    if type(stamp) is not datetime:
        stamp = datetime.combine(datetime.date(stamp), datetime.timetz(stamp))
    try:
        declared = utc_datetime(stamp)
    except OverflowError as exc:
        raise ValueError("threshold declaration outside UTC datetime range") from exc
    return (
        SyntheticFridayCloseThreshold(
            _text(raw.series_id),
            _text(raw.currency),
            _text(raw.adjustment),
            _text(raw.generation),
            Decimal(raw.value),
            declared,
        ),
        value,
    )


def _frequency(n: int, up: int) -> WeeklyUpFrequency:
    if not n:
        return WeeklyUpFrequency(0, 0, None, None)
    return WeeklyUpFrequency(
        n, up, Fraction(up, n), _report_context().divide(Decimal(up), Decimal(n))
    )


def summarize_development_conditional_frequency(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
    threshold: SyntheticFridayCloseThreshold,
) -> WeeklyConditionalFrequencyResult:
    """Describe the same mature training pairs as S44; do not fit or recommend a threshold."""
    declared, value = _threshold(threshold)
    if declared.series_id != series_id:
        raise ValueError("threshold series differs from the requested series")
    window, train, x, y = _development_pairs(
        series_id=series_id, target=target, plan=plan, anchors=anchors, rows=rows
    )
    if declared.declared_at >= window.fit_at or (
        train and declared.declared_at >= min(w.feature.event_at for w in train)
    ):
        raise ValueError("threshold must be declared before fitting and the first admitted close")
    if train:
        feature = train[0].feature
        if (declared.currency, declared.adjustment, declared.generation) != (
            feature.currency,
            feature.adjustment,
            feature.generation,
        ):
            raise ValueError("threshold price basis differs from the admitted feature basis")

    low_n = low_up = high_up = 0
    for price, change in zip(x, y, strict=True):
        if price < value:
            low_n += 1
            low_up += int(change > 0)
        else:
            high_up += int(change > 0)
    return WeeklyConditionalFrequencyResult(
        series_id,
        target,
        window,
        plan.holdout_start,
        declared,
        _frequency(len(x), low_up + high_up),
        _frequency(low_n, low_up),
        _frequency(len(x) - low_n, high_up),
    )

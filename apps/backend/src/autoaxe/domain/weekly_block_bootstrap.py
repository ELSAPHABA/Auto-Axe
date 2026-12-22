"""Moving-block resampling of a mature synthetic development cohort's observed up fraction."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction
from itertools import accumulate
from random import Random
from typing import Literal

from autoaxe.domain.types import utc_datetime
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_conditional_frequency import WeeklyUpFrequency, _frequency
from autoaxe.domain.weekly_correlation import _development_pairs
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_research import PriceFix, Target

BootstrapReason = Literal["insufficient_weeks", "uncovered_weeks", "insufficient_blocks"]
_WEEK = timedelta(days=7)


@dataclass(frozen=True)
class SyntheticBlockBootstrapPlan:
    block_length: int
    replicates: int
    seed: int
    declared_at: datetime


@dataclass(frozen=True)
class WeeklyBlockBootstrapResult:
    series_id: str
    target: Target
    window: BaselineWindow
    holdout_start: datetime
    sampling: SyntheticBlockBootstrapPlan
    observed: WeeklyUpFrequency
    eligible_blocks: int
    covered_weeks: int
    replicate_up_counts: tuple[int, ...]
    lower: Fraction | None
    upper: Fraction | None
    reason: BootstrapReason | None


def _sampling(raw: SyntheticBlockBootstrapPlan) -> SyntheticBlockBootstrapPlan:
    if not isinstance(raw, SyntheticBlockBootstrapPlan):
        raise ValueError("an explicit synthetic block-bootstrap plan is required")
    for value, lo, hi, name in (
        (raw.block_length, 2, 52, "block length"),
        (raw.replicates, 20, 1024, "replicates"),
        (raw.seed, 0, 2**32 - 1, "seed"),
    ):
        if type(value) is not int or not lo <= value <= hi:
            raise ValueError(f"invalid synthetic bootstrap {name}")
    stamp = raw.declared_at
    if not isinstance(stamp, datetime):
        raise ValueError("timezone-aware bootstrap declaration required")
    if type(stamp) is not datetime:
        stamp = datetime.combine(datetime.date(stamp), datetime.timetz(stamp))
    try:
        declared = utc_datetime(stamp)
    except OverflowError as exc:
        raise ValueError("bootstrap declaration outside UTC datetime range") from exc
    return SyntheticBlockBootstrapPlan(raw.block_length, raw.replicates, raw.seed, declared)


def _blocks(fridays: tuple[date, ...], length: int) -> tuple[list[int], int]:
    """Count each Friday once, even when it participates in overlapping source blocks."""
    starts: list[int] = []
    covered = run_start = 0
    for end in range(1, len(fridays) + 1):
        if end < len(fridays) and fridays[end] - fridays[end - 1] == _WEEK:
            continue
        if end - run_start >= length:
            starts.extend(range(run_start, end - length + 1))
            covered += end - run_start
        run_start = end
    return starts, covered


def summarize_development_block_bootstrap(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
    sampling: SyntheticBlockBootstrapPlan,
) -> WeeklyBlockBootstrapResult:
    """Sample overlapping complete calendar-week blocks uniformly with replacement.

    Independent block draws may be joined; no source block spans a missing week.
    Each replicate contains exactly n observations: truncate only the last draw's
    chronological tail. The fixed nearest-rank 2.5%/97.5% endpoints describe these
    synthetic replicates, not a calibrated coverage guarantee or forecast.
    """
    spec = _sampling(sampling)
    window, train, _, y = _development_pairs(
        series_id=series_id, target=target, plan=plan, anchors=anchors, rows=rows
    )
    n = len(train)
    if n > 1024:
        raise ValueError("bootstrap exceeds the synthetic training cohort bound")
    if spec.declared_at >= window.fit_at or (
        train and spec.declared_at >= min(w.feature.event_at for w in train)
    ):
        raise ValueError(
            "bootstrap plan must be declared before fitting and the first admitted close"
        )

    prefix = tuple(accumulate((int(v > 0) for v in y), initial=0))
    observed = _frequency(n, prefix[-1])
    length = spec.block_length
    starts, covered = _blocks(tuple(w.anchor.friday for w in train), length)
    counts: tuple[int, ...] = ()
    lower = upper = None
    reason: BootstrapReason | None = None
    if n < length:
        reason = "insufficient_weeks"
    elif covered != n:
        reason = "uncovered_weeks"
    elif len(starts) < 2:
        reason = "insufficient_blocks"
    else:
        rng = Random(spec.seed)
        samples: list[int] = []
        for _ in range(spec.replicates):
            up = 0
            for offset in range(0, n, length):
                start = starts[rng.randrange(len(starts))]
                take = min(length, n - offset)
                up += prefix[start + take] - prefix[start]
            samples.append(up)
        counts = tuple(samples)
        ordered = sorted(counts)
        lower = Fraction(ordered[(spec.replicates + 39) // 40 - 1], n)
        upper = Fraction(ordered[(39 * spec.replicates + 39) // 40 - 1], n)
    return WeeklyBlockBootstrapResult(
        series_id,
        target,
        window,
        plan.holdout_start,
        spec,
        observed,
        len(starts),
        covered,
        counts,
        lower,
        upper,
        reason,
    )

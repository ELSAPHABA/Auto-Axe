"""Fixed descriptive reliability bins on the actual matched S81 cohort.

Ten predeclared exact rational intervals, no additional fitting or calibration,
threshold selection, ranking, confidence bounds, or external decisions.
Only the already mutually scored synthetic outcomes enter either profile.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from fractions import Fraction

from autoaxe.domain.synthetic_weekly_sharpe import _decimal, _report_context
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_pooled_report import (
    WeeklyLogisticPooledReport,
    score_pooled_development_logistic_comparison,
)
from autoaxe.domain.weekly_research import PriceFix, Target

_BIN_COUNT = 10


@dataclass(frozen=True)
class WeeklyLogisticReliabilityBin:
    """Fixed interval, observed counts and exact sample quantities.

    Signed gap is mean predicted probability minus the observed up rate.
    Positive means overforecast in this sample, not a fitted correction.
    """

    index: int
    lower: Fraction
    upper: Fraction
    upper_inclusive: bool
    n: int
    up_count: int
    mean_probability_exact: Fraction | None
    observed_up_rate_exact: Fraction | None
    signed_gap_exact: Fraction | None
    absolute_gap_exact: Fraction | None
    mean_probability: Decimal | None
    observed_up_rate: Decimal | None
    signed_gap: Decimal | None
    absolute_gap: Decimal | None


@dataclass(frozen=True)
class WeeklyLogisticModelReliability:
    n: int
    up_count: int
    bins: tuple[WeeklyLogisticReliabilityBin, ...]
    ece_exact: Fraction | None
    ece: Decimal | None


@dataclass(frozen=True)
class WeeklyLogisticReliabilityReport:
    """The actual S81 report and two descriptive profiles on its matched support."""

    pooled: WeeklyLogisticPooledReport
    baseline: WeeklyLogisticModelReliability
    logistic: WeeklyLogisticModelReliability


def _bin_index(probability: Fraction) -> int:
    if type(probability) is not Fraction or not 0 < probability < 1:
        raise ValueError("reliability requires a strictly interior exact probability")
    # An actual native binary64 0.3 is less than exact 3/10. Do not round
    # its displayed value or divide by a floating-point bin width.
    return (_BIN_COUNT * probability.numerator) // probability.denominator


def _model_reliability(
    samples: tuple[tuple[Fraction, bool], ...],
) -> WeeklyLogisticModelReliability:
    counts = [0] * _BIN_COUNT
    up_counts = [0] * _BIN_COUNT
    totals = [Fraction(0)] * _BIN_COUNT
    for p, up in samples:
        index = _bin_index(p)
        if type(up) is not bool:
            raise ValueError("invalid reliability outcome")
        counts[index] += 1
        up_counts[index] += int(up)
        totals[index] += p

    display_context = _report_context()

    def view(value: Fraction | None) -> Decimal | None:
        return None if value is None else _decimal(value, display_context)

    bins: list[WeeklyLogisticReliabilityBin] = []
    weighted_gap = Fraction(0)
    for i, (n, up_count, total) in enumerate(zip(counts, up_counts, totals, strict=True)):
        mean = observed = gap = absolute = None
        if n:
            mean = total / n
            observed = Fraction(up_count, n)
            gap = mean - observed
            absolute = abs(gap)
            weighted_gap += n * absolute
        bins.append(
            WeeklyLogisticReliabilityBin(
                i,
                Fraction(i, _BIN_COUNT),
                Fraction(i + 1, _BIN_COUNT),
                i == _BIN_COUNT - 1,
                n,
                up_count,
                mean,
                observed,
                gap,
                absolute,
                view(mean),
                view(observed),
                view(gap),
                view(absolute),
            )
        )

    n_total = len(samples)
    ece = weighted_gap / n_total if n_total else None
    return WeeklyLogisticModelReliability(n_total, sum(up_counts), tuple(bins), ece, view(ece))


def assess_pooled_logistic_reliability(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    issue_rows: tuple[PriceFix, ...],
    outcome_rows: tuple[PriceFix, ...],
    score_at: datetime,
) -> WeeklyLogisticReliabilityReport:
    """Recompute S81 once and describe only the same scored outcomes for both models."""
    pooled = score_pooled_development_logistic_comparison(
        series_id=series_id,
        target=target,
        plan=plan,
        anchors=anchors,
        issue_rows=issue_rows,
        outcome_rows=outcome_rows,
        score_at=score_at,
    )
    base_samples: list[tuple[Fraction, bool]] = []
    log_samples: list[tuple[Fraction, bool]] = []
    for fold in pooled.fold_scores:
        for row in fold.rows:
            if row.status != "SCORED":
                continue
            base, logistic, label = (
                row.baseline_probability_exact,
                row.logistic_probability_exact,
                row.label,
            )
            if type(base) is not Fraction or type(logistic) is not Fraction or label is None:
                raise ValueError("invalid paired reliability score row")
            base_samples.append((base, label.up))
            log_samples.append((logistic, label.up))
    if len(base_samples) != pooled.scored_count:
        raise ValueError("reliability support differs from pooled score")
    return WeeklyLogisticReliabilityReport(
        pooled, _model_reliability(tuple(base_samples)), _model_reliability(tuple(log_samples))
    )

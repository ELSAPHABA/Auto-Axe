"""Allowlisted aggregate output shared by Friday report BFFs; no raw facts or forecasts."""

from collections import Counter
from fractions import Fraction
from typing import Annotated, Literal

from pydantic import Field

from autoaxe.adapters.contracts import Contract, UtcTime
from autoaxe.domain.synthetic_weekly_sharpe import _decimal, _report_context
from autoaxe.domain.types import decimal_string
from autoaxe.domain.weekly_dataset import _json
from autoaxe.domain.weekly_research import Target
from autoaxe.infrastructure.friday_research_registry import MAX_REPORT_BYTES

Count = Annotated[int, Field(strict=True, ge=0, le=4096)]
PositiveCount = Annotated[int, Field(strict=True, ge=1, le=4096)]
ExactRate = Annotated[
    str, Field(strict=True, max_length=1024, pattern=r"^(0|[1-9][0-9]*)/[1-9][0-9]*$")
]
DisplayRate = Annotated[str, Field(strict=True, max_length=128, pattern=r"^(0(\.[0-9]*[1-9])?|1)$")]
Reason = Literal[
    "incomplete_features",
    "no_training_rows",
    "insufficient_training_rows",
    "training_numeric_limit",
    "validation_numeric_limit",
    "distance_numeric_limit",
    "target_unavailable_at_score",
    "target_basis_mismatch",
]


class FridayResearchCounts(Contract):
    validation_count: Count
    not_yet_issued_count: Count
    feature_dropped_count: Count
    baseline_abstained_count: Count
    knn_abstained_count: Count
    paired_count: Count
    unresolved_count: Count
    scored_count: Count


class FridayResearchMetrics(Contract):
    brier_exact: ExactRate | None
    accuracy_exact: ExactRate | None
    brier: DisplayRate | None
    accuracy: DisplayRate | None


class FridayResearchSummary(Contract):
    counts: FridayResearchCounts
    reason_counts: dict[Reason, PositiveCount]
    baseline: FridayResearchMetrics
    knn: FridayResearchMetrics


class FridayResearchFold(FridayResearchSummary):
    fit_at: UtcTime
    validation_end: UtcTime


class ApprovedFridayResearchData(Contract):
    schema_id: Literal["friday-research-report-v1"] = Field(alias="schema")
    scope: Literal["synthetic-development"]
    mode: Literal["RESEARCH_EOD"]
    external_order_allowed: Literal[False]
    series_id: Annotated[str, Field(strict=True, min_length=1, max_length=256)]
    target: Target
    calendar_version: Literal["xnys_regular_2024_2028_reviewed_20261129"]
    score_at: UtcTime
    holdout_start: UtcTime
    folds: Annotated[tuple[FridayResearchFold, ...], Field(min_length=1, max_length=32)]
    pooled: FridayResearchSummary


class FridayResearchData(ApprovedFridayResearchData):
    """The original, fixed S63 demonstration remains narrower than an approved aggregate."""

    series_id: Literal["DEMO"]
    target: Literal["MONDAY_GAP"]


def _rate(raw: str | None, displayed: str | None) -> Fraction:
    if raw is None or displayed is None:
        raise ValueError("missing supported score")
    value = Fraction(raw)
    if (
        not 0 <= value <= 1
        or f"{value.numerator}/{value.denominator}" != raw
        or decimal_string(_decimal(value, _report_context())) != displayed
    ):
        raise ValueError("invalid aggregate score representation")
    return value


def _metrics(metrics: FridayResearchMetrics, n: int) -> tuple[Fraction, Fraction]:
    if n == 0:
        if any(value is not None for value in metrics.model_dump().values()):
            raise ValueError("scores without observations")
        return Fraction(0), Fraction(0)  # Neutral contributions for the weighted check only.
    brier = _rate(metrics.brier_exact, metrics.brier)
    accuracy = _rate(metrics.accuracy_exact, metrics.accuracy)
    if (accuracy * n).denominator != 1:
        raise ValueError("nonintegral classified count")
    return brier, accuracy


def _check_summary(item: FridayResearchSummary) -> tuple[Fraction, ...]:
    c, r = item.counts, item.reason_counts
    no_train = r.get("no_training_rows", 0)
    unresolved = r.get("target_basis_mismatch", 0) + r.get("target_unavailable_at_score", 0)
    dropped = r.get("incomplete_features", 0)
    if (
        c.validation_count
        != c.not_yet_issued_count + c.feature_dropped_count + c.knn_abstained_count + c.paired_count
        or c.paired_count != c.unresolved_count + c.scored_count
        or c.baseline_abstained_count > c.knn_abstained_count
        or c.baseline_abstained_count != no_train
        or c.unresolved_count != unresolved
        or c.feature_dropped_count != dropped
        or c.knn_abstained_count != sum(r.values()) - unresolved - dropped
    ):
        raise ValueError("inconsistent aggregate support or reason counts")
    return (*_metrics(item.baseline, c.scored_count), *_metrics(item.knn, c.scored_count))


def validate_approved_report(payload: bytes) -> ApprovedFridayResearchData:
    """Verify canonical S62 shape and internal aggregate arithmetic, not omitted raw truth."""
    if type(payload) is not bytes or not 0 < len(payload) <= MAX_REPORT_BYTES:
        raise ValueError("invalid report size")
    data = ApprovedFridayResearchData.model_validate_json(payload, strict=True)
    if (
        data.series_id.strip() != data.series_id
        or not data.series_id.isprintable()
        or _json(data.model_dump(mode="json", by_alias=True)) != payload
    ):
        raise ValueError("noncanonical or unsupported public report")
    counts: Counter[str] = Counter()
    reasons: Counter[Reason] = Counter()
    weighted = [Fraction(0) for _ in range(4)]
    previous_end = None
    for fold in data.folds:
        if (
            not fold.fit_at < fold.validation_end <= data.holdout_start
            or not fold.fit_at < data.score_at < data.holdout_start
            or (previous_end is not None and previous_end > fold.fit_at)
            or fold.counts.validation_count > 1024
        ):
            raise ValueError("invalid development window or fold size")
        previous_end = fold.validation_end
        counts.update(fold.counts.model_dump())
        reasons.update(fold.reason_counts)
        for i, value in enumerate(_check_summary(fold)):
            weighted[i] += value * fold.counts.scored_count
    item = data.pooled
    if dict(counts) != item.counts.model_dump() or dict(reasons) != item.reason_counts:
        raise ValueError("pooled support does not match folds")
    if any(
        a != b * item.counts.scored_count
        for a, b in zip(weighted, _check_summary(item), strict=True)
    ):
        raise ValueError("pooled score does not match supported folds")
    return data

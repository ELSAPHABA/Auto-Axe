"""Owner-only approved synthetic logistic evaluation aggregates, registry read only."""

import os
import re
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, HTTPException, Request
from pydantic import AfterValidator, Field, field_validator, model_validator
from starlette.concurrency import run_in_threadpool

from autoaxe.adapters.contracts import Contract, ErrorEnvelope, Meta
from autoaxe.adapters.friday_research_api import Sid, _owner, _reject_inputs
from autoaxe.application.approved_weekly_logistic_evaluation_report import (
    validate_weekly_logistic_evaluation_report,
)
from autoaxe.domain.weekly_daily_issue_artifact import _instant
from autoaxe.domain.weekly_dataset import MAX_DATASET_ANCHORS
from autoaxe.domain.weekly_research import Target
from autoaxe.infrastructure.weekly_logistic_evaluation_report_registry import (
    read_approved_weekly_logistic_evaluation_report,
)

router = APIRouter(prefix="/api/v1/dashboard/authorized", tags=["dashboard-authorized"])
_ENV_PREFIX = "AUTOAXE_WEEKLY_LOGISTIC_EVALUATION_REPORT_"
_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorEnvelope} for code in (400, 401, 403, 404, 503)
}
_DECIMAL_PATTERN = r"^(0|(?:[1-9]|[1-9][0-9]{0,32}[1-9])e(?:0|-?[1-9][0-9]{0,3}))$"
_UTC_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{6})?Z$"
_UINT_PATTERN = r"^(0|[1-9][0-9]*)$"
_MAX_RATIONAL_DIGITS = 700
_MAX_DECIMAL_EXPONENT = 1000


def _utc_text(value: str) -> str:
    _instant(value)
    return value


def _decimal_text(value: str) -> str:
    if re.fullmatch(_DECIMAL_PATTERN, value) is None or (
        value != "0" and abs(int(value.split("e", 1)[1])) > _MAX_DECIMAL_EXPONENT
    ):
        raise ValueError("invalid compact logistic metric Decimal")
    return value


def _fraction(value: list[str]) -> Fraction:
    numerator, denominator = map(int, value)
    if denominator <= 0:
        raise ValueError("invalid logistic metric denominator")
    result = Fraction(numerator, denominator)
    if [str(result.numerator), str(result.denominator)] != value:
        raise ValueError("noncanonical logistic metric fraction")
    return result


def _ratio_text(value: list[str]) -> list[str]:
    if any(re.fullmatch(_UINT_PATTERN, part) is None for part in value):
        raise ValueError("invalid logistic metric fraction component")
    _fraction(value)
    return value


Count = Annotated[int, Field(strict=True, ge=0, le=MAX_DATASET_ANCHORS)]
UtcText = Annotated[
    str,
    Field(strict=True, min_length=20, max_length=27, pattern=_UTC_PATTERN),
    AfterValidator(_utc_text),
]
DecimalText = Annotated[
    str,
    Field(strict=True, min_length=1, max_length=41, pattern=_DECIMAL_PATTERN),
    AfterValidator(_decimal_text),
]
UIntText = Annotated[
    str, Field(strict=True, min_length=1, max_length=_MAX_RATIONAL_DIGITS, pattern=_UINT_PATTERN)
]
RationalText = Annotated[
    list[UIntText], Field(strict=True, min_length=2, max_length=2), AfterValidator(_ratio_text)
]
FitReason = Literal[
    "insufficient_training_rows",
    "single_training_class",
    "constant_training_feature",
    "unsupported_projection",
    "unsupported_arithmetic",
    "not_converged",
]
BaselineReason = Literal["no_training_rows", "single_training_class"]


class WeeklyLogisticEvaluationWindow(Contract):
    fit_at: UtcText
    validation_end: UtcText


class WeeklyLogisticEvaluationCounts(Contract):
    validation_count: Count
    not_yet_issued_count: Count
    feature_dropped_count: Count
    baseline_abstained_count: Count
    logistic_abstained_count: Count
    paired_count: Count
    unresolved_count: Count
    scored_count: Count


class WeeklyLogisticEvaluationMetrics(Contract):
    brier_exact: RationalText | None
    accuracy_exact: RationalText | None
    brier: DecimalText | None
    accuracy: DecimalText | None
    log_loss: DecimalText | None

    def check_support(self, scored: int) -> None:
        if not scored:
            if any(v is not None for v in self.model_dump().values()):
                raise ValueError("unsupported logistic metrics must be null")
            return
        if (
            self.brier_exact is None
            or self.accuracy_exact is None
            or self.brier is None
            or self.accuracy is None
            or self.log_loss is None
        ):
            raise ValueError("matched logistic metrics are missing")
        accuracy = _fraction(self.accuracy_exact)
        if (
            not 0 < _fraction(self.brier_exact) < 1
            or not 0 <= accuracy <= 1
            or (accuracy * scored).denominator != 1
            # A true interior Brier may round to 1 at Decimal34 precision.
            or not 0 < Decimal(self.brier) <= 1
            or not 0 <= Decimal(self.accuracy) <= 1
            or Decimal(self.log_loss) <= 0
        ):
            raise ValueError("invalid logistic metric value or exact support")


class ApprovedWeeklyLogisticEvaluationData(Contract):
    schema_id: Literal["weekly-logistic-evaluation-report-v1"] = Field(alias="schema")
    scope: Literal["synthetic-development"]
    mode: Literal["RESEARCH_EOD"]
    external_order_allowed: Literal[False]
    model_version: Literal["weekly-logistic-l2-c1-v1"]
    target: Target
    window: WeeklyLogisticEvaluationWindow
    holdout_start: UtcText
    issued_as_of: UtcText
    score_at: UtcText
    n_train: Count
    up_count: Count
    fit_reason: FitReason | None
    baseline_reason: BaselineReason | None
    baseline_probability_exact: RationalText | None
    counts: WeeklyLogisticEvaluationCounts
    baseline: WeeklyLogisticEvaluationMetrics
    logistic: WeeklyLogisticEvaluationMetrics

    @field_validator("external_order_allowed", mode="before")
    @classmethod
    def literal_false(cls, value: object) -> object:
        if value is not False:
            raise ValueError("synthetic logistic evaluation cannot permit external orders")
        return value

    @model_validator(mode="after")
    def consistent_disclosure(self) -> Self:
        fit = _instant(self.window.fit_at)
        end = _instant(self.window.validation_end)
        holdout, issue, score = map(
            _instant, (self.holdout_start, self.issued_as_of, self.score_at)
        )
        if not (fit < end <= holdout and fit < issue <= score < holdout):
            raise ValueError("invalid logistic evaluation cut/window")
        n, up, c = self.n_train, self.up_count, self.counts
        if (
            up > n
            or n + c.validation_count > MAX_DATASET_ANCHORS
            or c.not_yet_issued_count != 0
            or c.validation_count
            != c.feature_dropped_count + c.logistic_abstained_count + c.paired_count
            or c.paired_count != c.scored_count + c.unresolved_count
        ):
            raise ValueError("invalid logistic evaluation support partition")
        reason: FitReason | None
        if n < 2:
            reason = "insufficient_training_rows"
            allowed = self.fit_reason == reason
        elif up in (0, n):
            reason = "single_training_class"
            allowed = self.fit_reason == reason
        else:
            allowed = self.fit_reason not in ("insufficient_training_rows", "single_training_class")
        base = Fraction(up, n) if 0 < up < n else None
        base_reason = (
            "no_training_rows" if n == 0 else "single_training_class" if base is None else None
        )
        if (
            not allowed
            or self.baseline_reason != base_reason
            or (self.baseline_probability_exact is None) != (base is None)
            or (
                self.baseline_probability_exact is not None
                and _fraction(self.baseline_probability_exact) != base
            )
            or (self.fit_reason is None and c.baseline_abstained_count != 0)
            or (
                self.fit_reason is not None
                and not c.baseline_abstained_count
                == c.logistic_abstained_count
                == c.validation_count
            )
        ):
            raise ValueError("invalid logistic evaluation fit or prevalence support")
        self.baseline.check_support(c.scored_count)
        self.logistic.check_support(c.scored_count)
        return self


class ApprovedWeeklyLogisticEvaluationMeta(Meta):
    schema_version: Literal[1] = Field()
    source: Literal["synthetic_fixture"] = Field()
    permission: Literal["fixture_only"] = Field()
    report_kind: Literal["approved_registry"]

    @field_validator("schema_version", mode="before")
    @classmethod
    def native_schema_version(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("native synthetic evaluation schema version required")
        return value


class ApprovedWeeklyLogisticEvaluationResponse(Contract):
    data: ApprovedWeeklyLogisticEvaluationData
    meta: ApprovedWeeklyLogisticEvaluationMeta


def _project(wire: dict[str, object]) -> ApprovedWeeklyLogisticEvaluationData:
    # Only aggregates. The S95 verifier has independently checked the exact
    # disclosed support and metrics; no row, source or private lineage is sent.
    fields = {
        key: wire[key]
        for key in (
            "schema",
            "scope",
            "mode",
            "external_order_allowed",
            "model_version",
            "target",
            "window",
            "holdout_start",
            "issued_as_of",
            "score_at",
            "n_train",
            "up_count",
            "fit_reason",
            "baseline_reason",
            "baseline_probability_exact",
            "counts",
            "baseline",
            "logistic",
        )
    }
    return ApprovedWeeklyLogisticEvaluationData.model_validate(fields, strict=True)


def _selected_report(owner: str) -> ApprovedWeeklyLogisticEvaluationData:
    root = os.getenv(_ENV_PREFIX + "REGISTRY_ROOT")
    report_id = os.getenv(_ENV_PREFIX + "REPORT_ID")
    report_pin = os.getenv(_ENV_PREFIX + "REPORT_SHA256")
    approval_pin = os.getenv(_ENV_PREFIX + "APPROVAL_SHA256")
    if all(value is None for value in (root, report_id, report_pin, approval_pin)):
        raise HTTPException(404, "no approved weekly logistic evaluation report configured")
    if (
        not root
        or not report_id
        or not report_pin
        or not approval_pin
        or not Path(root).is_absolute()
    ):
        raise ValueError("incomplete local logistic evaluation registry selection")
    report = read_approved_weekly_logistic_evaluation_report(
        registry_root=Path(root),
        owner_subject_ref=owner,
        report_id=report_id,
        report_sha256=report_pin,
        approval_sha256=approval_pin,
    )
    return _project(
        validate_weekly_logistic_evaluation_report(
            report.payload, report_pin, owner_subject_ref=owner
        )
    )


@router.get(
    "/weekly-logistic-evaluation-report/approved",
    operation_id="getAuthorizedApprovedWeeklyLogisticEvaluationReport",
    response_model=ApprovedWeeklyLogisticEvaluationResponse,
    responses=_ERRORS,
)
async def approved_weekly_logistic_evaluation_report(
    request: Request, sid: Sid = None
) -> ApprovedWeeklyLogisticEvaluationResponse:
    """Return only the owner-authorized, server-selected approved aggregate."""
    owner = await run_in_threadpool(_owner, request, sid, require_workflow_scope=True)
    await _reject_inputs(request)
    try:
        data = await run_in_threadpool(_selected_report, owner)
    except (OSError, ValueError, ArithmeticError, RecursionError):
        raise HTTPException(503, "approved weekly logistic evaluation report unavailable") from None
    return ApprovedWeeklyLogisticEvaluationResponse(
        data=data,
        meta=ApprovedWeeklyLogisticEvaluationMeta(
            request_id=request.state.request_id,
            schema_version=1,
            source="synthetic_fixture",
            permission="fixture_only",
            report_kind="approved_registry",
        ),
    )

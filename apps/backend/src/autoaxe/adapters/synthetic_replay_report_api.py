"""Configured-owner read of one explicitly approved synthetic replay aggregate."""

import os
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, field_validator, model_validator
from starlette.concurrency import run_in_threadpool

from autoaxe.adapters.contracts import Contract, ErrorEnvelope, Meta
from autoaxe.adapters.friday_research_api import Sid, _owner, _reject_inputs
from autoaxe.domain.synthetic_replay_report import (
    MAX_CONDITION_RESULTS,
    MAX_CUTS,
    validate_synthetic_replay_report,
)
from autoaxe.infrastructure.synthetic_replay_report_registry import (
    read_approved_synthetic_replay_report,
)

router = APIRouter(prefix="/api/v1/dashboard/authorized", tags=["dashboard-authorized"])
_ENV_PREFIX = "AUTOAXE_SYNTHETIC_REPLAY_REPORT_"
_CELLS = MAX_CUTS * MAX_CONDITION_RESULTS
_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorEnvelope} for code in (400, 401, 403, 404, 503)
}

CutCount = Annotated[int, Field(strict=True, ge=0, le=MAX_CUTS)]
CellCount = Annotated[int, Field(strict=True, ge=0, le=_CELLS)]


class SyntheticReplayTruthCounts(Contract):
    TRUE: CellCount
    FALSE: CellCount
    UNKNOWN: CellCount
    SKIPPED: CellCount
    UNEVALUATED: CellCount


class ApprovedSyntheticReplayData(Contract):
    format_version: Literal["synthetic-replay-report-v1"]
    scope: Literal["SYNTHETIC_CONDITION_REPLAY"]
    external_order_allowed: Literal[False]
    cut_count: Annotated[int, Field(strict=True, ge=1, le=MAX_CUTS)]
    condition_result_count: Annotated[int, Field(strict=True, ge=1, le=MAX_CONDITION_RESULTS)]
    offered_cut_count: CutCount
    missing_offer_cut_count: CutCount
    source_quality_ok_cut_count: CutCount
    source_quality_not_ok_cut_count: CutCount
    effective_truth_counts: SyntheticReplayTruthCounts
    definite_support_count: CellCount

    @field_validator("external_order_allowed", mode="before")
    @classmethod
    def literal_false(cls, value: object) -> object:
        if value is not False:
            raise ValueError("synthetic replay cannot permit external orders")
        return value

    @model_validator(mode="after")
    def consistent_partitions(self) -> Self:
        counts = self.effective_truth_counts
        if (
            self.offered_cut_count + self.missing_offer_cut_count != self.cut_count
            or self.source_quality_ok_cut_count + self.source_quality_not_ok_cut_count
            != self.cut_count
            or self.source_quality_ok_cut_count > self.offered_cut_count
            or sum((counts.TRUE, counts.FALSE, counts.UNKNOWN, counts.SKIPPED, counts.UNEVALUATED))
            != self.cut_count * self.condition_result_count
            or self.definite_support_count != counts.TRUE + counts.FALSE
        ):
            raise ValueError("inconsistent synthetic replay summary")
        return self


class ApprovedSyntheticReplayMeta(Meta):
    report_kind: Literal["approved_registry"] = "approved_registry"


class ApprovedSyntheticReplayResponse(Contract):
    data: ApprovedSyntheticReplayData
    meta: ApprovedSyntheticReplayMeta


def _selected_report(owner: str) -> ApprovedSyntheticReplayData:
    # Server-only exact selection; absence is not a fallback to a demo or another owner.
    root = os.getenv(_ENV_PREFIX + "REGISTRY_ROOT")
    selected = os.getenv(_ENV_PREFIX + "REPORT_ID")
    report_pin = os.getenv(_ENV_PREFIX + "REPORT_SHA256")
    approval_pin = os.getenv(_ENV_PREFIX + "APPROVAL_SHA256")
    if all(value is None for value in (root, selected, report_pin, approval_pin)):
        raise HTTPException(404, "no approved synthetic replay report configured")
    if (
        not root
        or not selected
        or not report_pin
        or not approval_pin
        or not Path(root).is_absolute()
    ):
        raise ValueError("incomplete local replay registry selection")
    body = read_approved_synthetic_replay_report(
        registry_root=Path(root),
        owner_subject_ref=owner,
        report_id=selected,
        report_sha256=report_pin,
        approval_sha256=approval_pin,
    )
    report = validate_synthetic_replay_report(body, report_pin)
    # These two pins are validated provenance, not browser-facing selectors.
    redacted = {
        key: value
        for key, value in report.items()
        if key not in {"request_sha256", "checkpoint_sha256"}
    }
    return ApprovedSyntheticReplayData.model_validate(redacted, strict=True)


@router.get(
    "/synthetic-replay-report/approved",
    operation_id="getAuthorizedApprovedSyntheticReplayReport",
    response_model=ApprovedSyntheticReplayResponse,
    responses=_ERRORS,
)
async def approved_synthetic_replay_report(
    request: Request, sid: Sid = None
) -> ApprovedSyntheticReplayResponse:
    """Owner-only descriptive synthetic condition counts from the approved offline registry."""
    owner = await run_in_threadpool(_owner, request, sid, require_workflow_scope=True)
    await _reject_inputs(request)
    try:
        data = await run_in_threadpool(_selected_report, owner)
    except (OSError, ValueError, ArithmeticError, RecursionError):
        raise HTTPException(503, "approved synthetic replay report unavailable") from None
    return ApprovedSyntheticReplayResponse(
        data=data, meta=ApprovedSyntheticReplayMeta(request_id=request.state.request_id)
    )

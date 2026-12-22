"""Owner-only BFF read of a fixed synthetic Friday demonstration; no client selectors."""

from functools import lru_cache
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Cookie, HTTPException, Request
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from autoaxe.adapters.contracts import Contract, ErrorEnvelope, Meta, UtcTime
from autoaxe.application.friday_research_demo import friday_demo_score
from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.entrypoints.auth import SESSION_COOKIE
from autoaxe.entrypoints.auth import _dsn as identity_dsn
from autoaxe.entrypoints.friday_research_report_cli import _report
from autoaxe.infrastructure.bff_pool import request_pool
from autoaxe.infrastructure.sessions import authorize

router = APIRouter(prefix="/api/v1/dashboard/authorized", tags=["dashboard-authorized"])
Sid = Annotated[str | None, Cookie(alias=SESSION_COOKIE)]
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


class FridayResearchData(Contract):
    schema_id: Literal["friday-research-report-v1"] = Field(alias="schema")
    scope: Literal["synthetic-development"]
    mode: Literal["RESEARCH_EOD"]
    external_order_allowed: Literal[False]
    series_id: Literal["DEMO"]
    target: Literal["MONDAY_GAP"]
    calendar_version: Literal["xnys_regular_2024_2028_reviewed_20261129"]
    score_at: UtcTime
    holdout_start: UtcTime
    folds: Annotated[tuple[FridayResearchFold, ...], Field(min_length=1, max_length=32)]
    pooled: FridayResearchSummary


class FridayResearchMeta(Meta):
    report_id: Literal["friday-demo-v1"] = "friday-demo-v1"


class FridayResearchResponse(Contract):
    data: FridayResearchData
    meta: FridayResearchMeta


def _owner(request: Request, sid: str | None) -> None:
    if not sid or len(sid) > 256 or not sid.isascii():
        raise HTTPException(401, "session invalid or insufficient scope")
    pool = request_pool(request)
    try:
        dsn = identity_dsn()
        with (
            pool.lease("identity", dsn)
            if pool is not None
            else psycopg.connect(dsn, connect_timeout=3)
        ) as conn:
            conn.execute("SET LOCAL statement_timeout='3s'")
            grant = authorize(conn, sid, required_scope="indicators:read", touch=False)
    except PermissionError:
        raise HTTPException(401, "session invalid or insufficient scope") from None
    except psycopg.Error:
        raise HTTPException(503, "identity authority unavailable") from None
    # The configured owner is an authenticated OIDC subject, not a claimed
    # role, request header, report selector or blanket indicator-read grant.
    try:
        owner = is_configured_owner(grant.subject_ref)
    except TypeError:
        owner = False  # Fail closed on a malformed non-ASCII owner configuration.
    if not owner:
        raise HTTPException(403, "report is restricted to the configured owner")


@lru_cache(maxsize=1)
def _fixture_bytes() -> bytes:
    # Cache only immutable, non-user-specific demo bytes, not session authorization.
    return _report(friday_demo_score())


_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorEnvelope} for code in (400, 401, 403, 503)
}


@router.get(
    "/friday-research-report",
    operation_id="getAuthorizedFridayResearchReport",
    response_model=FridayResearchResponse,
    responses=_ERRORS,
)
async def friday_research_report(request: Request, sid: Sid = None) -> FridayResearchResponse:
    """Return the fixed, synthetic development example, not a live market or trading signal."""
    await run_in_threadpool(_owner, request, sid)
    if request.scope["query_string"]:
        raise HTTPException(400, "report selectors are not accepted")
    # Inspect no more than the first nonempty chunk; never buffer or parse a supplied payload.
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(400, "report request body is not accepted")
    try:
        body = await run_in_threadpool(_fixture_bytes)
        report = FridayResearchData.model_validate_json(body, strict=True)
    except (ValueError, ArithmeticError):
        raise HTTPException(503, "synthetic research fixture unavailable") from None
    return FridayResearchResponse(
        data=report, meta=FridayResearchMeta(request_id=request.state.request_id)
    )

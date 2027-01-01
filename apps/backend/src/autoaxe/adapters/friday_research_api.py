"""Owner-only Friday research reads: fixed demo and separately approved aggregate."""

import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Cookie, HTTPException, Request
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from autoaxe.adapters.contracts import Contract, ErrorEnvelope, Meta
from autoaxe.adapters.friday_approved_report import (
    ApprovedFridayResearchData,
    FridayResearchData,
    validate_approved_report,
)
from autoaxe.application.friday_research_demo import friday_demo_score
from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.entrypoints.auth import SESSION_COOKIE
from autoaxe.entrypoints.auth import _dsn as identity_dsn
from autoaxe.entrypoints.friday_research_report_cli import _report
from autoaxe.infrastructure.bff_pool import request_pool
from autoaxe.infrastructure.friday_research_registry import read_approved_friday_research_report
from autoaxe.infrastructure.sessions import authorize

router = APIRouter(prefix="/api/v1/dashboard/authorized", tags=["dashboard-authorized"])
Sid = Annotated[str | None, Cookie(alias=SESSION_COOKIE)]


class FridayResearchMeta(Meta):
    report_id: Literal["friday-demo-v1"] = "friday-demo-v1"


class FridayResearchResponse(Contract):
    data: FridayResearchData
    meta: FridayResearchMeta


def _owner(request: Request, sid: str | None, *, require_workflow_scope: bool = False) -> str:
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
    if require_workflow_scope and "workflows:read" not in grant.scopes:
        raise HTTPException(401, "session invalid or insufficient scope")
    # The configured owner is an authenticated OIDC subject, not a claimed
    # role, request header, report selector or blanket indicator-read grant.
    try:
        owner = is_configured_owner(grant.subject_ref)
    except TypeError:
        owner = False  # Fail closed on a malformed non-ASCII owner configuration.
    if not owner:
        raise HTTPException(403, "report is restricted to the configured owner")
    return grant.subject_ref


async def _reject_inputs(request: Request) -> None:
    if request.scope["query_string"]:
        raise HTTPException(400, "report selectors are not accepted")
    # Inspect no more than the first nonempty chunk; never buffer or parse a supplied payload.
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(400, "report request body is not accepted")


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
    await _reject_inputs(request)
    try:
        body = await run_in_threadpool(_fixture_bytes)
        report = FridayResearchData.model_validate_json(body, strict=True)
    except (ValueError, ArithmeticError):
        raise HTTPException(503, "synthetic research fixture unavailable") from None
    return FridayResearchResponse(
        data=report, meta=FridayResearchMeta(request_id=request.state.request_id)
    )


class ApprovedFridayResearchMeta(Meta):
    report_id: Annotated[
        str, Field(strict=True, min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    ]
    report_kind: Literal["approved_registry"] = "approved_registry"


class ApprovedFridayResearchResponse(Contract):
    data: ApprovedFridayResearchData
    meta: ApprovedFridayResearchMeta


def _selected_report(owner: str) -> tuple[str, ApprovedFridayResearchData]:
    # No selectors, configuration, credentials or diagnostic paths come from HTTP.
    root = os.getenv("AUTOAXE_FRIDAY_REPORT_REGISTRY_ROOT")
    report_id = os.getenv("AUTOAXE_FRIDAY_REPORT_ID")
    pin = os.getenv("AUTOAXE_FRIDAY_REPORT_APPROVAL_SHA256")
    if root is None and report_id is None and pin is None:
        raise HTTPException(404, "no approved synthetic report configured")
    if not root or not report_id or not pin or not Path(root).is_absolute():
        raise ValueError("incomplete local registry selection")
    body = read_approved_friday_research_report(
        registry_root=Path(root),
        owner_subject_ref=owner,
        report_id=report_id,
        approval_sha256=pin,
    )
    return report_id, validate_approved_report(body)


@router.get(
    "/friday-research-report/approved",
    operation_id="getAuthorizedApprovedFridayResearchReport",
    response_model=ApprovedFridayResearchResponse,
    responses={**_ERRORS, 404: {"model": ErrorEnvelope}},
)
async def approved_friday_research_report(
    request: Request, sid: Sid = None
) -> ApprovedFridayResearchResponse:
    """Read the server-selected owner's approved synthetic aggregate, never the demo fallback."""
    owner = await run_in_threadpool(_owner, request, sid)
    await _reject_inputs(request)
    try:
        report_id, data = await run_in_threadpool(_selected_report, owner)
    except (OSError, ValueError, ArithmeticError, RecursionError):
        raise HTTPException(503, "approved synthetic research report unavailable") from None
    return ApprovedFridayResearchResponse(
        data=data,
        meta=ApprovedFridayResearchMeta(request_id=request.state.request_id, report_id=report_id),
    )

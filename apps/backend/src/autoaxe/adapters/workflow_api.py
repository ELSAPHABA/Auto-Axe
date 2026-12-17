"""Authenticated, fixture-only Phase 3 control and DRY_RUN endpoints."""

import hmac
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Annotated, Any, Literal, cast

import psycopg
from fastapi import (
    APIRouter,
    Cookie,
    Depends,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
)
from fastapi.responses import StreamingResponse
from pydantic import Field, ValidationError

from autoaxe.adapters import workflow_stream as stream
from autoaxe.adapters.workflow_migration import DraftMigration, MigratedDraft, migrate_draft
from autoaxe.domain.canonical import strict_json
from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.domain.stock_groups import (
    GroupPolicy,
    GroupSnapshot,
    Id,
    Model,
    PriceSample,
    StockGroup,
    Time,
    Version,
    aggregate,
)
from autoaxe.domain.workflow_core import (
    INPUT_ARITY_ERROR,
    Evaluation,
    EvaluationResult,
    Graph,
    GroupFrame,
    Hash,
    LatchNode,
    LogicNode,
    LoopNode,
    NodeResult,
    RunState,
)
from autoaxe.domain.workflow_summary import ConditionSummary, condition_summary
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE, _dsn, _trusted_origin
from autoaxe.infrastructure import workflow_capture as capture
from autoaxe.infrastructure import workflow_committed_check as committed
from autoaxe.infrastructure import workflow_committed_sequence as sequence
from autoaxe.infrastructure import workflow_drafts as drafts
from autoaxe.infrastructure import workflow_group_market as group_market
from autoaxe.infrastructure import workflow_group_monitor as group_monitor
from autoaxe.infrastructure import workflow_group_sequence as group_sequence
from autoaxe.infrastructure import workflow_inbox as inbox
from autoaxe.infrastructure import workflow_ingress_evaluation as ingress_evaluation
from autoaxe.infrastructure import workflow_ingress_monitor as ingress_monitor
from autoaxe.infrastructure import workflow_intraday_market as intraday_market
from autoaxe.infrastructure import workflow_lifecycle as lifecycle
from autoaxe.infrastructure import workflow_market as workflow_market
from autoaxe.infrastructure import workflow_mixed_monitor as mixed_monitor
from autoaxe.infrastructure import workflow_mixed_preview as mixed_preview
from autoaxe.infrastructure import workflow_mixed_sequence as mixed_sequence
from autoaxe.infrastructure import workflow_monitor as monitor
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied
from autoaxe.infrastructure.sessions import SessionGrant, authorize

router = APIRouter(prefix="/api/v1/strategy", tags=["strategy-fixture"])
Sid = Annotated[str | None, Cookie(alias=SESSION_COOKIE)]
CsrfCookie = Annotated[str | None, Cookie(alias=CSRF_COOKIE)]
CsrfHeader = Annotated[str | None, Header(alias="X-CSRF-Token")]
Expected = Annotated[int, Field(strict=True, ge=0, le=9007199254740990)]
WRITE_ROLES = {"analyst", "strategy_editor"}
RUN_ROLES = {"strategy_editor", "operator"}


class GroupSave(Model):
    expected_version: Expected
    definition: StockGroup


class GraphSave(Model):
    expected_version: Expected
    definition: Graph


class WorkflowValidationInput(Model):
    definition: dict[str, Any]


class WorkflowValidationResult(Model):
    code: Literal["valid", "invalid_input_arity", "invalid_graph"]


class DraftSave(Model):
    expected_revision: Annotated[int, Field(strict=True, ge=0, lt=1000)]
    base_version: Expected
    definition: Graph


class GroupRecord(Model):
    data: StockGroup
    checksum: Hash


class GraphRecord(Model):
    data: Graph
    approval_hash: Hash


class GroupPage(Model):
    data: list[GroupRecord]
    next_cursor: str | None


class GraphPage(Model):
    data: list[GraphRecord]
    next_cursor: str | None


class GroupInput(Model):
    version: Version
    policy: GroupPolicy
    samples: Annotated[tuple[PriceSample, ...], Field(max_length=100)]
    previous: GroupFrame | None = None
    benchmark: GroupFrame | None = None
    benchmark_metric: Literal["GROUP_AVG_RETURN", "GROUP_WEIGHTED_RETURN"] = "GROUP_AVG_RETURN"


class RunStart(Model):
    run_id: Id
    workflow_id: Id
    workflow_version: Version
    approval_hash: Hash


class EvaluationPage(Model):
    data: list[EvaluationResult]
    next_cursor: int | None


class RunDetail(Model):
    definition: GraphRecord
    state: RunState
    clock: store.ClockStatus
    latest: EvaluationResult | None
    committed_enrolled: bool = False
    reservation_status: Literal["imported", "released"] | None = None
    definition_archived: bool | None = None


class NodeView(Model):
    node_id: Id
    kind: str
    operator: Literal["AND", "OR", "NOT", "N_OF_M"] | None
    result: NodeResult | None
    required_hits: int | None
    expires_at: Time | None


class RunLiveView(Model):
    mode: Literal["DRY_RUN"] = "DRY_RUN"
    as_of: Time
    run_id: Id
    workflow_id: Id
    workflow_version: Version
    approval_hash: Hash
    evaluation_seq: int
    evaluation_at: Time | None
    reset_epoch: int
    next_reset_at: Time | None
    stopped: bool
    stop_reason: str | None
    pending_count: int
    intent_count: int
    clock: store.ClockStatus
    nodes: list[NodeView]
    condition_summary: tuple[ConditionSummary, ...]
    committed: ingress_monitor.CommittedMonitor | None = None
    committed_group: group_monitor.GroupMonitor | None = None
    committed_mixed: group_monitor.GroupMonitor | None = None
    committed_enrolled: bool = False


class FixtureRefreshInput(Model):
    status: Literal["completed", "failed"]
    event: Evaluation


async def strict_body(request: Request) -> None:
    # FastAPI's normal parser accepts duplicate keys. Reject them before any
    # durable mutation; size ceiling is additional to the edge request limit.
    raw = await request.body()
    if len(raw) > 512 * 1024:
        raise HTTPException(413, "strategy payload too large")
    try:
        strict_json(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "invalid strategy JSON") from exc


BodyCheck = Depends(strict_body)


def csrf(request: Request, cookie: str | None, header: str | None) -> str:
    _trusted_origin(request, mutation=True)
    if not cookie or not header or not hmac.compare_digest(cookie, header):
        raise HTTPException(403, "CSRF mismatch")
    return header


@contextmanager
def authority(
    sid: str | None,
    scope: str,
    token: str | None = None,
    roles: set[str] | None = None,
    *,
    touch: bool = True,
) -> Iterator[tuple[psycopg.Connection[Any], SessionGrant]]:
    try:
        with psycopg.connect(_dsn(), connect_timeout=3) as conn:
            conn.execute("SET LOCAL statement_timeout='5s'")
            grant = authorize(conn, sid, required_scope=scope, csrf=token, touch=touch)
            if roles is not None and grant.role not in roles:
                raise PermissionError("role does not permit action")
            # Serialize the current grant with revocation during fixture
            # mutations; no external provider call in this transaction.
            if token is not None:
                row = conn.execute(
                    "SELECT auth_version,revoked_at FROM identity.user_grants "
                    "WHERE subject_ref=%s FOR SHARE",
                    (grant.subject_ref,),
                ).fetchone()
                if row != (grant.auth_version, None):
                    raise PermissionError("grant changed")
            yield conn, grant
    except PermissionError as exc:
        raise HTTPException(403 if token else 401, "strategy authority denied") from exc
    except store.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, "strategy resource not found") from exc
    except ValueError as exc:
        raise HTTPException(422, "invalid strategy state or input") from exc
    except psycopg.Error as exc:
        raise HTTPException(503, "strategy store unavailable") from exc


@contextmanager
def dry() -> Iterator[psycopg.Connection[Any]]:
    dsn = os.getenv("AUTOAXE_DRY_RUN_RUNTIME_DSN")
    if not dsn:
        raise HTTPException(503, "DRY_RUN ledger not configured")
    try:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            conn.execute("SET LOCAL statement_timeout='5s'")
            yield conn
    except psycopg.Error as exc:
        raise HTTPException(503, "DRY_RUN store unavailable") from exc


def group_record(group: StockGroup) -> GroupRecord:
    return GroupRecord(data=group, checksum=group.checksum())


def graph_record(graph: Graph) -> GraphRecord:
    return GraphRecord(data=graph, approval_hash=graph.approval_hash())


@router.get("/groups", operation_id="listStockGroups")
def groups(
    sid: Sid = None,
    after: str = Query("", max_length=128),
    search: str = Query("", max_length=128),
    limit: int = Query(50, ge=1, le=100),
) -> GroupPage:
    with authority(sid, "groups:read") as (conn, grant):
        items = store.list_definitions(
            conn, grant.subject_ref, "group", after=after, search=search, limit=limit + 1
        )
        rows = [group_record(cast(StockGroup, item)) for item in items[:limit]]
        return GroupPage(
            data=rows, next_cursor=rows[-1].data.group_id if len(items) > limit else None
        )


@router.get("/groups/{group_id}", operation_id="getStockGroup")
def group(group_id: Id, sid: Sid = None, version: int | None = Query(None, ge=1)) -> GroupRecord:
    with authority(sid, "groups:read") as (conn, grant):
        return group_record(
            cast(
                StockGroup,
                store.get_definition(conn, grant.subject_ref, "group", group_id, version),
            )
        )


@router.put("/groups/{group_id}", operation_id="saveStockGroup", dependencies=[BodyCheck])
def save_group(
    group_id: Id,
    body: GroupSave,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> GroupRecord:
    token = csrf(request, cookie, header)
    if body.definition.group_id != group_id:
        raise HTTPException(422, "group id mismatch")
    with authority(sid, "groups:write", token, WRITE_ROLES) as (conn, grant):
        return group_record(
            store.save_definition(conn, grant.subject_ref, body.definition, body.expected_version)
        )


@router.delete("/groups/{group_id}", operation_id="retireStockGroup", status_code=204)
def retire_group(
    group_id: Id,
    request: Request,
    expected_version: int = Query(ge=1),
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> Response:
    with authority(sid, "groups:write", csrf(request, cookie, header), WRITE_ROLES) as (
        conn,
        grant,
    ):
        store.retire_definition(conn, grant.subject_ref, "group", group_id, expected_version)
    return Response(status_code=204)


@router.get("/groups/{group_id}/daily-market-preview", operation_id="previewCommittedDailyGroup")
def daily_group_preview(
    group_id: Id,
    current_session: date,
    baseline_session: date,
    sid: Sid = None,
    version: int = Query(..., ge=1, le=9007199254740991),
) -> group_market.DailyGroupPreview:
    with authority(sid, "groups:read", touch=False) as (conn, grant):
        if not is_configured_owner(grant.subject_ref) or "indicators:read" not in grant.scopes:
            raise PermissionError("private group market data denied")
        definition = cast(
            StockGroup,
            store.get_definition(conn, grant.subject_ref, "group", group_id, version),
        )
        dsn = os.getenv("AUTOAXE_MARKET_READ_DSN")
        if not dsn:
            raise HTTPException(503, "market read not configured")
        try:
            with psycopg.connect(dsn, connect_timeout=3) as market:
                return group_market.preview(market, definition, current_session, baseline_session)
        except PermissionDenied as exc:
            raise HTTPException(403, "market read denied") from exc


@router.get(
    "/groups/{group_id}/intraday-market-preview", operation_id="previewCommittedIntradayGroup"
)
def intraday_group_preview(
    group_id: Id,
    reference_at: Time,
    sid: Sid = None,
    version: int = Query(..., ge=1, le=9007199254740991),
) -> intraday_market.IntradayPreview:
    with authority(sid, "groups:read", touch=False) as (conn, grant):
        if not is_configured_owner(grant.subject_ref) or "indicators:read" not in grant.scopes:
            raise PermissionError("private group market data denied")
        definition = cast(
            StockGroup,
            store.get_definition(conn, grant.subject_ref, "group", group_id, version),
        )
        dsn = os.getenv("AUTOAXE_MARKET_READ_DSN")
        if not dsn:
            raise HTTPException(503, "market read not configured")
        try:
            with psycopg.connect(dsn, connect_timeout=3) as market:
                return intraday_market.preview(market, definition, reference_at)
        except PermissionDenied as exc:
            raise HTTPException(403, "market read denied") from exc


@router.post(
    "/groups/{group_id}/aggregate",
    operation_id="aggregateFixtureStockGroup",
    dependencies=[BodyCheck],
)
def group_metrics(
    group_id: Id,
    body: GroupInput,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> GroupSnapshot:
    with authority(sid, "groups:read", csrf(request, cookie, header)) as (conn, grant):
        definition = cast(
            StockGroup,
            store.get_definition(conn, grant.subject_ref, "group", group_id, body.version),
        )
        previous, benchmark = None, None
        if body.previous is not None:
            f = body.previous
            if (f.group_id, f.version) != (group_id, body.version):
                raise ValueError("previous group version mismatch")
            previous = aggregate(definition, f.policy, f.samples)
        if body.benchmark is not None:
            f = body.benchmark
            if (f.group_id, f.version) == (group_id, body.version):
                raise ValueError("benchmark must be a separate group version")
            peer = cast(
                StockGroup,
                store.get_definition(conn, grant.subject_ref, "group", f.group_id, f.version),
            )
            benchmark = aggregate(peer, f.policy, f.samples)
        # Validate the immutable input identities across every supplied frame.
        refs: dict[str, dict[str, Any]] = {}
        for samples in (
            body.samples,
            body.previous.samples if body.previous else (),
            body.benchmark.samples if body.benchmark else (),
        ):
            for sample in samples:
                raw = sample.model_dump(mode="json")
                for ref, data in (
                    (
                        sample.observation_id,
                        {
                            k: v
                            for k, v in raw.items()
                            if k
                            not in {
                                "baseline",
                                "baseline_id",
                                "baseline_at",
                                "baseline_available_at",
                            }
                        },
                    ),
                    (
                        sample.baseline_id,
                        {
                            k: v
                            for k, v in raw.items()
                            if k
                            in {
                                "instrument_id",
                                "baseline",
                                "baseline_id",
                                "baseline_at",
                                "baseline_available_at",
                                "adjustment",
                            }
                        },
                    ),
                ):
                    if refs.setdefault(ref, data) != data:
                        raise ValueError("sample ID reused with different data")
        return aggregate(
            definition,
            body.policy,
            body.samples,
            previous=previous,
            benchmark=benchmark,
            benchmark_metric=body.benchmark_metric,
        )


@router.get("/workflows", operation_id="listWorkflows")
def workflows(
    sid: Sid = None,
    after: str = Query("", max_length=128),
    search: str = Query("", max_length=128),
    limit: int = Query(50, ge=1, le=100),
) -> GraphPage:
    with authority(sid, "workflows:read") as (conn, grant):
        items = store.list_definitions(
            conn, grant.subject_ref, "workflow", after=after, search=search, limit=limit + 1
        )
        rows = [graph_record(cast(Graph, item)) for item in items[:limit]]
        return GraphPage(
            data=rows, next_cursor=rows[-1].data.workflow_id if len(items) > limit else None
        )


@router.post("/workflow-migration", operation_id="migrateWorkflowDraft", dependencies=[BodyCheck])
def migrate_workflow_draft(
    body: DraftMigration,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> MigratedDraft:
    with authority(sid, "workflows:write", csrf(request, cookie, header), {"strategy_editor"}):
        return migrate_draft(body)


@router.get("/workflow-drafts", operation_id="listWorkflowDrafts")
def list_workflow_drafts(
    sid: Sid = None, after: str = Query("", max_length=128), limit: int = Query(20, ge=1, le=50)
) -> drafts.DraftPage:
    with authority(sid, "workflows:read", touch=False) as (conn, grant):
        return drafts.list_drafts(conn, grant.subject_ref, after, limit)


@router.get("/workflow-drafts/{draft_id}", operation_id="getWorkflowDraft")
def get_workflow_draft(draft_id: Id, sid: Sid = None) -> drafts.DraftRecord:
    with authority(sid, "workflows:read", touch=False) as (conn, grant):
        return drafts.get(conn, grant.subject_ref, draft_id)


@router.put(
    "/workflow-drafts/{draft_id}", operation_id="registerWorkflowDraft", dependencies=[BodyCheck]
)
def register_workflow_draft(
    draft_id: Id,
    body: DraftSave,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> drafts.DraftRecord:
    with authority(sid, "workflows:write", csrf(request, cookie, header), {"strategy_editor"}) as (
        conn,
        grant,
    ):
        return drafts.save(
            conn,
            grant.subject_ref,
            draft_id,
            body.expected_revision,
            body.base_version,
            body.definition,
        )


@router.delete("/workflow-drafts/{draft_id}", operation_id="closeWorkflowDraft", status_code=204)
def close_workflow_draft(
    draft_id: Id,
    request: Request,
    expected_revision: int = Query(..., ge=1, le=1000),
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> Response:
    with authority(sid, "workflows:write", csrf(request, cookie, header), {"strategy_editor"}) as (
        conn,
        grant,
    ):
        drafts.close(conn, grant.subject_ref, draft_id, expected_revision)
    return Response(status_code=204)


@router.post("/workflows/validate", operation_id="validateWorkflowDraft", dependencies=[BodyCheck])
def validate_workflow_draft(
    body: WorkflowValidationInput,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> WorkflowValidationResult:
    """Check the submitted shape only, without resolving references or approving a run."""
    with authority(
        sid, "workflows:write", csrf(request, cookie, header), {"strategy_editor"}, touch=False
    ) as (_, grant):
        if not is_configured_owner(grant.subject_ref) or "workflows:read" not in grant.scopes:
            raise PermissionError("private workflow validation denied")
        try:
            Graph.model_validate(body.definition)
        except ValidationError as exc:
            for error in exc.errors(include_input=False, include_url=False):
                cause = error.get("ctx", {}).get("error")
                if (
                    error["loc"] == ()
                    and error["type"] == "value_error"
                    and isinstance(cause, ValueError)
                    and cause.args == (INPUT_ARITY_ERROR,)
                ):
                    return WorkflowValidationResult(code="invalid_input_arity")
            return WorkflowValidationResult(code="invalid_graph")
        return WorkflowValidationResult(code="valid")


@router.get("/workflows/{workflow_id}", operation_id="getWorkflow")
def workflow(
    workflow_id: Id, sid: Sid = None, version: int | None = Query(None, ge=1)
) -> GraphRecord:
    with authority(sid, "workflows:read") as (conn, grant):
        return graph_record(
            cast(
                Graph,
                store.get_definition(conn, grant.subject_ref, "workflow", workflow_id, version),
            )
        )


@router.get("/workflows/{workflow_id}/references", operation_id="getWorkflowReferences")
def workflow_references(workflow_id: Id, sid: Sid = None) -> lifecycle.ReferenceView:
    with authority(sid, "workflows:read") as (app, grant):
        return lifecycle.reference_view(app, grant.subject_ref, workflow_id)


@router.delete(
    "/workflows/{workflow_id}/versions/{version}",
    operation_id="archiveWorkflowVersion",
    status_code=204,
)
def archive_workflow_version(
    workflow_id: Id,
    version: Annotated[int, Path(ge=1, le=9007199254740991)],
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> Response:
    with authority(sid, "workflows:write", csrf(request, cookie, header), {"strategy_editor"}) as (
        app,
        grant,
    ):
        store.archive_version(app, grant.subject_ref, workflow_id, version)
    return Response(status_code=204)


@router.put("/workflows/{workflow_id}", operation_id="saveWorkflow", dependencies=[BodyCheck])
def save_workflow(
    workflow_id: Id,
    body: GraphSave,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> GraphRecord:
    token = csrf(request, cookie, header)
    if body.definition.workflow_id != workflow_id:
        raise HTTPException(422, "workflow id mismatch")
    with authority(sid, "workflows:write", token, {"strategy_editor"}) as (conn, grant):
        return graph_record(
            store.save_definition(conn, grant.subject_ref, body.definition, body.expected_version)
        )


@router.delete("/workflows/{workflow_id}", operation_id="retireWorkflow", status_code=204)
def retire_workflow(
    workflow_id: Id,
    request: Request,
    expected_version: int = Query(ge=1),
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> Response:
    with authority(sid, "workflows:write", csrf(request, cookie, header), {"strategy_editor"}) as (
        conn,
        grant,
    ):
        store.retire_definition(conn, grant.subject_ref, "workflow", workflow_id, expected_version)
    return Response(status_code=204)


@router.get("/dry-runs", operation_id="listFixtureRuns")
def list_runs(
    sid: Sid = None,
    after: str = Query("", max_length=128),
    limit: int = Query(20, ge=1, le=50),
    active_only: bool = False,
) -> monitor.RunOverview:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        with dry() as mode:
            return monitor.overview(
                app,
                mode,
                grant.subject_ref,
                grant.auth_version,
                after,
                limit,
                active_only=active_only,
            )


def read_overview_view(
    sid: str | None, after: str, limit: int, *, active_only: bool = False
) -> stream.View:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        with dry() as mode:
            overview = monitor.overview(
                app,
                mode,
                grant.subject_ref,
                grant.auth_version,
                after,
                limit,
                active_only=active_only,
            )
        data = overview.model_dump(mode="json")
        as_of = data.pop("as_of")
        return stream.View((grant.session_hash, grant.auth_version), as_of, data)


@router.get("/dry-runs-stream", include_in_schema=False)
async def overview_stream(
    request: Request,
    sid: Sid = None,
    after: str = Query("", max_length=128),
    limit: int = Query(20, ge=1, le=50),
    active_only: bool = False,
) -> StreamingResponse:
    return await stream.open_stream(
        request, lambda: read_overview_view(sid, after, limit, active_only=active_only)
    )


@router.post("/dry-runs", operation_id="startFixtureDryRun", dependencies=[BodyCheck])
def start_run(
    body: RunStart,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> RunState:
    token = csrf(request, cookie, header)
    # Avoid a pointless reservation when the ledger is explicitly disabled.
    if not os.getenv("AUTOAXE_DRY_RUN_RUNTIME_DSN"):
        raise HTTPException(503, "DRY_RUN ledger not configured")
    with authority(sid, "workflows:run", token, RUN_ROLES) as (app, grant):
        payload = store.reserve_run(
            app,
            grant.subject_ref,
            body.run_id,
            body.workflow_id,
            body.workflow_version,
            body.approval_hash,
        )
    # Reservation commits before import; same run_id safely retries a crash.
    with authority(sid, "workflows:run", token, RUN_ROLES) as (app, grant):
        reservation, locked_payload = lifecycle.lock_reservation(
            app, grant.subject_ref, body.run_id
        )
        if locked_payload != payload:
            raise store.Conflict("reservation changed")
        with dry() as mode:
            state = lifecycle.recover_locked(mode, grant.subject_ref, reservation, locked_payload)
        store.acknowledge_run(app, grant.subject_ref, body.run_id, payload)
    return state


@router.get("/run-reservations", operation_id="listRunReservations")
def reservations(
    sid: Sid = None,
    after: str = Query("", max_length=128),
    limit: int = Query(20, ge=1, le=50),
    blocking_workflow_id: Id | None = None,
) -> lifecycle.ReservationPage:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        return lifecycle.list_reservations(
            app, grant.subject_ref, after, limit, blocking_workflow_id=blocking_workflow_id
        )


@router.post("/run-reservations/{run_id}/recover", operation_id="recoverRunReservation")
def recover_run(
    run_id: Id,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> lifecycle.Reservation:
    with authority(sid, "workflows:run", csrf(request, cookie, header), RUN_ROLES) as (app, grant):
        reservation, payload = lifecycle.lock_reservation(app, grant.subject_ref, run_id)
        with dry() as mode:
            lifecycle.recover_locked(mode, grant.subject_ref, reservation, payload)
        store.acknowledge_run(app, grant.subject_ref, run_id, payload)
        return lifecycle.get_reservation(app, grant.subject_ref, run_id)


@router.post("/run-reservations/{run_id}/release", operation_id="releaseRunReservation")
def release_run(
    run_id: Id,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> lifecycle.Reservation:
    with authority(sid, "workflows:run", csrf(request, cookie, header), RUN_ROLES) as (app, grant):
        reservation, payload = lifecycle.lock_reservation(app, grant.subject_ref, run_id)
        with dry() as mode:
            return lifecycle.release_locked(app, mode, grant.subject_ref, reservation, payload)


@router.get("/dry-runs/{run_id}", operation_id="getFixtureDryRun")
def get_run(run_id: Id, sid: Sid = None) -> RunState:
    with authority(sid, "workflows:read") as (app, grant):
        digest = store.check_import(app, grant.subject_ref, run_id)
        with dry() as mode:
            return store.read_run(mode, grant.subject_ref, run_id, digest)


@router.get("/dry-runs/{run_id}/clock", operation_id="getFixtureClock")
def get_clock(run_id: Id, sid: Sid = None) -> store.ClockStatus:
    with authority(sid, "workflows:read") as (app, grant):
        digest = store.check_import(app, grant.subject_ref, run_id)
        with dry() as mode:
            return store.clock_status(mode, grant.subject_ref, run_id, digest)


@router.get("/dry-runs/{run_id}/detail", operation_id="getFixtureRunDetail")
def run_detail(run_id: Id, sid: Sid = None) -> RunDetail:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        pin = lifecycle.read_detail_import(app, grant.subject_ref, run_id)
        with dry() as mode:
            payload, state = store._run(mode, grant.subject_ref, run_id, pin.digest)
            if (payload.graph.workflow_id, payload.graph.workflow_version) != (
                pin.workflow_id,
                pin.workflow_version,
            ):
                raise store.Conflict("run definition binding mismatch")
            status = store.clock_status(mode, grant.subject_ref, run_id, pin.digest)
            results = store.evaluations(
                mode, grant.subject_ref, run_id, pin.digest, max(state.evaluation_seq - 1, 0), 1
            )
            latest = results[0] if results else None
            if state.evaluation_seq and (
                latest is None
                or latest.state.evaluation_seq != state.evaluation_seq
                or latest.state.run_id != state.run_id
            ):
                raise store.Conflict("latest evaluation integrity mismatch")
            return RunDetail(
                definition=graph_record(payload.graph),
                state=state,
                clock=status,
                latest=latest,
                reservation_status=pin.reservation_status,
                definition_archived=pin.definition_archived,
                committed_enrolled=mode.execute(
                    "SELECT 1 FROM workflow.market_ingress_runs WHERE run_id=%s "
                    "UNION ALL SELECT 1 FROM workflow.committed_group_history "
                    "WHERE run_id=%s UNION ALL SELECT 1 FROM workflow.committed_mixed_history "
                    "WHERE run_id=%s LIMIT 1",
                    (run_id, run_id, run_id),
                ).fetchone()
                is not None,
            )


def read_run_view(sid: str | None, run_id: str) -> stream.View:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        digest = store.check_import(app, grant.subject_ref, run_id)
        with dry() as mode:
            payload, state = store._run(mode, grant.subject_ref, run_id, digest)
            status = store.clock_status(mode, grant.subject_ref, run_id, digest)
            results = store.evaluations(
                mode, grant.subject_ref, run_id, digest, max(state.evaluation_seq - 1, 0), 1
            )
            latest = results[0] if results else None
            if state.evaluation_seq and (
                latest is None
                or latest.state.evaluation_seq != state.evaluation_seq
                or latest.state.run_id != state.run_id
            ):
                raise store.Conflict("latest evaluation integrity mismatch")
            nodes = []
            for node in payload.graph.nodes:
                memory = state.memory.get(node.node_id)
                nodes.append(
                    NodeView(
                        node_id=node.node_id,
                        kind=node.node_type,
                        operator=node.config.operator if isinstance(node, LogicNode) else None,
                        result=latest.nodes.get(node.node_id)
                        if latest and not state.stopped
                        else None,
                        required_hits=node.config.hits
                        if isinstance(node, LatchNode)
                        else node.config.iterations
                        if isinstance(node, LoopNode)
                        else None,
                        expires_at=memory.expires if memory and not state.stopped else None,
                    )
                )
            now = store.db_now(mode)
            committed_view = (
                ingress_monitor.read(mode, payload, run_id, grant.auth_version, now)
                if "indicators:read" in grant.scopes and is_configured_owner(grant.subject_ref)
                else None
            )
            group_view = (
                group_monitor.read(mode, payload, state, grant.auth_version, now)
                if {"groups:read", "indicators:read"} <= set(grant.scopes)
                and is_configured_owner(grant.subject_ref)
                else None
            )
            mixed_view = (
                mixed_monitor.read(mode, payload, state, grant.auth_version, now)
                if {"groups:read", "indicators:read"} <= set(grant.scopes)
                and is_configured_owner(grant.subject_ref)
                else None
            )
            committed_enrolled = (
                group_monitor.exists(mode, run_id)
                or mode.execute(
                    "SELECT 1 FROM workflow.market_ingress_runs WHERE run_id=%s "
                    "UNION ALL SELECT 1 FROM workflow.committed_mixed_history "
                    "WHERE run_id=%s LIMIT 1",
                    (run_id, run_id),
                ).fetchone()
                is not None
            )
            view = RunLiveView(
                as_of=now,
                run_id=run_id,
                workflow_id=payload.graph.workflow_id,
                workflow_version=payload.graph.workflow_version,
                approval_hash=payload.graph.approval_hash(),
                evaluation_seq=state.evaluation_seq,
                evaluation_at=state.evaluation_at,
                reset_epoch=state.reset_epoch,
                next_reset_at=state.cycle.last_close if state.cycle and not state.stopped else None,
                stopped=state.stopped,
                stop_reason=state.stop_reason,
                pending_count=len(state.pending),
                intent_count=len(state.emitted),
                clock=status,
                nodes=nodes,
                condition_summary=condition_summary(payload.graph),
                committed=committed_view,
                committed_group=group_view,
                committed_mixed=mixed_view,
                committed_enrolled=committed_enrolled,
            )
        data = view.model_dump(mode="json")
        as_of = data.pop("as_of")
        return stream.View((grant.session_hash, grant.auth_version), as_of, data)


@router.get("/dry-runs/{run_id}/live-view", operation_id="getFixtureRunLiveView")
def run_live_view(run_id: Id, sid: Sid = None) -> RunLiveView:
    view = read_run_view(sid, run_id)
    return RunLiveView.model_validate({**view.data, "as_of": view.as_of})


@router.get("/dry-runs/{run_id}/stream", include_in_schema=False)
async def run_stream(request: Request, run_id: Id, sid: Sid = None) -> StreamingResponse:
    return await stream.open_stream(request, lambda: read_run_view(sid, run_id))


@router.get("/dry-runs/{run_id}/market-preview", operation_id="getWorkflowMarketPreview")
def market_preview(run_id: Id, sid: Sid = None) -> workflow_market.MarketPreview:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        if "indicators:read" not in grant.scopes or not is_configured_owner(grant.subject_ref):
            raise PermissionError("private market preview denied")
        digest = store.check_import(app, grant.subject_ref, run_id)
        with dry() as mode:
            payload, _ = store._run(mode, grant.subject_ref, run_id, digest)
        dsn = os.getenv("AUTOAXE_MARKET_READ_DSN")
        if not dsn:
            raise HTTPException(503, "market preview not configured")
        try:
            with psycopg.connect(dsn, connect_timeout=3) as market:
                return workflow_market.preview(market, payload, run_id)
        except PermissionDenied as exc:
            raise HTTPException(403, "market preview authority denied") from exc


@router.post(
    "/dry-runs/{run_id}/mixed-market-preview",
    operation_id="previewCommittedMixedConditions",
    dependencies=[BodyCheck],
)
def preview_mixed_conditions(
    run_id: Id,
    body: mixed_preview.MixedPreviewInput,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> mixed_preview.MixedPreview:
    with authority(sid, "workflows:read", csrf(request, cookie, header), touch=False) as (
        app,
        grant,
    ):
        if (
            not is_configured_owner(grant.subject_ref)
            or not {
                "groups:read",
                "indicators:read",
            }
            <= grant.scopes
        ):
            raise PermissionError("private mixed market preview denied")
        digest = store.check_import(app, grant.subject_ref, run_id)
        with dry() as mode:
            payload, _ = store._run(mode, grant.subject_ref, run_id, digest)
        dsn = os.getenv("AUTOAXE_MARKET_READ_DSN")
        if not dsn:
            raise HTTPException(503, "market preview not configured")
        try:
            with psycopg.connect(dsn, connect_timeout=3) as market:
                return mixed_preview.preview(market, payload, run_id, body)
        except PermissionDenied as exc:
            raise HTTPException(403, "mixed market authority denied") from exc


@contextmanager
def _mixed_connections(
    app: psycopg.Connection[Any],
    grant: SessionGrant,
    run_id: str,
    *,
    writable: bool,
) -> Iterator[tuple[psycopg.Connection[Any], psycopg.Connection[Any], str]]:
    if (
        not is_configured_owner(grant.subject_ref)
        or not {
            "workflows:read",
            "groups:read",
            "indicators:read",
        }
        <= grant.scopes
    ):
        raise PermissionError("private mixed sequence denied")
    digest = store.check_import(app, grant.subject_ref, run_id, writable=writable)
    dsn = os.getenv("AUTOAXE_MARKET_READ_DSN")
    if not dsn:
        raise HTTPException(503, "market read not configured")
    try:
        with dry() as mode, psycopg.connect(dsn, connect_timeout=3) as market:
            mode.execute("SET LOCAL transaction_timeout='15s'")
            yield mode, market, digest
    except PermissionDenied as exc:
        raise HTTPException(403, "mixed source authority denied") from exc


@router.get(
    "/dry-runs/{run_id}/mixed-sequence",
    operation_id="listCommittedMixedSequence",
)
def list_mixed_sequence(
    run_id: Id,
    sid: Sid = None,
    before: int | None = Query(None, ge=1, le=mixed_sequence.MAX_FRAMES),
    limit: int = Query(10, ge=1, le=mixed_monitor.MAX_PAGE),
) -> mixed_monitor.MixedSequencePage:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        with _mixed_connections(app, grant, run_id, writable=False) as (mode, market, digest):
            payload, _ = store._run(mode, grant.subject_ref, run_id, digest)
            return mixed_monitor.history(
                mode, market, payload, run_id, grant.auth_version, before, limit
            )


def _mixed_sequence_result(
    app: psycopg.Connection[Any],
    grant: SessionGrant,
    run_id: str,
    request_id: str,
    body: mixed_preview.MixedPreviewInput | None,
    *,
    condition_counts: bool = False,
) -> mixed_sequence.MixedSequenceResult:
    with _mixed_connections(app, grant, run_id, writable=body is not None) as (
        mode,
        market,
        digest,
    ):
        result = mixed_sequence.replay(
            mode,
            market,
            grant.subject_ref,
            run_id,
            digest,
            grant.auth_version,
            request_id,
            body=body,
            include_condition_counts=body is None and condition_counts,
        )
        assert result is not None
        return result


@router.post(
    "/dry-runs/{run_id}/mixed-sequence/{request_id}",
    operation_id="appendCommittedMixedSequence",
    dependencies=[BodyCheck],
)
def append_mixed_sequence(
    run_id: Id,
    request_id: Id,
    body: mixed_preview.MixedPreviewInput,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> mixed_sequence.MixedSequenceResult:
    with authority(sid, "workflows:run", csrf(request, cookie, header), RUN_ROLES) as (app, grant):
        return _mixed_sequence_result(app, grant, run_id, request_id, body)


@router.get(
    "/dry-runs/{run_id}/mixed-sequence/{request_id}",
    operation_id="getCommittedMixedSequence",
)
def get_mixed_sequence(
    run_id: Id, request_id: Id, sid: Sid = None, condition_counts: bool = False
) -> mixed_sequence.MixedSequenceResult:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        return _mixed_sequence_result(
            app, grant, run_id, request_id, None, condition_counts=condition_counts
        )


@router.post("/dry-runs/{run_id}/market-captures/{request_id}", operation_id="requestMarketCapture")
def request_market_capture(
    run_id: Id,
    request_id: Id,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
    refresh: bool = Query(False),
) -> capture.Receipt:
    with authority(sid, "workflows:run", csrf(request, cookie, header), RUN_ROLES) as (app, grant):
        if not {"workflows:read", "indicators:read"} <= grant.scopes or not is_configured_owner(
            grant.subject_ref
        ):
            raise PermissionError("private market capture denied")
        if not os.getenv("AUTOAXE_MARKET_READ_DSN"):
            raise HTTPException(503, "market capture not configured")
        digest = store.check_import(app, grant.subject_ref, run_id, writable=True)
        with dry() as mode:
            return capture.enqueue(
                mode,
                grant.subject_ref,
                run_id,
                digest,
                grant.auth_version,
                request_id,
                refresh_requested=refresh,
            )


@router.get("/dry-runs/{run_id}/market-captures/{request_id}", operation_id="getMarketCapture")
def get_market_capture(run_id: Id, request_id: Id, sid: Sid = None) -> capture.Receipt:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        if "indicators:read" not in grant.scopes or not is_configured_owner(grant.subject_ref):
            raise PermissionError("private market capture denied")
        digest = store.check_import(app, grant.subject_ref, run_id)
        with dry() as mode:
            return capture.receipt(mode, grant.subject_ref, run_id, digest, request_id)


@router.get(
    "/dry-runs/{run_id}/market-captures/{request_id}/check",
    operation_id="checkCapturedMarketConditions",
)
def check_captured_market(run_id: Id, request_id: Id, sid: Sid = None) -> committed.CommittedCheck:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        if "indicators:read" not in grant.scopes or not is_configured_owner(grant.subject_ref):
            raise PermissionError("private market capture denied")
        digest = store.check_import(app, grant.subject_ref, run_id)
        with dry() as mode:
            payload, _ = store._run(mode, grant.subject_ref, run_id, digest)
            saved = capture.receipt(mode, grant.subject_ref, run_id, digest, request_id)
        if saved.manifest is None:
            raise store.Conflict("capture not complete")
        dsn = os.getenv("AUTOAXE_MARKET_READ_DSN")
        if not dsn:
            raise HTTPException(503, "market capture not configured")
        try:
            with psycopg.connect(dsn, connect_timeout=3) as market:
                return committed.check(market, payload, saved.manifest, request_id)
        except PermissionDenied as exc:
            raise HTTPException(403, "capture source authority denied") from exc


def _sequence_result(
    app: psycopg.Connection[Any],
    grant: SessionGrant,
    run_id: str,
    request_id: str,
    *,
    append: bool,
    auto_refresh: bool = False,
) -> sequence.SequenceResult:
    if "indicators:read" not in grant.scopes or not is_configured_owner(grant.subject_ref):
        raise PermissionError("private committed sequence denied")
    digest = store.check_import(app, grant.subject_ref, run_id, writable=append)
    dsn = os.getenv("AUTOAXE_MARKET_READ_DSN")
    if not dsn:
        raise HTTPException(503, "market read not configured")
    try:
        with dry() as mode, psycopg.connect(dsn, connect_timeout=3) as market:
            mode.execute("SET LOCAL transaction_timeout='15s'")
            return sequence.replay(
                mode,
                market,
                grant.subject_ref,
                run_id,
                digest,
                request_id,
                append=append,
                auto_refresh=auto_refresh,
                auth_version=grant.auth_version,
            )
    except PermissionDenied as exc:
        raise HTTPException(403, "capture source authority denied") from exc


@router.post(
    "/dry-runs/{run_id}/market-captures/{request_id}/sequence",
    operation_id="appendCommittedConditionSequence",
)
def append_sequence(
    run_id: Id,
    request_id: Id,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
    auto_refresh: bool = Query(False),
) -> sequence.SequenceResult:
    with authority(sid, "workflows:run", csrf(request, cookie, header), RUN_ROLES) as (app, grant):
        if "workflows:read" not in grant.scopes:
            raise PermissionError("workflow read required")
        return _sequence_result(
            app, grant, run_id, request_id, append=True, auto_refresh=auto_refresh
        )


@router.get(
    "/dry-runs/{run_id}/market-captures/{request_id}/sequence",
    operation_id="getCommittedConditionSequence",
)
def get_sequence(run_id: Id, request_id: Id, sid: Sid = None) -> sequence.SequenceResult:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        return _sequence_result(app, grant, run_id, request_id, append=False)


@contextmanager
def _ingress_history_connections(
    sid: str | None, run_id: str
) -> Iterator[
    tuple[
        psycopg.Connection[Any], psycopg.Connection[Any], psycopg.Connection[Any], SessionGrant, str
    ]
]:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        if "indicators:read" not in grant.scopes or not is_configured_owner(grant.subject_ref):
            raise HTTPException(403, "private ingress history denied")
        digest = store.check_import(app, grant.subject_ref, run_id)
        dsn = os.getenv("AUTOAXE_MARKET_READ_DSN")
        if not dsn:
            raise HTTPException(503, "market read not configured")
        try:
            with dry() as mode, psycopg.connect(dsn, connect_timeout=3) as market:
                mode.execute("SET LOCAL transaction_timeout='15s'")
                yield app, mode, market, grant, digest
        except PermissionDenied as exc:
            raise HTTPException(403, "ingress history source authority denied") from exc


@router.get(
    "/dry-runs/{run_id}/ingress-history",
    operation_id="listCommittedIngressHistory",
)
def list_ingress_history(
    run_id: Id,
    sid: Sid = None,
    before: int | None = Query(None, ge=1, le=ingress_evaluation.MAX_LEDGER_FRAMES),
    limit: int = Query(10, ge=1, le=ingress_evaluation.MAX_HISTORY_PAGE),
) -> ingress_evaluation.IngressHistoryPage:
    with _ingress_history_connections(sid, run_id) as (app, mode, market, grant, digest):
        return ingress_evaluation.read_history_page(
            app, mode, market, grant.subject_ref, run_id, digest, grant.auth_version, before, limit
        )


@router.get(
    "/dry-runs/{run_id}/ingress-history/{ordinal}",
    operation_id="getCommittedIngressHistory",
)
def get_ingress_history(
    run_id: Id,
    ordinal: Annotated[int, Path(ge=1, le=ingress_evaluation.MAX_LEDGER_FRAMES)],
    sid: Sid = None,
) -> ingress_evaluation.HistoryAudit:
    with _ingress_history_connections(sid, run_id) as (app, mode, market, grant, digest):
        return ingress_evaluation.read_history(
            app, mode, market, grant.subject_ref, run_id, digest, grant.auth_version, ordinal
        )


@contextmanager
def _group_connections(
    app: psycopg.Connection[Any],
    grant: SessionGrant,
    run_id: str,
    *,
    writable: bool,
) -> Iterator[tuple[psycopg.Connection[Any], psycopg.Connection[Any], str]]:
    if not is_configured_owner(grant.subject_ref) or not {
        "indicators:read",
        "groups:read",
        "workflows:read",
    } <= set(grant.scopes):
        raise PermissionError("private committed group sequence denied")
    digest = store.check_import(app, grant.subject_ref, run_id, writable=writable)
    dsn = os.getenv("AUTOAXE_MARKET_READ_DSN")
    if not dsn:
        raise HTTPException(503, "market read not configured")
    try:
        with dry() as mode, psycopg.connect(dsn, connect_timeout=3) as market:
            mode.execute("SET LOCAL transaction_timeout='15s'")
            yield mode, market, digest
    except PermissionDenied as exc:
        raise HTTPException(403, "group source authority denied") from exc


@router.get(
    "/dry-runs/{run_id}/group-sequence",
    operation_id="listCommittedGroupSequence",
)
def list_group_sequence(
    run_id: Id,
    sid: Sid = None,
    before: int | None = Query(None, ge=1, le=group_sequence.MAX_FRAMES),
    limit: int = Query(10, ge=1, le=group_monitor.MAX_PAGE),
) -> group_monitor.GroupSequencePage:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        with _group_connections(app, grant, run_id, writable=False) as (mode, market, digest):
            payload, _ = store._run(mode, grant.subject_ref, run_id, digest)
            return group_monitor.history(
                mode, market, payload, run_id, grant.auth_version, before, limit
            )


def _group_sequence_result(
    app: psycopg.Connection[Any],
    grant: SessionGrant,
    run_id: str,
    request_id: str,
    policy: GroupPolicy | None,
) -> group_sequence.GroupSequenceResult:
    with _group_connections(app, grant, run_id, writable=policy is not None) as (
        mode,
        market,
        digest,
    ):
        result = group_sequence.replay(
            mode,
            market,
            grant.subject_ref,
            run_id,
            digest,
            grant.auth_version,
            request_id,
            policy=policy,
        )
        assert result is not None
        return result


@router.post(
    "/dry-runs/{run_id}/group-sequence/{request_id}",
    operation_id="appendCommittedGroupSequence",
    dependencies=[BodyCheck],
)
def append_group_sequence(
    run_id: Id,
    request_id: Id,
    policy: GroupPolicy,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> group_sequence.GroupSequenceResult:
    with authority(sid, "workflows:run", csrf(request, cookie, header), RUN_ROLES) as (app, grant):
        return _group_sequence_result(app, grant, run_id, request_id, policy)


@router.get(
    "/dry-runs/{run_id}/group-sequence/{request_id}",
    operation_id="getCommittedGroupSequence",
)
def get_group_sequence(
    run_id: Id,
    request_id: Id,
    sid: Sid = None,
) -> group_sequence.GroupSequenceResult:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        return _group_sequence_result(app, grant, run_id, request_id, None)


@router.post("/dry-runs/{run_id}/clock", operation_id="enableFixtureClock")
def enable_clock(
    run_id: Id,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> store.ClockStatus:
    with authority(sid, "workflows:run", csrf(request, cookie, header), RUN_ROLES) as (app, grant):
        digest = store.check_import(app, grant.subject_ref, run_id, writable=True)
        with dry() as mode:
            return store.enable_clock(mode, grant.subject_ref, run_id, digest, grant.auth_version)


@router.post(
    "/dry-runs/{run_id}/evaluate", operation_id="evaluateFixtureDryRun", dependencies=[BodyCheck]
)
def run_evaluate(
    run_id: Id,
    body: Evaluation,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> EvaluationResult:
    with authority(sid, "workflows:run", csrf(request, cookie, header), RUN_ROLES) as (app, grant):
        digest = store.check_import(app, grant.subject_ref, run_id, writable=True)
        with dry() as mode:
            return store.commit_evaluation(
                mode, grant.subject_ref, run_id, digest, body, auth_version=grant.auth_version
            )


@router.post(
    "/dry-runs/{run_id}/refresh/{generation}",
    operation_id="completeFixtureRefresh",
    dependencies=[BodyCheck],
)
def run_refresh(
    run_id: Id,
    generation: Hash,
    body: FixtureRefreshInput,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> EvaluationResult:
    with authority(sid, "workflows:run", csrf(request, cookie, header), RUN_ROLES) as (app, grant):
        digest = store.check_import(app, grant.subject_ref, run_id, writable=True)
        with dry() as mode:
            store.stage_fixture_refresh(
                mode,
                grant.subject_ref,
                run_id,
                digest,
                generation,
                body.status,
                body.event,
                auth_version=grant.auth_version,
            )
        # The first transaction has committed; stop and state are checked again
        # under the run lock. A retry after a crash reuses the exact snapshot.
        with dry() as mode:
            return store.consume_fixture_refresh(
                mode, grant.subject_ref, run_id, digest, generation, auth_version=grant.auth_version
            )


@router.get("/dry-runs/{run_id}/inbox", operation_id="listFixtureInbox")
def get_inbox(
    run_id: Id, sid: Sid = None, after: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=50)
) -> inbox.InboxPage:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        digest = store.check_import(app, grant.subject_ref, run_id)
        with dry() as mode:
            return inbox.list_receipts(mode, grant.subject_ref, run_id, digest, after, limit)


@router.get("/dry-runs/{run_id}/inbox/{event_id}", operation_id="getFixtureInboxEvent")
def get_inbox_event(run_id: Id, event_id: Id, sid: Sid = None) -> inbox.InboxReceipt:
    with authority(sid, "workflows:read", touch=False) as (app, grant):
        digest = store.check_import(app, grant.subject_ref, run_id)
        with dry() as mode:
            return inbox.get_receipt(mode, grant.subject_ref, run_id, digest, event_id)


@router.post(
    "/dry-runs/{run_id}/inbox", operation_id="enqueueFixtureEvent", dependencies=[BodyCheck]
)
def enqueue_event(
    run_id: Id,
    body: Evaluation,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> inbox.InboxReceipt:
    with authority(sid, "workflows:run", csrf(request, cookie, header), RUN_ROLES) as (app, grant):
        digest = store.check_import(app, grant.subject_ref, run_id, writable=True)
        with dry() as mode:
            return inbox.enqueue(mode, grant.subject_ref, run_id, digest, grant.auth_version, body)


@router.post(
    "/dry-runs/{run_id}/inbox-refresh/{generation}",
    operation_id="enqueueFixtureRefresh",
    dependencies=[BodyCheck],
)
def enqueue_refresh(
    run_id: Id,
    generation: Hash,
    body: FixtureRefreshInput,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> inbox.InboxReceipt:
    with authority(sid, "workflows:run", csrf(request, cookie, header), RUN_ROLES) as (app, grant):
        digest = store.check_import(app, grant.subject_ref, run_id, writable=True)
        with dry() as mode:
            return inbox.enqueue(
                mode,
                grant.subject_ref,
                run_id,
                digest,
                grant.auth_version,
                body.event,
                generation=generation,
                status=body.status,
            )


@router.post("/dry-runs/{run_id}/stop", operation_id="stopFixtureDryRun")
def run_stop(
    run_id: Id,
    request: Request,
    sid: Sid = None,
    cookie: CsrfCookie = None,
    header: CsrfHeader = None,
) -> RunState:
    with authority(sid, "workflows:run", csrf(request, cookie, header), RUN_ROLES) as (app, grant):
        digest = store.check_import(app, grant.subject_ref, run_id, writable=True)
        with dry() as mode:
            return store.stop_run(mode, grant.subject_ref, run_id, digest)


@router.get("/dry-runs/{run_id}/evaluations", operation_id="listFixtureEvaluations")
def run_history(
    run_id: Id, sid: Sid = None, after: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=50)
) -> EvaluationPage:
    with authority(sid, "workflows:read") as (app, grant):
        digest = store.check_import(app, grant.subject_ref, run_id)
        with dry() as mode:
            rows = store.evaluations(mode, grant.subject_ref, run_id, digest, after, limit + 1)
    return EvaluationPage(
        data=rows[:limit],
        next_cursor=rows[limit - 1].state.evaluation_seq if len(rows) > limit else None,
    )

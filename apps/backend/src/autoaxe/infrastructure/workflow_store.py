"""Control registry + separate DRY_RUN ledger. No cross-DB atomicity assumed."""

from datetime import datetime, timedelta
from typing import Any, Literal, cast

from psycopg import Connection, sql
from psycopg.types.json import Jsonb

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, StockGroup, Time
from autoaxe.domain.workflow_calendar import NY, advance, bounds
from autoaxe.domain.workflow_clock import clock_transition, next_due
from autoaxe.domain.workflow_core import (
    Evaluation,
    EvaluationResult,
    Graph,
    GroupMemberNode,
    LoopNode,
    RefreshAck,
    RunState,
    WorkflowConditionNode,
    evaluate,
    group_pins,
    validate_dependencies,
)

Kind = Literal["group", "workflow"]
Definition = StockGroup | Graph


class Conflict(ValueError):
    pass


class ClockLeaseLost(Conflict):
    """A previous lease may not commit or reschedule after expiry or takeover."""


class InboxLeaseLost(Conflict):
    """Expired or superseded event deliveries cannot change the run."""


CLOCK_PREFIX = "clock:"


class ClockStatus(Model):
    status: Literal["manual", "active", "failed", "stopped"]
    next_due: Time | None = None
    last_tick: Time | None = None
    reason: str | None = None
    due_now: bool = False


class ClockLease(Model):
    run_id: Id
    owner: str
    digest: str
    auth_version: int
    fence: int
    worker: Id
    due: Time


class InboxLease(Model):
    run_id: Id
    event_id: Id
    owner: str
    digest: str
    auth_version: int
    ordinal: int
    fence: int
    worker: Id


def db_now(conn: Connection[Any]) -> datetime:
    row = conn.execute("SELECT clock_timestamp()").fetchone()
    assert row is not None
    return cast(datetime, row[0])


def worker_pulse(conn: Connection[Any], kind: Literal["clock", "inbox"], interval: int) -> None:
    _dry(conn)
    if not 1 <= interval <= 60:
        raise ValueError("invalid poll interval")
    now = db_now(conn)
    conn.execute(
        "INSERT INTO workflow.worker_pool(kind,last_poll_at,healthy_until) VALUES (%s,%s,%s) "
        "ON CONFLICT(kind) DO UPDATE SET last_poll_at=excluded.last_poll_at,"
        "healthy_until=excluded.healthy_until "
        "WHERE workflow.worker_pool.last_poll_at<=excluded.last_poll_at",
        (kind, now, now + timedelta(seconds=2 * interval + 10)),
    )


def _principal(conn: Connection[Any], db: str, role: str = "runtime") -> None:
    if conn.execute("SELECT current_database(),current_user").fetchone() != (db, db + "_" + role):
        raise PermissionError("wrong workflow database principal")


def _app(conn: Connection[Any]) -> None:
    _principal(conn, "autoaxe_app")


def _dry(conn: Connection[Any]) -> None:
    _principal(conn, "autoaxe_dry_run")


def _tables(kind: Kind) -> tuple[sql.Identifier, sql.Identifier, sql.Identifier]:
    if kind == "group":
        return (
            sql.Identifier("control", "stock_groups"),
            sql.Identifier("control", "stock_group_versions"),
            sql.Identifier("group_id"),
        )
    if kind == "workflow":
        return (
            sql.Identifier("control", "workflows"),
            sql.Identifier("control", "workflow_versions"),
            sql.Identifier("workflow_id"),
        )
    raise ValueError("unknown definition kind")


def _lock(conn: Connection[Any], kind: Kind, id_: str) -> None:
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("definition:" + kind + ":" + id_,)
    )


def _workflow_registry_lock(conn: Connection[Any]) -> None:
    # Serialize workflow saves, retirement and reservation before per-definition locks.
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('workflow-registry',0))")


def _children(conn: Connection[Any], owner: str, graph: Graph) -> tuple[Graph, ...]:
    definitions: dict[tuple[str, int], Graph] = {}
    todo = [graph]
    while todo:
        current = todo.pop()
        for n in current.nodes:
            if not isinstance(n, (WorkflowConditionNode, LoopNode)):
                continue
            key = (n.config.workflow_id, n.config.workflow_version)
            if key not in definitions:
                if len(definitions) >= 300:
                    raise Conflict("workflow dependency limit")
                child = cast(Graph, get_definition(conn, owner, "workflow", *key))
                definitions[key] = child
                todo.append(child)
    return validate_dependencies(graph, definitions)


def _parse(kind: Kind, value: dict[str, Any]) -> Definition:
    return StockGroup.model_validate(value) if kind == "group" else Graph.model_validate(value)


def get_definition(
    conn: Connection[Any],
    owner: str,
    kind: Kind,
    id_: str,
    version: int | None = None,
    *,
    allow_retired: bool = False,
) -> Definition:
    _app(conn)
    table, versions, col = _tables(kind)
    row = conn.execute(
        sql.SQL("""SELECT v.definition,v.checksum,v.version FROM {} d JOIN {} v USING({})
          WHERE d.{}=%s AND d.owner_ref=%s AND (d.retired_at IS NULL OR %s)
          AND v.version=COALESCE(%s,d.latest_version)""").format(table, versions, col, col),
        (id_, owner, allow_retired, version),
    ).fetchone()
    if row is None:
        raise KeyError("definition not found")
    definition = _parse(kind, row[0])
    # The digest protects the body, but reference and retirement guards use
    # the registry key. Never accept a valid body under a different key.
    identity = (
        (definition.group_id, definition.version)
        if isinstance(definition, StockGroup)
        else (definition.workflow_id, definition.workflow_version)
    )
    if identity != (id_, row[2]):
        raise Conflict("definition identity mismatch")
    if (
        isinstance(definition, Graph)
        and not allow_retired
        and conn.execute(
            "SELECT 1 FROM control.workflow_version_archives "
            "WHERE workflow_id=%s AND workflow_version=%s",
            (id_, definition.workflow_version),
        ).fetchone()
    ):
        raise KeyError("workflow version archived")
    digest = (
        definition.checksum() if isinstance(definition, StockGroup) else definition.approval_hash()
    )
    if digest != row[1]:
        raise Conflict("definition integrity mismatch")
    return definition


def list_definitions(
    conn: Connection[Any],
    owner: str,
    kind: Kind,
    *,
    after: str = "",
    search: str = "",
    limit: int = 50,
) -> list[Definition]:
    _app(conn)
    table, versions, col = _tables(kind)
    rows = conn.execute(
        sql.SQL("""SELECT d.{} FROM {} d JOIN {} v USING({})
          WHERE d.owner_ref=%s AND d.retired_at IS NULL AND d.{}>%s
          AND v.version=d.latest_version AND strpos(lower(v.definition->>'name'),lower(%s))>0
          ORDER BY d.{} LIMIT %s""").format(col, table, versions, col, col, col),
        (owner, after, search, limit),
    ).fetchall()
    return [get_definition(conn, owner, kind, row[0]) for row in rows]


def save_definition[D: (StockGroup, Graph)](
    conn: Connection[Any], owner: str, definition: D, expected: int
) -> D:
    _app(conn)
    # Revalidate to guard against model_copy(update=...) bypass and mutable nested values.
    kind: Kind = "group" if isinstance(definition, StockGroup) else "workflow"
    definition = cast(D, _parse(kind, definition.model_dump(mode="json")))
    if isinstance(definition, StockGroup):
        id_, version, digest = definition.group_id, definition.version, definition.checksum()
    else:
        id_, version, digest = (
            definition.workflow_id,
            definition.workflow_version,
            definition.approval_hash(),
        )
    if expected < 0 or version != expected + 1:
        raise Conflict("expected version mismatch")
    table, versions, col = _tables(kind)
    if kind == "workflow":
        _workflow_registry_lock(conn)
    _lock(conn, kind, id_)
    row = conn.execute(
        sql.SQL("SELECT owner_ref,latest_version,retired_at FROM {} WHERE {}=%s FOR UPDATE").format(
            table, col
        ),
        (id_,),
    ).fetchone()
    if row is not None and (row[0] != owner or row[2] is not None):
        raise Conflict("definition unavailable")
    if row and row[1] == version:
        existing = get_definition(conn, owner, kind, id_, version)
        if existing.model_dump(mode="json") == definition.model_dump(mode="json"):
            return cast(D, existing)
        raise Conflict("version already exists")
    if (row[1] if row else 0) != expected:
        raise Conflict("concurrent definition change")
    groups: dict[tuple[str, int], StockGroup] = {}
    child_refs: set[tuple[str, int]] = set()
    if isinstance(definition, Graph):
        _children(conn, owner, definition)
        child_refs = {
            (n.config.workflow_id, n.config.workflow_version)
            for n in definition.nodes
            if isinstance(n, (WorkflowConditionNode, LoopNode))
        }
        # Serialize group deletion with graph reference reservation. All group
        # locks are sorted; no group operation acquires workflow locks.
        pins = [pin for n in definition.nodes for pin in group_pins(n)]
        refs = {(pin.group_id, pin.group_version) for pin in pins}
        for gid in sorted({ref[0] for ref in refs}):
            _lock(conn, "group", gid)
        for gid, gv in sorted(refs):
            groups[(gid, gv)] = cast(StockGroup, get_definition(conn, owner, "group", gid, gv))
        for pin in pins:
            if groups[(pin.group_id, pin.group_version)].checksum() != pin.group_checksum:
                raise Conflict("group reference checksum mismatch")
        for node in definition.nodes:
            if isinstance(node, GroupMemberNode):
                c = node.config
                if c.aggregation == "N_OF_M" and c.minimum > len(
                    groups[(c.group_id, c.group_version)].members
                ):
                    raise Conflict("member condition minimum exceeds group size")
    if row is None:
        conn.execute(
            sql.SQL("INSERT INTO {} ({},owner_ref,latest_version) VALUES (%s,%s,%s)").format(
                table, col
            ),
            (id_, owner, version),
        )
    else:
        conn.execute(
            sql.SQL("UPDATE {} SET latest_version=%s WHERE {}=%s").format(table, col),
            (version, id_),
        )
    conn.execute(
        sql.SQL("INSERT INTO {} ({},version,definition,checksum) VALUES (%s,%s,%s,%s)").format(
            versions, col
        ),
        (id_, version, Jsonb(definition.model_dump(mode="json")), digest),
    )
    for gid, gv in groups:
        conn.execute(
            "INSERT INTO control.group_references VALUES (%s,%s,%s,%s)", (id_, version, gid, gv)
        )
    for cid, cv in sorted(child_refs):
        conn.execute(
            "INSERT INTO control.workflow_references VALUES (%s,%s,%s,%s)", (id_, version, cid, cv)
        )
    return definition


def retire_definition(
    conn: Connection[Any], owner: str, kind: Kind, id_: str, expected: int
) -> None:
    _app(conn)
    if kind == "workflow":
        _workflow_registry_lock(conn)
    _lock(conn, kind, id_)
    table, _, col = _tables(kind)
    row = conn.execute(
        sql.SQL(
            "SELECT latest_version,retired_at FROM {} WHERE {}=%s AND owner_ref=%s FOR UPDATE"
        ).format(table, col),
        (id_, owner),
    ).fetchone()
    if row is None:
        raise KeyError("definition not found")
    if row[0] != expected:
        raise Conflict("concurrent definition change")
    if row[1] is not None:
        return
    if kind == "group":
        referenced = conn.execute(
            """SELECT 1 FROM control.group_references r
            JOIN control.workflows w ON w.workflow_id=r.workflow_id
            LEFT JOIN control.workflow_version_archives a
              ON (a.workflow_id,a.workflow_version)=(r.workflow_id,r.workflow_version)
            WHERE r.group_id=%s AND w.retired_at IS NULL AND a.workflow_id IS NULL
            UNION ALL
            SELECT 1 FROM control.workflow_draft_group_refs r JOIN control.workflow_drafts d
              ON (r.owner_ref,r.draft_id,r.revision)=(d.owner_ref,d.draft_id,d.latest_revision)
            WHERE r.group_id=%s AND d.closed_at IS NULL LIMIT 1""",
            (id_, id_),
        ).fetchone()
    else:
        referenced = workflow_blocked(conn, id_)
    if referenced:
        raise Conflict("definition has pinned references")
    conn.execute(
        sql.SQL("UPDATE {} SET retired_at=clock_timestamp() WHERE {}=%s").format(table, col), (id_,)
    )


def workflow_blocked(conn: Connection[Any], id_: str, version: int | None = None) -> bool:
    return bool(
        conn.execute(
            """SELECT 1 FROM control.run_imports r
          LEFT JOIN control.run_reference_releases x USING(run_id)
          WHERE r.workflow_id=%s AND (%s::bigint IS NULL OR r.workflow_version=%s)
            AND x.run_id IS NULL
        UNION ALL
        SELECT 1 FROM control.workflow_references r
          JOIN control.workflows w ON w.workflow_id=r.workflow_id
          LEFT JOIN control.workflow_version_archives a
            ON (a.workflow_id,a.workflow_version)=(r.workflow_id,r.workflow_version)
          WHERE r.child_id=%s AND (%s::bigint IS NULL OR r.child_version=%s)
            AND w.retired_at IS NULL AND a.workflow_id IS NULL
        UNION ALL
        SELECT 1 FROM control.workflow_draft_child_refs r JOIN control.workflow_drafts d
          ON (r.owner_ref,r.draft_id,r.revision)=(d.owner_ref,d.draft_id,d.latest_revision)
        WHERE r.child_id=%s AND (%s::bigint IS NULL OR r.child_version=%s)
          AND d.closed_at IS NULL
        UNION ALL
        SELECT 1 FROM control.workflow_draft_revisions r JOIN control.workflow_drafts d
          ON (r.owner_ref,r.draft_id,r.revision)=(d.owner_ref,d.draft_id,d.latest_revision)
        WHERE r.workflow_id=%s AND r.base_version>0 AND (%s::bigint IS NULL OR r.base_version=%s)
          AND d.closed_at IS NULL LIMIT 1""",
            (
                id_,
                version,
                version,
                id_,
                version,
                version,
                id_,
                version,
                version,
                id_,
                version,
                version,
            ),
        ).fetchone()
    )


def archive_version(conn: Connection[Any], owner: str, id_: str, version: int) -> None:
    _app(conn)
    _workflow_registry_lock(conn)
    _lock(conn, "workflow", id_)
    row = conn.execute(
        "SELECT latest_version,retired_at FROM control.workflows "
        "WHERE workflow_id=%s AND owner_ref=%s FOR UPDATE",
        (id_, owner),
    ).fetchone()
    if row is None:
        raise KeyError("workflow not found")
    get_definition(conn, owner, "workflow", id_, version, allow_retired=True)
    if (
        row[1] is not None
        or conn.execute(
            "SELECT 1 FROM control.workflow_version_archives "
            "WHERE workflow_id=%s AND workflow_version=%s",
            (id_, version),
        ).fetchone()
    ):
        return
    if version == row[0] or workflow_blocked(conn, id_, version):
        raise Conflict("latest or referenced workflow version cannot be archived")
    conn.execute(
        "INSERT INTO control.workflow_version_archives(workflow_id,workflow_version) "
        "VALUES (%s,%s)",
        (id_, version),
    )


class Imported(Model):
    graph: Graph
    groups: tuple[StockGroup, ...]
    children: tuple[Graph, ...] = ()


def verify_imported(payload: Imported) -> None:
    """Check the complete immutable pin closure, not just the enclosing digest."""
    children = {(g.workflow_id, g.workflow_version): g for g in payload.children}
    groups = {(g.group_id, g.version): g for g in payload.groups}
    try:
        closure = validate_dependencies(payload.graph, children)
    except ValueError as exc:
        raise Conflict("imported reference integrity mismatch") from exc
    pins = [p for g in (payload.graph, *closure) for n in g.nodes for p in group_pins(n)]
    if (
        len(children) != len(payload.children)
        or len(closure) != len(children)
        or len(groups) != len(payload.groups)
        or groups.keys() != {(p.group_id, p.group_version) for p in pins}
        or any(groups[(p.group_id, p.group_version)].checksum() != p.group_checksum for p in pins)
    ):
        raise Conflict("imported reference integrity mismatch")


def reserve_run(
    conn: Connection[Any],
    owner: str,
    run_id: str,
    workflow_id: str,
    version: int,
    approval_hash: str,
) -> Imported:
    """Commit this durable reservation before opening the mode DB transaction."""
    _app(conn)
    _workflow_registry_lock(conn)
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("dry-run:" + run_id,))
    _lock(conn, "workflow", workflow_id)
    old = conn.execute(
        "SELECT owner_ref,workflow_id,workflow_version,payload,payload_hash "
        "FROM control.run_imports WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    if old:
        if old[:3] != (owner, workflow_id, version):
            raise Conflict("run id already reserved")
        if conn.execute(
            "SELECT 1 FROM control.run_reference_releases WHERE run_id=%s",
            (run_id,),
        ).fetchone():
            raise Conflict("run reservation terminal")
        payload = Imported.model_validate(old[3])
        if canonical_sha256(payload.model_dump(mode="json")) != old[4] or (
            payload.graph.workflow_id,
            payload.graph.workflow_version,
        ) != (workflow_id, version):
            raise Conflict("reservation integrity mismatch")
        if payload.graph.approval_hash() != approval_hash:
            raise Conflict("run approval hash mismatch")
        verify_imported(payload)
        return payload
    graph = cast(Graph, get_definition(conn, owner, "workflow", workflow_id, version))
    if graph.approval_hash() != approval_hash:
        raise Conflict("run approval hash mismatch")
    children = _children(conn, owner, graph)
    pins = [pin for g in (graph, *children) for n in g.nodes for pin in group_pins(n)]
    refs = {(pin.group_id, pin.group_version) for pin in pins}
    groups = {
        (gid, gv): cast(StockGroup, get_definition(conn, owner, "group", gid, gv))
        for gid, gv in sorted(refs)
    }
    for pin in pins:
        if groups[(pin.group_id, pin.group_version)].checksum() != pin.group_checksum:
            raise Conflict("group reference checksum mismatch")
    payload = Imported(graph=graph, groups=tuple(groups.values()), children=children)
    value = payload.model_dump(mode="json")
    conn.execute(
        """INSERT INTO control.run_imports
        (run_id,owner_ref,workflow_id,workflow_version,payload,payload_hash,status)
        VALUES (%s,%s,%s,%s,%s,%s,'reserved')""",
        (run_id, owner, workflow_id, version, Jsonb(value), canonical_sha256(value)),
    )
    return payload


def import_run(conn: Connection[Any], owner: str, run_id: str, payload: Imported) -> RunState:
    _dry(conn)
    verify_imported(payload)
    value = payload.model_dump(mode="json")
    digest = canonical_sha256(value)
    state = RunState(run_id=run_id)
    conn.execute(
        """INSERT INTO workflow.runs
       (run_id,owner_ref,workflow_id,workflow_version,payload_hash,definition,state)
       VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (run_id) DO NOTHING""",
        (
            run_id,
            owner,
            payload.graph.workflow_id,
            payload.graph.workflow_version,
            digest,
            Jsonb(value),
            Jsonb(state.model_dump(mode="json")),
        ),
    )
    return _run(conn, owner, run_id, digest)[1]


def acknowledge_run(conn: Connection[Any], owner: str, run_id: str, payload: Imported) -> None:
    _app(conn)
    result = conn.execute(
        """UPDATE control.run_imports SET status='imported',
      imported_at=COALESCE(imported_at,clock_timestamp())
      WHERE run_id=%s AND owner_ref=%s AND payload_hash=%s
        AND NOT EXISTS (SELECT 1 FROM control.run_reference_releases x
                        WHERE x.run_id=control.run_imports.run_id)""",
        (run_id, owner, canonical_sha256(payload.model_dump(mode="json"))),
    )
    if result.rowcount != 1:
        raise Conflict("run acknowledgement mismatch")


def check_import(conn: Connection[Any], owner: str, run_id: str, *, writable: bool = False) -> str:
    _app(conn)
    row = conn.execute(
        "SELECT payload_hash FROM control.run_imports "
        "WHERE run_id=%s AND owner_ref=%s AND status='imported'",
        (run_id, owner),
    ).fetchone()
    if row is None:
        raise KeyError("imported run not found")
    if (
        writable
        and conn.execute(
            "SELECT 1 FROM control.run_reference_releases WHERE run_id=%s", (run_id,)
        ).fetchone()
    ):
        raise Conflict("run reference released")
    return str(row[0])


def _run(conn: Connection[Any], owner: str, run_id: str, digest: str) -> tuple[Imported, RunState]:
    _dry(conn)
    row = conn.execute(
        """SELECT definition,state,evaluation_seq,stopped FROM workflow.runs
      WHERE run_id=%s AND owner_ref=%s AND payload_hash=%s FOR UPDATE""",
        (run_id, owner, digest),
    ).fetchone()
    if row is None:
        raise KeyError("run not found")
    payload, state = Imported.model_validate(row[0]), RunState.model_validate(row[1])
    if (
        canonical_sha256(payload.model_dump(mode="json")) != digest
        or state.run_id != run_id
        or state.evaluation_seq != row[2]
        or state.stopped != row[3]
    ):
        raise Conflict("mode ledger integrity mismatch")
    verify_imported(payload)
    return payload, state


def read_run(conn: Connection[Any], owner: str, run_id: str, digest: str) -> RunState:
    return _run(conn, owner, run_id, digest)[1]


def require_fixture_lane(conn: Connection[Any], run_id: str) -> None:
    """Call under the run row lock; committed enrollment is never a fixture run."""
    if conn.execute(
        "SELECT 1 FROM workflow.market_ingress_runs WHERE run_id=%s "
        "UNION ALL SELECT 1 FROM workflow.committed_group_history WHERE run_id=%s "
        "UNION ALL SELECT 1 FROM workflow.committed_mixed_history WHERE run_id=%s LIMIT 1",
        (run_id, run_id, run_id),
    ).fetchone():
        raise Conflict("run reserved for committed market ingress")


def _inbox_guard(conn: Connection[Any], run_id: str, event_id: str | None = None) -> None:
    if conn.execute(
        "SELECT 1 FROM workflow.event_inbox WHERE run_id=%s "
        "AND (status IN ('queued','leased') OR event_id=%s) LIMIT 1",
        (run_id, event_id),
    ).fetchone():
        raise Conflict("event reserved or inbox delivery pending")


def _cancel_inbox(conn: Connection[Any], run_id: str, except_event: str | None = None) -> None:
    conn.execute(
        "UPDATE workflow.event_inbox SET status='canceled',reason='run_stopped',"
        "lease_owner=NULL,lease_until=NULL,fence=fence+1,finished_at=clock_timestamp() "
        "WHERE run_id=%s AND status IN ('queued','leased') AND event_id IS DISTINCT FROM %s",
        (run_id, except_event),
    )
    conn.execute(
        "UPDATE workflow.market_captures SET status='canceled',reason='run_stopped',"
        "lease_owner=NULL,lease_until=NULL,fence=fence+1,finished_at=clock_timestamp() "
        "WHERE run_id=%s AND status IN ('queued','leased')",
        (run_id,),
    )
    conn.execute(
        "UPDATE workflow.market_ingress_runs SET status='stopped',reason='run_stopped' "
        "WHERE run_id=%s AND status='active'",
        (run_id,),
    )


def require_inbox_lease(conn: Connection[Any], lease: InboxLease) -> datetime:
    row = conn.execute(
        "SELECT ordinal,auth_version,status,fence,lease_owner,lease_until "
        "FROM workflow.event_inbox WHERE run_id=%s AND event_id=%s FOR UPDATE",
        (lease.run_id, lease.event_id),
    ).fetchone()
    if (
        row is None
        or row[:5] != (lease.ordinal, lease.auth_version, "leased", lease.fence, lease.worker)
        or row[5] is None
        or row[5] <= db_now(conn)
    ):
        raise InboxLeaseLost("inbox lease stale")
    return cast(datetime, row[5])


def clock_status(conn: Connection[Any], owner: str, run_id: str, digest: str) -> ClockStatus:
    _run(conn, owner, run_id, digest)
    row = conn.execute(
        "SELECT status,next_due,last_tick,reason,COALESCE(next_due<=clock_timestamp(),false) "
        "FROM workflow.clock_schedules WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    return (
        ClockStatus(status=row[0], next_due=row[1], last_tick=row[2], reason=row[3], due_now=row[4])
        if row
        else ClockStatus(status="manual")
    )


def enable_clock(
    conn: Connection[Any], owner: str, run_id: str, digest: str, auth_version: int
) -> ClockStatus:
    payload, state = _run(conn, owner, run_id, digest)
    require_fixture_lane(conn, run_id)
    now = db_now(conn)
    if state.stopped:
        raise Conflict("run stopped")
    _inbox_guard(conn, run_id)
    if (
        state.evaluation_at is not None
        and not now - timedelta(minutes=5) <= state.evaluation_at <= now
    ):
        raise Conflict("wall clock requires a recent real-time fixture run")
    # Check calendar coverage before enrolling; an empty run starts at first tick.
    advance(
        state.cycle,
        state.reset_epoch,
        now,
        payload.graph.reset_policy.business_days,
        payload.graph.reset_policy.calendar_version,
    )
    current = conn.execute(
        "SELECT status,auth_version FROM workflow.clock_schedules WHERE run_id=%s FOR UPDATE",
        (run_id,),
    ).fetchone()
    if current == ("active", auth_version):
        return clock_status(conn, owner, run_id, digest)
    if current is not None:
        raise Conflict("clock already enrolled; start a new run after failure or authority change")
    conn.execute(
        "INSERT INTO workflow.clock_schedules(run_id,auth_version,status,next_due) "
        "VALUES (%s,%s,'active',%s)",
        (
            run_id,
            auth_version,
            next_due(
                state,
                payload.graph,
                workflows={(g.workflow_id, g.workflow_version): g for g in payload.children},
            )
            or now,
        ),
    )
    return clock_status(conn, owner, run_id, digest)


def _reschedule_clock(
    conn: Connection[Any], state: RunState, payload: Imported, *, tick: bool = False
) -> None:
    # The run lock precedes the schedule lock everywhere except short claims,
    # which never lock a run. Manual transitions invalidate an outstanding lease.
    conn.execute(
        "UPDATE workflow.clock_schedules SET status=%s,next_due=%s,"
        "lease_owner=NULL,lease_until=NULL,fence=fence+1,"
        "reason=%s,last_tick=CASE WHEN %s THEN %s ELSE last_tick END "
        "WHERE run_id=%s AND status='active'",
        (
            "stopped" if state.stopped else "active",
            next_due(
                state,
                payload.graph,
                workflows={(g.workflow_id, g.workflow_version): g for g in payload.children},
            ),
            "run_stopped" if state.stopped else None,
            tick,
            state.evaluation_at,
            state.run_id,
        ),
    )


def claim_clock(conn: Connection[Any], worker: str, lease_seconds: int = 30) -> ClockLease | None:
    _dry(conn)
    if not 1 <= lease_seconds <= 120:
        raise ValueError("invalid clock lease duration")
    row = conn.execute(
        """WITH due AS (
          SELECT run_id FROM workflow.clock_schedules
          WHERE status='active' AND next_due<=clock_timestamp()
          AND (lease_until IS NULL OR lease_until<=clock_timestamp())
          ORDER BY next_due,run_id FOR UPDATE SKIP LOCKED LIMIT 1
        )
        UPDATE workflow.clock_schedules s
        SET fence=s.fence+1,lease_owner=%s,lease_until=clock_timestamp()+%s*interval '1 second'
        FROM due,workflow.runs r WHERE s.run_id=due.run_id AND r.run_id=s.run_id
        RETURNING s.run_id,r.owner_ref,r.payload_hash,s.auth_version,s.fence,s.next_due""",
        (worker, lease_seconds),
    ).fetchone()
    return (
        ClockLease(
            run_id=row[0],
            owner=row[1],
            digest=row[2],
            auth_version=row[3],
            fence=row[4],
            worker=worker,
            due=row[5],
        )
        if row
        else None
    )


def check_clock_authority(conn: Connection[Any], lease: ClockLease) -> bool:
    return check_worker_authority(conn, lease.owner, lease.run_id, lease.digest, lease.auth_version)


def check_worker_authority(
    conn: Connection[Any], owner: str, run_id: str, digest: str, auth_version: int
) -> bool:
    _app(conn)
    row = conn.execute(
        "SELECT role,scopes,auth_version,revoked_at FROM identity.user_grants "
        "WHERE subject_ref=%s FOR SHARE",
        (owner,),
    ).fetchone()
    if (
        row is None
        or row[0] not in {"strategy_editor", "operator"}
        or "workflows:run" not in row[1]
        or row[2:] != (auth_version, None)
    ):
        return False
    try:
        return check_import(conn, owner, run_id, writable=True) == digest
    except (KeyError, Conflict):
        return False


def consume_clock(conn: Connection[Any], lease: ClockLease, *, authorized: bool) -> ClockStatus:
    payload, state = _run(conn, lease.owner, lease.run_id, lease.digest)
    row = conn.execute(
        "SELECT status,auth_version,fence,lease_owner,next_due,lease_until "
        "FROM workflow.clock_schedules WHERE run_id=%s FOR UPDATE",
        (lease.run_id,),
    ).fetchone()
    now = db_now(conn)
    if (
        row is None
        or row[:5] != ("active", lease.auth_version, lease.fence, lease.worker, lease.due)
        or row[5] is None
        or row[5] <= now
        or lease.due > now
        or state.stopped
    ):
        raise ClockLeaseLost("clock lease stale")
    _pending_integrity(conn, state)
    reason = None
    result: EvaluationResult | None = None
    if not authorized:
        reason = "authority_changed"
    elif state.evaluation_seq >= 10000:
        reason = "evaluation_capacity"
    else:
        try:
            result = clock_transition(
                payload.graph,
                state,
                now,
                workflows={(g.workflow_id, g.workflow_version): g for g in payload.children},
            )
        except ValueError:
            reason = "clock_or_calendar_invalid"
    if reason is not None:
        if db_now(conn) >= row[5]:
            raise ClockLeaseLost("clock lease expired before commit")
        conn.execute(
            "UPDATE workflow.clock_schedules SET status='failed',next_due=NULL,"
            "lease_owner=NULL,lease_until=NULL,reason=%s,fence=fence+1 WHERE run_id=%s",
            (reason, lease.run_id),
        )
        return clock_status(conn, lease.owner, lease.run_id, lease.digest)
    assert result is not None
    event = Evaluation(
        event_id=CLOCK_PREFIX
        + canonical_sha256([lease.run_id, lease.due.isoformat(), state.evaluation_seq]),
        evaluation_at=now,
    )
    _persist_result(conn, state, event, result)
    if db_now(conn) >= row[5]:
        raise ClockLeaseLost("clock lease expired before commit")
    _reschedule_clock(conn, result.state, payload, tick=True)
    return clock_status(conn, lease.owner, lease.run_id, lease.digest)


def _reference(conn: Connection[Any], run_id: str, id_: str, value: dict[str, Any]) -> None:
    digest = canonical_sha256(value)
    conn.execute(
        "INSERT INTO workflow.observation_refs VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
        (run_id, id_, digest),
    )
    row = conn.execute(
        "SELECT content_hash FROM workflow.observation_refs WHERE run_id=%s AND observation_id=%s",
        (run_id, id_),
    ).fetchone()
    if row is None or row[0] != digest:
        raise Conflict("immutable observation ID reused with different data")


def _pending_integrity(conn: Connection[Any], state: RunState) -> None:
    rows = conn.execute(
        "SELECT node_id,generation,request FROM workflow.refresh_generations "
        "WHERE run_id=%s AND status='pending'",
        (state.run_id,),
    ).fetchall()
    expected = {
        node: (req.generation, req.model_dump(mode="json")) for node, req in state.pending.items()
    }
    if {row[0]: (row[1], row[2]) for row in rows} != expected:
        raise Conflict("refresh ledger integrity mismatch")


def _finish_refresh(
    conn: Connection[Any], before: RunState, result: EvaluationResult, event: Evaluation
) -> None:
    seq = result.state.evaluation_seq
    completed = {i.refresh_generation for i in result.new_intents}
    for node, req in before.pending.items():
        if node in result.state.pending and result.state.pending[node].generation == req.generation:
            continue
        status = "canceled"
        if req.generation in completed:
            status = "completed"
        elif event.evaluation_at >= req.deadline_at:
            status = "expired"
        elif (
            event.refresh
            and event.refresh.generation == req.generation
            and event.refresh.status == "failed"
        ):
            status = "failed"
        changed = conn.execute(
            "UPDATE workflow.refresh_generations SET status=%s,finished_seq=%s,reason=%s "
            "WHERE run_id=%s AND generation=%s AND status='pending'",
            (status, seq, result.nodes[node].reason, before.run_id, req.generation),
        )
        if changed.rowcount != 1:
            raise Conflict("refresh terminal transition mismatch")
    for req in result.refresh_requests:
        conn.execute(
            "INSERT INTO workflow.refresh_generations"
            "(run_id,generation,node_id,request,created_seq,status) "
            "VALUES (%s,%s,%s,%s,%s,'pending')",
            (before.run_id, req.generation, req.node_id, Jsonb(req.model_dump(mode="json")), seq),
        )
    _pending_integrity(conn, result.state)


def stage_fixture_refresh(
    conn: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    generation: str,
    status: Literal["completed", "failed"],
    event: Evaluation,
    *,
    auth_version: int | None = None,
) -> None:
    """Commit one immutable fixture snapshot before the independent evaluation transaction."""
    payload, state = _run(conn, owner, run_id, digest)
    require_fixture_lane(conn, run_id)
    if event.event_id.startswith(CLOCK_PREFIX):
        raise Conflict("reserved clock event namespace")
    if event.refresh is not None:
        raise Conflict("caller-supplied refresh acknowledgement")
    ack = RefreshAck(generation=generation, status=status)
    acknowledged = event.model_copy(update={"refresh": ack})
    raw = acknowledged.model_dump(mode="json")
    key = canonical_sha256(raw)
    old = conn.execute(
        "SELECT input_hash,input FROM workflow.refresh_snapshots WHERE run_id=%s AND generation=%s",
        (run_id, generation),
    ).fetchone()
    if old:
        if old != (key, raw):
            raise Conflict("refresh snapshot idempotency mismatch")
        return
    _inbox_guard(conn, run_id, event.event_id)
    if state.stopped or generation not in {req.generation for req in state.pending.values()}:
        raise Conflict("refresh generation is not pending")
    _check_wall_input(conn, state, payload.graph, event, auth_version)
    if state.evaluation_at is not None and event.evaluation_at <= state.evaluation_at:
        raise Conflict("refresh snapshot evaluation time must increase")
    _pending_integrity(conn, state)
    if conn.execute(
        "SELECT 1 FROM workflow.evaluations WHERE run_id=%s AND event_id=%s "
        "UNION ALL SELECT 1 FROM workflow.refresh_snapshots WHERE run_id=%s AND event_id=%s",
        (run_id, event.event_id, run_id, event.event_id),
    ).fetchone():
        raise Conflict("refresh event ID already reserved")
    conn.execute(
        "INSERT INTO workflow.refresh_snapshots(run_id,generation,event_id,input_hash,input) "
        "VALUES (%s,%s,%s,%s,%s)",
        (run_id, generation, event.event_id, key, Jsonb(raw)),
    )


def consume_fixture_refresh(
    conn: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    generation: str,
    *,
    auth_version: int | None = None,
) -> EvaluationResult:
    _run(conn, owner, run_id, digest)
    row = conn.execute(
        "SELECT event_id,input_hash,input FROM workflow.refresh_snapshots "
        "WHERE run_id=%s AND generation=%s",
        (run_id, generation),
    ).fetchone()
    if row is None:
        raise KeyError("refresh snapshot not found")
    event = Evaluation.model_validate(row[2])
    if (
        event.event_id != row[0]
        or canonical_sha256(event.model_dump(mode="json")) != row[1]
        or event.refresh is None
        or event.refresh.generation != generation
    ):
        raise Conflict("refresh snapshot integrity mismatch")
    return commit_evaluation(conn, owner, run_id, digest, event, auth_version=auth_version)


def _check_wall_input(
    conn: Connection[Any],
    state: RunState,
    graph: Graph,
    event: Evaluation,
    auth_version: int | None,
) -> None:
    row = conn.execute(
        "SELECT status,next_due,auth_version FROM workflow.clock_schedules WHERE run_id=%s",
        (state.run_id,),
    ).fetchone()
    if row is None:
        return
    now = db_now(conn)
    if row[0] != "active" or row[2] != auth_version or row[1] <= now:
        raise Conflict("wall clock inactive, authority changed, or tick due")
    if not now - timedelta(minutes=5) <= event.evaluation_at <= now:
        raise Conflict("evaluation time outside real-time window")
    # Reject backdated in-session inputs once the actual session has closed.
    at_session = bounds(
        event.evaluation_at.astimezone(NY).date(), graph.reset_policy.calendar_version
    )
    if at_session and at_session[0] <= event.evaluation_at < at_session[1] <= now:
        raise Conflict("evaluation belongs to closed session")


def commit_evaluation(
    conn: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    event: Evaluation,
    *,
    auth_version: int | None = None,
    inbox_lease: InboxLease | None = None,
) -> EvaluationResult:
    if not isinstance(event, Evaluation):
        raise Conflict("only fixture events may mutate fixture runs")
    payload, state = _run(conn, owner, run_id, digest)
    require_fixture_lane(conn, run_id)
    if event.event_id.startswith(CLOCK_PREFIX):
        raise Conflict("reserved clock event namespace")
    raw = event.model_dump(mode="json")
    key = canonical_sha256(raw)
    old = conn.execute(
        "SELECT input_hash,result FROM workflow.evaluations WHERE run_id=%s AND event_id=%s",
        (run_id, event.event_id),
    ).fetchone()
    if old:
        if old[0] != key:
            raise Conflict("event idempotency payload mismatch")
        replay = EvaluationResult.model_validate(old[1])
        for intent in replay.new_intents:
            if intent.activation_id is None:
                continue  # Legacy records have no separate activation payload hash.
            saved = conn.execute(
                "SELECT activation_id,action_ordinal,payload_hash,payload FROM workflow.intents "
                "WHERE run_id=%s AND intent_id=%s",
                (run_id, intent.intent_id),
            ).fetchone()
            payload_json = intent.model_dump(mode="json")
            if saved != (
                intent.activation_id,
                intent.action_ordinal,
                canonical_sha256(payload_json),
                payload_json,
            ):
                raise Conflict("activation intent replay integrity mismatch")
        return replay
    if state.stopped:
        raise Conflict("run stopped")
    if state.evaluation_seq >= 10000:
        raise Conflict("fixture run evaluation capacity reached")
    if inbox_lease is None:
        _inbox_guard(conn, run_id, event.event_id)
    else:
        if (
            inbox_lease.run_id,
            inbox_lease.event_id,
            inbox_lease.owner,
            inbox_lease.digest,
            inbox_lease.auth_version,
        ) != (run_id, event.event_id, owner, digest, auth_version):
            raise InboxLeaseLost("inbox delivery mismatch")
        require_inbox_lease(conn, inbox_lease)
    _check_wall_input(conn, state, payload.graph, event, auth_version)
    _pending_integrity(conn, state)
    staged = conn.execute(
        "SELECT generation,input_hash,input FROM workflow.refresh_snapshots "
        "WHERE run_id=%s AND event_id=%s",
        (run_id, event.event_id),
    ).fetchone()
    if event.refresh is not None:
        if staged != (event.refresh.generation, key, raw) or event.refresh.generation not in {
            req.generation for req in state.pending.values()
        }:
            raise Conflict("refresh requires an exact committed pending snapshot")
    elif staged is not None:
        raise Conflict("event ID reserved for refresh snapshot")
    for observation in event.observations:
        _reference(conn, run_id, observation.observation_id, observation.model_dump(mode="json"))
    for frame in event.groups:
        for sample in frame.samples:
            s = sample.model_dump(mode="json")
            _reference(
                conn,
                run_id,
                sample.observation_id,
                {
                    k: v
                    for k, v in s.items()
                    if k not in {"baseline", "baseline_id", "baseline_at", "baseline_available_at"}
                },
            )
            _reference(
                conn,
                run_id,
                sample.baseline_id,
                {
                    k: v
                    for k, v in s.items()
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
            )
    result = evaluate(
        payload.graph,
        state,
        event,
        {(g.group_id, g.version): g for g in payload.groups},
        {(g.workflow_id, g.workflow_version): g for g in payload.children},
    )
    _persist_result(conn, state, event, result)
    _check_wall_input(conn, state, payload.graph, event, auth_version)
    if result.state.stopped:
        _cancel_inbox(conn, run_id, inbox_lease.event_id if inbox_lease else None)
    _reschedule_clock(conn, result.state, payload)
    return result


def _persist_result(
    conn: Connection[Any], state: RunState, event: Evaluation, result: EvaluationResult
) -> None:
    run_id = state.run_id
    raw = event.model_dump(mode="json")
    key = canonical_sha256(raw)
    seq = result.state.evaluation_seq
    conn.execute(
        """INSERT INTO workflow.evaluations
      (run_id,event_id,evaluation_seq,input_hash,input,result) VALUES (%s,%s,%s,%s,%s,%s)""",
        (run_id, event.event_id, seq, key, Jsonb(raw), Jsonb(result.model_dump(mode="json"))),
    )
    for intent in result.new_intents:
        intent_payload = intent.model_dump(mode="json")
        conn.execute(
            "INSERT INTO workflow.intents"
            "(run_id,intent_id,node_id,evaluation_seq,payload,reset_epoch,"
            "activation_id,action_ordinal,payload_hash) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                run_id,
                intent.intent_id,
                intent.node_id,
                seq,
                Jsonb(intent_payload),
                intent.reset_epoch,
                intent.activation_id,
                intent.action_ordinal,
                canonical_sha256(intent_payload) if intent.activation_id else None,
            ),
        )
    _finish_refresh(conn, state, result, event)
    if result.state.stopped:
        conn.execute(
            "INSERT INTO workflow.stop_audit(run_id,reason) VALUES (%s,%s) ON CONFLICT DO NOTHING",
            (run_id, result.state.stop_reason),
        )
    conn.execute(
        "UPDATE workflow.runs SET state=%s,evaluation_seq=%s,stopped=%s WHERE run_id=%s",
        (Jsonb(result.state.model_dump(mode="json")), seq, result.state.stopped, run_id),
    )


def stop_run(
    conn: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    *,
    reason: Literal["operator", "interrupt"] = "operator",
) -> RunState:
    _, state = _run(conn, owner, run_id, digest)
    if state.stopped:
        return state
    _pending_integrity(conn, state)
    _cancel_inbox(conn, run_id)
    conn.execute(
        "UPDATE workflow.refresh_generations SET status='canceled',reason=%s "
        "WHERE run_id=%s AND status='pending'",
        (
            reason + "_stop",
            run_id,
        ),
    )
    conn.execute(
        """INSERT INTO workflow.committed_mixed_refresh_outcomes
           (run_id,generation,status,reason,ordinal)
           SELECT g.run_id,g.generation,'canceled',%s,NULL
           FROM workflow.committed_mixed_refresh g
           LEFT JOIN workflow.committed_mixed_refresh_outcomes o
             ON (o.run_id,o.generation)=(g.run_id,g.generation)
           WHERE g.run_id=%s AND o.generation IS NULL""",
        (
            reason + "_stop",
            run_id,
        ),
    )
    from autoaxe.infrastructure.workflow_mixed_actions import cancel

    cancel(conn, run_id, reason + "_stop")
    from autoaxe.infrastructure.workflow_ingress_refresh import cancel as cancel_ingress

    cancel_ingress(conn, run_id, reason + "_stop")
    from autoaxe.infrastructure.workflow_group_refresh import cancel as cancel_group

    cancel_group(conn, run_id, reason + "_stop")
    state = state.model_copy(update={"stopped": True, "stop_reason": reason, "pending": {}})
    conn.execute("INSERT INTO workflow.stop_audit(run_id,reason) VALUES (%s,%s)", (run_id, reason))
    conn.execute(
        "UPDATE workflow.runs SET state=%s,stopped=true WHERE run_id=%s",
        (Jsonb(state.model_dump(mode="json")), run_id),
    )
    conn.execute(
        "UPDATE workflow.clock_schedules SET status='stopped',next_due=NULL,"
        "lease_owner=NULL,lease_until=NULL,fence=fence+1,reason='run_stopped' WHERE run_id=%s",
        (run_id,),
    )
    return state


def evaluations(
    conn: Connection[Any], owner: str, run_id: str, digest: str, after: int, limit: int
) -> list[EvaluationResult]:
    _run(conn, owner, run_id, digest)
    rows = conn.execute(
        "SELECT result FROM workflow.evaluations WHERE run_id=%s AND evaluation_seq>%s "
        "ORDER BY evaluation_seq LIMIT %s",
        (run_id, after, limit),
    ).fetchall()
    return [EvaluationResult.model_validate(r[0]) for r in rows]

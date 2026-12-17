"""Explicit, owner-scoped reference lifecycle. Never delete immutable history."""

from typing import Any, Literal, NamedTuple

from psycopg import Connection

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.workflow_core import (
    Graph,
    Hash,
    LoopNode,
    RunState,
    WorkflowConditionNode,
    group_pins,
)
from autoaxe.infrastructure import workflow_store as store


class Reservation(Model):
    run_id: Id
    workflow_id: Id
    workflow_version: int
    status: Literal["reserved", "imported", "abandoned", "released"]
    created_at: Time
    imported_at: Time | None
    released_at: Time | None


class ReservationPage(Model):
    data: list[Reservation]
    next_cursor: str | None


class VersionStatus(Model):
    version: int
    approval_hash: Hash
    created_at: Time
    archived: bool
    latest: bool
    blocked: bool


class Reference(Model):
    workflow_id: Id
    workflow_version: int
    workflow_name: str
    node_id: Id
    kind: Literal["workflow", "group"]
    target_id: Id
    target_version: int
    active_pin: bool


class ReferenceView(Model):
    retirement_blocked: bool
    versions: list[VersionStatus]
    incoming: list[Reference]
    outgoing: list[Reference]
    truncated: bool
    draft_incoming: list["DraftReference"] = []


class DraftReference(Model):
    draft_id: Id
    revision: int
    workflow_id: Id
    workflow_name: str
    node_id: Id | None
    target_version: int


def _reservation(row: Any) -> Reservation:
    return Reservation(
        run_id=row[0],
        workflow_id=row[1],
        workflow_version=row[2],
        status=row[3],
        created_at=row[4],
        imported_at=row[5],
        released_at=row[6],
    )


_COLUMNS = (
    "r.run_id,r.workflow_id,r.workflow_version,COALESCE(x.disposition,r.status),"
    "r.created_at,r.imported_at,x.released_at"
)


class DetailImport(NamedTuple):
    digest: str
    workflow_id: str
    workflow_version: int
    reservation_status: Literal["imported", "released"]
    definition_archived: bool


def read_detail_import(conn: Connection[Any], owner: str, run_id: str) -> DetailImport:
    """Read one imported run's lifecycle facts without a registry or run lock."""
    store._app(conn)
    row = conn.execute(
        """SELECT r.payload_hash,r.workflow_id,r.workflow_version,x.disposition,
             EXISTS(SELECT 1 FROM control.workflow_version_archives a
                    WHERE (a.workflow_id,a.workflow_version)=(r.workflow_id,r.workflow_version))
           FROM control.run_imports r LEFT JOIN control.run_reference_releases x USING(run_id)
           WHERE r.run_id=%s AND r.owner_ref=%s AND r.status='imported'""",
        (run_id, owner),
    ).fetchone()
    if row is None:
        raise KeyError("imported run not found")
    if row[3] not in {None, "released"}:
        raise store.Conflict("imported run disposition mismatch")
    return DetailImport(
        str(row[0]), row[1], row[2], "released" if row[3] == "released" else "imported", row[4]
    )


def get_reservation(conn: Connection[Any], owner: str, run_id: str) -> Reservation:
    store._app(conn)
    row = conn.execute(
        "SELECT " + _COLUMNS + " FROM control.run_imports r "
        "LEFT JOIN control.run_reference_releases x USING(run_id) "
        "WHERE r.owner_ref=%s AND r.run_id=%s",
        (owner, run_id),
    ).fetchone()
    if row is None:
        raise KeyError("reservation not found")
    return _reservation(row)


def list_reservations(
    conn: Connection[Any],
    owner: str,
    after: str,
    limit: int,
    *,
    blocking_workflow_id: str | None = None,
) -> ReservationPage:
    store._app(conn)
    # Only direct, unreleased owner pins. Indirect/draft blockers stay in the reference view.
    scoped = (
        " AND r.workflow_id=%s AND x.run_id IS NULL"
        " AND EXISTS (SELECT 1 FROM control.workflows w WHERE w.workflow_id=r.workflow_id"
        " AND w.owner_ref=r.owner_ref AND w.retired_at IS NULL)"
        if blocking_workflow_id is not None
        else ""
    )
    params = (
        (owner, after, blocking_workflow_id, limit + 1)
        if blocking_workflow_id is not None
        else (owner, after, limit + 1)
    )
    rows = conn.execute(
        "SELECT " + _COLUMNS + " FROM control.run_imports r "
        "LEFT JOIN control.run_reference_releases x USING(run_id) "
        "WHERE r.owner_ref=%s AND r.run_id>%s" + scoped + " ORDER BY r.run_id LIMIT %s",
        params,
    ).fetchall()
    data = [_reservation(r) for r in rows[:limit]]
    return ReservationPage(data=data, next_cursor=data[-1].run_id if len(rows) > limit else None)


def lock_reservation(
    conn: Connection[Any], owner: str, run_id: str
) -> tuple[Reservation, store.Imported]:
    """Same lock order as reserve_run. Hold until the mode transaction commits."""
    store._app(conn)
    store._workflow_registry_lock(conn)
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("dry-run:" + run_id,))
    reservation = get_reservation(conn, owner, run_id)
    row = conn.execute(
        "SELECT payload,payload_hash FROM control.run_imports "
        "WHERE run_id=%s AND owner_ref=%s FOR UPDATE",
        (run_id, owner),
    ).fetchone()
    assert row is not None
    payload = store.Imported.model_validate(row[0])
    if canonical_sha256(payload.model_dump(mode="json")) != row[1] or (
        payload.graph.workflow_id,
        payload.graph.workflow_version,
    ) != (reservation.workflow_id, reservation.workflow_version):
        raise store.Conflict("reservation integrity mismatch")
    store.verify_imported(payload)
    return reservation, payload


def recover_locked(
    mode: Connection[Any], owner: str, reservation: Reservation, payload: store.Imported
) -> RunState:
    if reservation.status not in {"reserved", "imported"}:
        raise store.Conflict("run reservation terminal")
    if reservation.status == "imported":
        # An acknowledged missing mode row is not a new run.
        return store.read_run(
            mode, owner, reservation.run_id, canonical_sha256(payload.model_dump(mode="json"))
        )
    return store.import_run(mode, owner, reservation.run_id, payload)


def release_locked(
    app: Connection[Any],
    mode: Connection[Any],
    owner: str,
    reservation: Reservation,
    payload: store.Imported,
) -> Reservation:
    """Call only under lock_reservation; preserve reservation tombstone forever."""
    store._dry(mode)
    if reservation.status in {"abandoned", "released"}:
        return reservation
    run_id = reservation.run_id
    row = mode.execute(
        "SELECT 1 FROM workflow.runs WHERE run_id=%s FOR UPDATE", (run_id,)
    ).fetchone()
    if row is None:
        if reservation.status != "reserved":
            raise store.Conflict("acknowledged mode run missing")
        disposition = "abandoned"
    else:
        digest = canonical_sha256(payload.model_dump(mode="json"))
        state = store.read_run(mode, owner, run_id, digest)
        if reservation.status != "imported":
            raise store.Conflict("recover reservation before release")
        audit = mode.execute(
            "SELECT reason FROM workflow.stop_audit WHERE run_id=%s", (run_id,)
        ).fetchone()
        if (
            not state.stopped
            or state.pending
            or not state.stop_reason
            or audit != (state.stop_reason,)
        ):
            raise store.Conflict("run must be durably stopped")
        if mode.execute(
            """SELECT 1 FROM workflow.event_inbox WHERE run_id=%s AND status IN ('queued','leased')
            UNION ALL SELECT 1 FROM workflow.refresh_generations
              WHERE run_id=%s AND status='pending'
            UNION ALL SELECT 1 FROM workflow.clock_schedules WHERE run_id=%s
              AND (status='active' OR lease_owner IS NOT NULL)
            UNION ALL SELECT 1 FROM workflow.market_captures WHERE run_id=%s
              AND status IN ('queued','leased') LIMIT 1""",
            (run_id, run_id, run_id, run_id),
        ).fetchone():
            raise store.Conflict("run still has open work")
        disposition = "released"
    app.execute(
        "INSERT INTO control.run_reference_releases(run_id,disposition) VALUES (%s,%s)",
        (run_id, disposition),
    )
    return get_reservation(app, owner, run_id)


def reference_view(conn: Connection[Any], owner: str, workflow_id: str) -> ReferenceView:
    store._app(conn)
    # Keep all version / incoming / outgoing reads in the same registry lock
    # domain. The view is bounded; it is not authority to bypass archive checks.
    store._workflow_registry_lock(conn)
    store.get_definition(conn, owner, "workflow", workflow_id, allow_retired=True)
    rows = conn.execute(
        """SELECT v.version,v.checksum,v.created_at,
            (w.retired_at IS NOT NULL OR a.workflow_id IS NOT NULL),v.version=w.latest_version
          FROM control.workflow_versions v JOIN control.workflows w USING(workflow_id)
          LEFT JOIN control.workflow_version_archives a
            ON (a.workflow_id,a.workflow_version)=(v.workflow_id,v.version)
          WHERE v.workflow_id=%s AND w.owner_ref=%s ORDER BY v.version DESC LIMIT 101""",
        (workflow_id, owner),
    ).fetchall()
    versions = [
        VersionStatus(
            version=r[0],
            approval_hash=r[1],
            created_at=r[2],
            archived=r[3],
            latest=r[4],
            blocked=store.workflow_blocked(conn, workflow_id, r[0]),
        )
        for r in rows[:100]
    ]
    definitions = conn.execute(
        """SELECT DISTINCT v.workflow_id,v.version,
              (w.retired_at IS NULL AND a.workflow_id IS NULL)
          FROM control.workflow_versions v JOIN control.workflows w USING(workflow_id)
          LEFT JOIN control.workflow_version_archives a
            ON (a.workflow_id,a.workflow_version)=(v.workflow_id,v.version)
          WHERE w.owner_ref=%s AND (v.workflow_id=%s OR EXISTS (
            SELECT 1 FROM control.workflow_references r WHERE r.workflow_id=v.workflow_id
              AND r.workflow_version=v.version AND r.child_id=%s))
          ORDER BY v.workflow_id,v.version LIMIT 201""",
        (owner, workflow_id, workflow_id),
    ).fetchall()
    incoming = []
    outgoing = []
    for id_, version, active in definitions[:200]:
        graph = store.get_definition(conn, owner, "workflow", id_, version, allow_retired=True)
        assert isinstance(graph, Graph)
        for node in graph.nodes:
            common = dict(
                workflow_id=id_,
                workflow_version=version,
                workflow_name=graph.name,
                node_id=node.node_id,
                active_pin=active,
            )
            if isinstance(node, (WorkflowConditionNode, LoopNode)):
                ref = Reference(
                    **common,
                    kind="workflow",
                    target_id=node.config.workflow_id,
                    target_version=node.config.workflow_version,
                )
                if id_ == workflow_id:
                    outgoing.append(ref)
                elif node.config.workflow_id == workflow_id:
                    incoming.append(ref)
            if id_ == workflow_id:
                for pin in group_pins(node):
                    outgoing.append(
                        Reference(
                            **common,
                            kind="group",
                            target_id=pin.group_id,
                            target_version=pin.group_version,
                        )
                    )
    drafts = conn.execute(
        """SELECT d.draft_id,r.revision,r.workflow_id,r.definition->>'name',
                  c.node_id,c.child_version
           FROM control.workflow_drafts d JOIN control.workflow_draft_revisions r
             ON (r.owner_ref,r.draft_id,r.revision)=(d.owner_ref,d.draft_id,d.latest_revision)
           JOIN control.workflow_draft_child_refs c
             ON (c.owner_ref,c.draft_id,c.revision)=(r.owner_ref,r.draft_id,r.revision)
           WHERE d.owner_ref=%s AND d.closed_at IS NULL AND c.child_id=%s
           UNION ALL
           SELECT d.draft_id,r.revision,r.workflow_id,r.definition->>'name',NULL,r.base_version
           FROM control.workflow_drafts d JOIN control.workflow_draft_revisions r
             ON (r.owner_ref,r.draft_id,r.revision)=(d.owner_ref,d.draft_id,d.latest_revision)
           WHERE d.owner_ref=%s AND d.closed_at IS NULL AND r.workflow_id=%s AND r.base_version>0
           ORDER BY 1,2,5 LIMIT 501""",
        (owner, workflow_id, owner, workflow_id),
    ).fetchall()
    return ReferenceView(
        # Reuse the full retirement predicate, not the bounded display lists.
        retirement_blocked=store.workflow_blocked(conn, workflow_id),
        versions=versions,
        incoming=incoming[:500],
        outgoing=outgoing[:500],
        draft_incoming=[
            DraftReference(
                draft_id=r[0],
                revision=r[1],
                workflow_id=r[2],
                workflow_name=r[3],
                node_id=r[4],
                target_version=r[5],
            )
            for r in drafts[:500]
        ],
        truncated=len(rows) > 100
        or len(definitions) > 200
        or len(incoming) > 500
        or len(outgoing) > 500
        or len(drafts) > 500,
    )

"""Owner-scoped server drafts. Registration is not deployment or approval."""

from typing import Any, Literal, cast

from psycopg import Connection
from psycopg.types.json import Jsonb

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, StockGroup, Time
from autoaxe.domain.workflow_core import (
    Graph,
    GroupMemberNode,
    Hash,
    LoopNode,
    WorkflowConditionNode,
    group_pins,
)
from autoaxe.infrastructure import workflow_store as store


class DraftRecord(Model):
    draft_id: Id
    revision: int
    base_version: int
    definition: Graph
    content_hash: Hash
    approval_hash: Hash
    created_at: Time
    status: Literal["draft", "closed"]
    execution_allowed: Literal[False] = False


class DraftPage(Model):
    data: list[DraftRecord]
    next_cursor: str | None


def get(conn: Connection[Any], owner: str, draft_id: str) -> DraftRecord:
    store._app(conn)
    row = conn.execute(
        """SELECT d.latest_revision,r.base_version,r.definition,r.content_hash,r.approval_hash,
                   r.created_at,d.closed_at,r.workflow_id
           FROM control.workflow_drafts d JOIN control.workflow_draft_revisions r
             ON (r.owner_ref,r.draft_id,r.revision)=(d.owner_ref,d.draft_id,d.latest_revision)
           WHERE d.owner_ref=%s AND d.draft_id=%s""",
        (owner, draft_id),
    ).fetchone()
    if row is None:
        raise KeyError("draft not found")
    graph = Graph.model_validate(row[2])
    if (
        canonical_sha256(graph.model_dump(mode="json")) != row[3]
        or graph.approval_hash() != row[4]
        or graph.workflow_id != row[7]
        or graph.workflow_version != row[1] + 1
    ):
        raise store.Conflict("draft integrity mismatch")
    return DraftRecord(
        draft_id=draft_id,
        revision=row[0],
        base_version=row[1],
        definition=graph,
        content_hash=row[3],
        approval_hash=row[4],
        created_at=row[5],
        status="closed" if row[6] else "draft",
    )


def list_drafts(conn: Connection[Any], owner: str, after: str, limit: int) -> DraftPage:
    store._app(conn)
    ids = conn.execute(
        "SELECT draft_id FROM control.workflow_drafts WHERE owner_ref=%s "
        "AND closed_at IS NULL AND draft_id>%s ORDER BY draft_id LIMIT %s",
        (owner, after, limit + 1),
    ).fetchall()
    data = [get(conn, owner, r[0]) for r in ids[:limit]]
    return DraftPage(data=data, next_cursor=data[-1].draft_id if len(ids) > limit else None)


def save(
    conn: Connection[Any],
    owner: str,
    draft_id: str,
    expected: int,
    base_version: int,
    definition: Graph,
) -> DraftRecord:
    store._app(conn)
    if not 0 <= expected < 1000 or not 0 <= base_version < 9007199254740991:
        raise store.Conflict("draft revision or base limit")
    graph = Graph.model_validate(definition.model_dump(mode="json"))
    if graph.workflow_version != base_version + 1:
        raise store.Conflict("draft target version must follow base")
    store._workflow_registry_lock(conn)
    row = conn.execute(
        "SELECT latest_revision,closed_at FROM control.workflow_drafts "
        "WHERE owner_ref=%s AND draft_id=%s FOR UPDATE",
        (owner, draft_id),
    ).fetchone()
    revision = expected + 1
    digest = canonical_sha256(graph.model_dump(mode="json"))
    if row is not None:
        if row[1] is not None:
            raise store.Conflict("draft closed")
        prior = get(conn, owner, draft_id)
        if prior.definition.workflow_id != graph.workflow_id or prior.base_version != base_version:
            raise store.Conflict("draft identity or base changed")
        if row[0] == revision and prior.content_hash == digest:
            return prior
    if (row[0] if row else 0) != expected:
        raise store.Conflict("draft revision changed")
    target = conn.execute(
        "SELECT owner_ref,latest_version,retired_at FROM control.workflows WHERE workflow_id=%s",
        (graph.workflow_id,),
    ).fetchone()
    if base_version:
        if target is None or target[0] != owner or target[2] is not None:
            raise store.Conflict("draft base unavailable")
        store.get_definition(conn, owner, "workflow", graph.workflow_id, base_version)
    elif target is not None:
        raise store.Conflict("new draft workflow ID already exists")
    store._children(conn, owner, graph)
    pins = [(n.node_id, p) for n in graph.nodes for p in group_pins(n)]
    for gid in sorted({p.group_id for _, p in pins}):
        store._lock(conn, "group", gid)
    groups = {}
    for _, pin in pins:
        key = (pin.group_id, pin.group_version)
        if key not in groups:
            groups[key] = cast(StockGroup, store.get_definition(conn, owner, "group", *key))
        if groups[key].checksum() != pin.group_checksum:
            raise store.Conflict("draft group checksum mismatch")
    for n in graph.nodes:
        if isinstance(n, GroupMemberNode) and n.config.aggregation == "N_OF_M":
            if n.config.minimum > len(groups[(n.config.group_id, n.config.group_version)].members):
                raise store.Conflict("draft group minimum exceeds members")
    if row is None:
        count = conn.execute(
            "SELECT count(*) FROM control.workflow_drafts WHERE owner_ref=%s AND closed_at IS NULL",
            (owner,),
        ).fetchone()
        assert count is not None
        if count[0] >= 100:
            raise store.Conflict("active draft capacity")
        conn.execute(
            "INSERT INTO control.workflow_drafts(owner_ref,draft_id,latest_revision) "
            "VALUES (%s,%s,%s)",
            (owner, draft_id, revision),
        )
    else:
        conn.execute(
            "UPDATE control.workflow_drafts SET latest_revision=%s "
            "WHERE owner_ref=%s AND draft_id=%s",
            (revision, owner, draft_id),
        )
    conn.execute(
        """INSERT INTO control.workflow_draft_revisions
          (owner_ref,draft_id,revision,workflow_id,base_version,definition,content_hash,approval_hash)
          VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            owner,
            draft_id,
            revision,
            graph.workflow_id,
            base_version,
            Jsonb(graph.model_dump(mode="json")),
            digest,
            graph.approval_hash(),
        ),
    )
    for node_id, gid, gv in sorted({(node_id, p.group_id, p.group_version) for node_id, p in pins}):
        conn.execute(
            "INSERT INTO control.workflow_draft_group_refs VALUES (%s,%s,%s,%s,%s,%s)",
            (owner, draft_id, revision, node_id, gid, gv),
        )
    for n in graph.nodes:
        if isinstance(n, (WorkflowConditionNode, LoopNode)):
            conn.execute(
                "INSERT INTO control.workflow_draft_child_refs VALUES (%s,%s,%s,%s,%s,%s)",
                (
                    owner,
                    draft_id,
                    revision,
                    n.node_id,
                    n.config.workflow_id,
                    n.config.workflow_version,
                ),
            )
    return get(conn, owner, draft_id)


def close(conn: Connection[Any], owner: str, draft_id: str, expected: int) -> None:
    store._app(conn)
    store._workflow_registry_lock(conn)
    prior = get(conn, owner, draft_id)
    if prior.revision != expected:
        raise store.Conflict("draft revision changed")
    if prior.status == "draft":
        conn.execute(
            "UPDATE control.workflow_drafts SET closed_at=clock_timestamp() "
            "WHERE owner_ref=%s AND draft_id=%s",
            (owner, draft_id),
        )

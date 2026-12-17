"""Owner-scoped, deduplicated top-level fixture run overview."""

from typing import Any, Literal

from psycopg import Connection

from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.infrastructure import workflow_store as store


class RunSummary(Model):
    run_id: Id
    workflow_id: Id
    workflow_version: int
    name: str
    status: Literal[
        "RUNNING",
        "MONITORING",
        "WAITING",
        "CLOCK_PENDING",
        "QUEUED",
        "MANUAL",
        "STOPPED",
        "ERROR",
        "COMMITTED",
        "COMMITTED_BLOCKED",
    ]
    evaluation_seq: int
    evaluation_at: Time | None
    reset_epoch: int
    pending_count: int
    intent_count: int
    next_due: Time | None


class RunOverview(Model):
    mode: Literal["DRY_RUN"] = "DRY_RUN"
    as_of: Time
    active_definitions: int
    active_runs: int
    clock_pool_healthy: bool
    inbox_pool_healthy: bool
    data: list[RunSummary]
    next_cursor: str | None


def overview(
    app: Connection[Any],
    dry: Connection[Any],
    owner: str,
    auth_version: int,
    after: str,
    limit: int,
    *,
    active_only: bool = False,
) -> RunOverview:
    store._app(app)
    store._dry(dry)
    # Control acknowledgement is a necessary condition. A mode-local import
    # that has not been acknowledged cannot appear in the monitor.
    imports = app.execute(
        "SELECT run_id,payload_hash FROM control.run_imports "
        "WHERE owner_ref=%s AND status='imported' ORDER BY run_id LIMIT 10001",
        (owner,),
    ).fetchall()
    if len(imports) > 10000:
        raise store.Conflict("monitor capacity reached")
    # One mode-local statement snapshot for both the count and page.
    row = dry.execute(
        """WITH pool AS (
          SELECT COALESCE(bool_or(kind='clock' AND healthy_until>statement_timestamp()),false)
                   AS clock_ok,
                 COALESCE(bool_or(kind='inbox' AND healthy_until>statement_timestamp()),false)
                   AS inbox_ok
          FROM workflow.worker_pool
        ), eligible AS (
          SELECT r.run_id,r.workflow_id,r.workflow_version,r.definition->'graph'->>'name' AS name,
           r.evaluation_seq,(r.state->>'evaluation_at')::timestamptz AS evaluation_at,
           COALESCE((r.state->>'reset_epoch')::bigint,0) AS reset_epoch,
           (SELECT count(*) FROM jsonb_object_keys(r.state->'pending')) AS pending_count,
           COALESCE(jsonb_array_length(r.state->'emitted'),0) AS intent_count,c.next_due,
           CASE
             WHEN r.stopped THEN 'STOPPED'
             WHEN m.status='blocked' OR m.auth_version<>%s THEN 'COMMITTED_BLOCKED'
             WHEN m.status='active' THEN 'COMMITTED'
             WHEN g.auth_version<>%s OR w.auth_version<>%s THEN 'COMMITTED_BLOCKED'
             WHEN g.auth_version IS NOT NULL THEN 'COMMITTED'
             WHEN x.auth_version<>%s THEN 'COMMITTED_BLOCKED'
             WHEN x.auth_version IS NOT NULL THEN 'COMMITTED'
             WHEN c.status='failed' OR c.auth_version<>%s THEN 'ERROR'
             WHEN EXISTS (SELECT 1 FROM workflow.event_inbox i WHERE i.run_id=r.run_id
                          AND i.status='leased' AND i.auth_version=%s
                          AND i.lease_until>statement_timestamp()) THEN 'RUNNING'
             WHEN c.status='active' AND c.last_tick IS NOT NULL AND pool.clock_ok
               AND c.next_due>=statement_timestamp()-interval '30 seconds'
               THEN CASE WHEN r.state->'pending' <> '{}'::jsonb THEN 'WAITING' ELSE 'MONITORING' END
             WHEN c.status='active' THEN 'CLOCK_PENDING'
             WHEN EXISTS (SELECT 1 FROM workflow.event_inbox i WHERE i.run_id=r.run_id
                          AND i.status IN ('queued','leased') AND i.auth_version=%s) THEN 'QUEUED'
             WHEN EXISTS (SELECT 1 FROM workflow.event_inbox i WHERE i.run_id=r.run_id
                          AND i.status IN ('queued','leased')) THEN 'ERROR'
             ELSE 'MANUAL'
           END AS status
          FROM workflow.runs r
          JOIN unnest(%s::text[],%s::text[]) AS a(run_id,payload_hash)
            ON r.run_id=a.run_id AND r.payload_hash=a.payload_hash
          CROSS JOIN pool LEFT JOIN workflow.clock_schedules c ON c.run_id=r.run_id
          LEFT JOIN workflow.market_ingress_runs m ON m.run_id=r.run_id
          LEFT JOIN LATERAL (
            SELECT auth_version FROM workflow.committed_group_history
            WHERE run_id=r.run_id ORDER BY ordinal DESC LIMIT 1
          ) g ON true
          LEFT JOIN workflow.committed_group_workers w ON w.run_id=r.run_id
          LEFT JOIN LATERAL (
            SELECT auth_version FROM workflow.committed_mixed_history
            WHERE run_id=r.run_id ORDER BY ordinal DESC LIMIT 1
          ) x ON true
          WHERE r.owner_ref=%s
        ), active AS (
          SELECT run_id,workflow_id FROM eligible WHERE status IN ('RUNNING','MONITORING','WAITING')
        ), page AS (
          SELECT * FROM eligible
          WHERE run_id>%s AND (NOT %s OR run_id IN (SELECT run_id FROM active))
          ORDER BY run_id LIMIT %s
        )
        SELECT statement_timestamp(),
          (SELECT count(DISTINCT workflow_id) FROM active),
          (SELECT count(*) FROM active),
          pool.clock_ok,pool.inbox_ok,
          COALESCE((SELECT jsonb_agg(to_jsonb(page) ORDER BY run_id) FROM page),'[]'::jsonb)
        FROM pool""",
        (
            auth_version,
            auth_version,
            auth_version,
            auth_version,
            auth_version,
            auth_version,
            auth_version,
            [r[0] for r in imports],
            [r[1] for r in imports],
            owner,
            after,
            active_only,
            limit + 1,
        ),
    ).fetchone()
    assert row is not None
    data = [RunSummary.model_validate(r) for r in row[5][:limit]]
    return RunOverview(
        as_of=row[0],
        active_definitions=row[1],
        active_runs=row[2],
        clock_pool_healthy=row[3],
        inbox_pool_healthy=row[4],
        data=data,
        next_cursor=data[-1].run_id if len(row[5]) > limit else None,
    )

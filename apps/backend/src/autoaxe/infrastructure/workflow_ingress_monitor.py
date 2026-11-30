"""Read-only historical committed projection and bounded poll evidence."""

from datetime import datetime
from typing import Any, Literal

from psycopg import Connection
from pydantic import Field

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.workflow_core import Hash, NodeResult
from autoaxe.infrastructure import workflow_ingress_readiness as readiness
from autoaxe.infrastructure import workflow_refresh_monitor
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.workflow_ingress_evaluation import Frame

PollKind = readiness.PollKind
RECENT_SECONDS = readiness.RECENT_SECONDS


class PollView(Model):
    kind: PollKind
    checked_at: Time | None
    result: str | None
    recent: bool


class SeriesProgress(Model):
    series_id: Id
    baseline_version: int
    received_version: int
    evaluated_version: int
    source_head_at_poll: int | None
    pending_evaluation: int
    pending_ingress_at_poll: int | None
    last_frame_reason: str | None


class HistoricalProjection(Model):
    execution_allowed: Literal[False]
    reset_epoch: int
    source_quality_ok: bool
    nodes: dict[str, NodeResult]


class CommittedMonitor(Model):
    execution_allowed: Literal[False] = False
    status: Literal["active", "blocked", "stopped", "authority_changed"]
    reason: str | None
    ordinal: int
    frame_kind: Literal["market", "clock"] | None
    evaluated_at: Time | None
    frame_hash: Hash | None = None
    approval_hash: Hash | None = None
    historical: HistoricalProjection | None
    polls: tuple[PollView, ...]
    series: tuple[SeriesProgress, ...]
    poll_recent_seconds: int = Field(default=RECENT_SECONDS)
    refresh: workflow_refresh_monitor.RefreshView | None = None


def record_poll(
    mode: Connection[Any], market: Connection[Any], run_id: str, kind: PollKind, result: str
) -> None:
    """Called under the same run lock and mode transaction as the successful poll."""
    if (
        result
        not in {
            "idle",
            "received",
            "evaluated",
            "waiting_ingress",
            "clocked",
            "waiting_checkpoint",
            "checkpointed",
        }
        | readiness.WAITING
    ):
        return
    heads = {}
    if kind == "ingress":
        for (sid,) in mode.execute(
            "SELECT series_id FROM workflow.market_ingress_series WHERE run_id=%s", (run_id,)
        ).fetchall():
            row = market.execute(
                "SELECT version FROM market.series_versions WHERE series_id=%s", (sid,)
            ).fetchone()
            heads[sid] = row[0] if row else 0
    readiness.record(mode, run_id, kind, result, heads)


def read(
    mode: Connection[Any], payload: store.Imported, run_id: str, auth_version: int, now: datetime
) -> CommittedMonitor | None:
    """Caller already owns the run lock and verified owner/import/session scopes."""
    config = mode.execute(
        "SELECT status,reason,auth_version FROM workflow.market_ingress_runs WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    if config is None:
        return None
    status, reason, enrolled_auth = config
    if enrolled_auth != auth_version:
        return CommittedMonitor(
            status="authority_changed",
            reason="grant_version_changed",
            ordinal=0,
            frame_kind=None,
            evaluated_at=None,
            historical=None,
            polls=(),
            series=(),
        )
    row = mode.execute(
        """SELECT ordinal,as_of,frame,frame_hash,projection
           FROM workflow.market_ingress_evaluations
           WHERE run_id=%s ORDER BY ordinal DESC LIMIT 1""",
        (run_id,),
    ).fetchone()
    frame = None
    historical = None
    if row:
        frame = Frame.model_validate(row[2])
        historical = HistoricalProjection.model_validate(row[4])
        if (
            frame.run_id != run_id
            or frame.ordinal != row[0]
            or frame.as_of != row[1]
            or frame.approval_hash != payload.graph.approval_hash()
            or canonical_sha256(row[2]) != row[3]
            or frame.as_of > now
            or set(historical.nodes) != {n.node_id for n in payload.graph.nodes}
            or any(n.value is not None for n in historical.nodes.values())
        ):
            raise store.Conflict("committed monitor frame integrity")
    polls = {
        r[0]: r[1:]
        for r in mode.execute(
            "SELECT kind,checked_at,result,source_heads "
            "FROM workflow.market_ingress_polls WHERE run_id=%s",
            (run_id,),
        ).fetchall()
    }
    views = []
    for kind in ("ingress", "event", "clock"):
        poll = polls.get(kind)
        views.append(
            PollView(
                kind=kind,
                checked_at=poll[0] if poll else None,
                result=poll[1] if poll else None,
                recent=bool(
                    poll
                    and status == "active"
                    and 0 <= (now - poll[0]).total_seconds() <= RECENT_SECONDS
                ),
            )
        )
    heads = polls["ingress"][2] if "ingress" in polls else {}
    progress = []
    for sid, baseline, received in mode.execute(
        "SELECT series_id,baseline_version,last_version FROM workflow.market_ingress_series "
        "WHERE run_id=%s ORDER BY series_id",
        (run_id,),
    ).fetchall():
        point = frame.points.get(sid) if frame else None
        if frame and point is None:
            raise store.Conflict("committed monitor dependency mismatch")
        evaluated = point.version if point else baseline
        head = heads.get(sid)
        if not baseline <= evaluated <= received:
            raise store.Conflict("committed monitor cursor integrity")
        progress.append(
            SeriesProgress(
                series_id=sid,
                baseline_version=baseline,
                received_version=received,
                evaluated_version=evaluated,
                source_head_at_poll=head,
                pending_evaluation=received - evaluated,
                pending_ingress_at_poll=head - received
                if head is not None and head >= received
                else None,
                last_frame_reason=point.reason if point else None,
            )
        )
    if frame and set(frame.points) != {p.series_id for p in progress}:
        raise store.Conflict("committed monitor dependency mismatch")
    return CommittedMonitor(
        status=status,
        reason=reason,
        ordinal=frame.ordinal if frame else 0,
        frame_kind=("clock" if frame.kind else "market") if frame else None,
        evaluated_at=frame.as_of if frame else None,
        frame_hash=row[3] if row else None,
        approval_hash=frame.approval_hash if frame else None,
        historical=historical,
        polls=tuple(views),
        series=tuple(progress),
        refresh=workflow_refresh_monitor.read(
            mode, "ingress", run_id, frame.ordinal if frame else 0, now
        ),
    )

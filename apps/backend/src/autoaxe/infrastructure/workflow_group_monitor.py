"""Bounded metadata-only group monitor; detailed truth requires original replay."""

from datetime import datetime
from typing import Any, Literal

from psycopg import Connection

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.workflow_core import Hash, RunState
from autoaxe.infrastructure import workflow_group_readiness as readiness
from autoaxe.infrastructure import workflow_group_refresh as refresh
from autoaxe.infrastructure import workflow_group_sequence as sequence
from autoaxe.infrastructure import workflow_refresh_monitor
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.workflow_ingress_readiness import RECENT_SECONDS


class GroupPoll(Model):
    kind: Literal["clock", "event"]
    checked_at: Time | None
    result: str | None
    recent: bool


class GroupMonitor(Model):
    execution_allowed: Literal[False] = False
    status: Literal["manual", "managed", "waiting_clock_poll", "stopped", "authority_changed"]
    ordinal: int = 0
    evaluated_at: Time | None = None
    request_id: Id | None = None
    frame_hash: Hash | None = None
    frame_kind: Literal["ready", "unknown", "clock"] | None = None
    checkpoint_ordinal: int = 0
    polls: tuple[GroupPoll, ...] = ()
    poll_recent_seconds: int = RECENT_SECONDS
    refresh: workflow_refresh_monitor.RefreshView | None = None


def exists(mode: Connection[Any], run_id: str) -> bool:
    return (
        mode.execute(
            "SELECT 1 FROM workflow.committed_group_history WHERE run_id=%s LIMIT 1", (run_id,)
        ).fetchone()
        is not None
    )


def read(
    mode: Connection[Any],
    payload: store.Imported,
    state: RunState,
    auth_version: int,
    now: datetime,
) -> GroupMonitor | None:
    run_id = state.run_id
    row = mode.execute(
        "SELECT ordinal,request_id,auth_version,as_of,frame,frame_hash,result_hash "
        "FROM workflow.committed_group_history WHERE run_id=%s ORDER BY ordinal DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    if row is None:
        return None
    managed = mode.execute(
        "SELECT auth_version,policy_hash FROM workflow.committed_group_workers WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    if row[2] != auth_version or (managed is not None and managed[0] != auth_version):
        return GroupMonitor(status="authority_changed")
    frame = sequence.checked_frame(row, run_id, auth_version)
    refresh.verify_outcome(mode, frame)
    group = sequence.definition(payload)
    sequence.check_policy(payload, group, frame.policy)
    if (
        frame.approval_hash != payload.graph.approval_hash()
        or frame.group_checksum != group.checksum()
        or frame.policy.as_of > now
        or (managed is not None and managed[1] != frame.policy.checksum())
    ):
        raise store.Conflict("group monitor frame binding")
    anchor = sequence.read_anchor(mode, run_id, frame.ordinal)
    polls = {
        r[0]: r[1:]
        for r in mode.execute(
            "SELECT kind,checked_at,result,continuity_since "
            "FROM workflow.committed_group_polls WHERE run_id=%s",
            (run_id,),
        ).fetchall()
    }
    views = []
    for kind in ("clock", "event"):
        poll = polls.get(kind)
        views.append(
            GroupPoll(
                kind=kind,
                checked_at=poll[0] if poll else None,
                result=poll[1] if poll else None,
                recent=bool(
                    poll
                    and not state.stopped
                    and managed is not None
                    and poll[1] in ("idle", "clocked", "evaluated")
                    and poll[2] is not None
                    and poll[2] <= poll[0] <= now
                    and (now - poll[0]).total_seconds() <= RECENT_SECONDS
                ),
            )
        )
    status: Literal["manual", "managed", "waiting_clock_poll", "stopped", "authority_changed"]
    if state.stopped:
        status = "stopped"
    elif managed is None:
        status = "manual"
    elif readiness.clock_recent(mode, run_id, now):
        status = "managed"
    else:
        status = "waiting_clock_poll"
    return GroupMonitor(
        status=status,
        ordinal=frame.ordinal,
        request_id=frame.request_id,
        evaluated_at=frame.policy.as_of,
        frame_hash=canonical_sha256(row[4]),
        frame_kind=frame.reason,
        checkpoint_ordinal=anchor[0].ordinal if anchor else 0,
        polls=tuple(views),
        refresh=workflow_refresh_monitor.read(mode, "group", run_id, frame.ordinal, now),
    )

"""Metadata-only mixed monitor; original condition results require explicit replay."""

from datetime import datetime
from typing import Any

from psycopg import Connection

from autoaxe.domain.workflow_core import RunState
from autoaxe.infrastructure import workflow_mixed_preview as mixed
from autoaxe.infrastructure import workflow_mixed_readiness as readiness
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_refresh_monitor
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.workflow_group_monitor import GroupMonitor, GroupPoll
from autoaxe.infrastructure.workflow_ingress_readiness import RECENT_SECONDS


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
        "FROM workflow.committed_mixed_history WHERE run_id=%s ORDER BY ordinal DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    if row is None:
        return None
    managed = mode.execute(
        "SELECT auth_version,policy_hash FROM workflow.committed_mixed_workers WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    if row[2] != auth_version or (managed is not None and managed[0] != auth_version):
        return GroupMonitor(status="authority_changed")
    frame = sequence.checked_frame(row, run_id, auth_version)
    mixed.contracts(payload, frame.policies)
    if (
        frame.approval_hash != payload.graph.approval_hash()
        or frame.as_of > now
        or sequence.normalized(frame.policies, frame.as_of) != frame.policies
        or (managed is not None and managed[1] != readiness.policy_hash(frame.policies))
    ):
        raise store.Conflict("mixed monitor frame binding")
    anchor = sequence.read_anchor(mode, run_id, frame.ordinal)
    polls = {
        r[0]: r[1:]
        for r in mode.execute(
            "SELECT kind,checked_at,result,continuity_since "
            "FROM workflow.committed_mixed_polls WHERE run_id=%s",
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
    return GroupMonitor(
        status=(
            "stopped"
            if state.stopped
            else "manual"
            if managed is None
            else "managed"
            if readiness.clock_recent(mode, run_id, now)
            else "waiting_clock_poll"
        ),
        ordinal=frame.ordinal,
        evaluated_at=frame.as_of,
        request_id=frame.request_id,
        frame_hash=row[5],
        frame_kind=frame.reason,
        checkpoint_ordinal=anchor[0].ordinal if anchor else 0,
        polls=tuple(views),
        refresh=workflow_refresh_monitor.read(mode, "mixed", run_id, frame.ordinal, now),
    )

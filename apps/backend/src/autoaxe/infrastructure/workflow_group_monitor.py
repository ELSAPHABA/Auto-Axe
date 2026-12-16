"""Bounded metadata-only group monitor; detailed truth requires original replay."""

from datetime import datetime
from typing import Annotated, Any, Literal

from psycopg import Connection
from pydantic import Field

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, StockGroup, Time, Version
from autoaxe.domain.workflow_core import Hash, RunState
from autoaxe.infrastructure import workflow_group_readiness as readiness
from autoaxe.infrastructure import workflow_group_refresh as refresh
from autoaxe.infrastructure import workflow_group_sequence as sequence
from autoaxe.infrastructure import workflow_refresh_monitor
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied
from autoaxe.infrastructure.workflow_ingress_readiness import RECENT_SECONDS

MAX_PAGE = 20
Ordinal = Annotated[int, Field(strict=True, ge=1, le=sequence.MAX_FRAMES)]


class GroupSequenceRef(Model):
    ordinal: Ordinal
    request_id: Id
    frame_hash: Hash
    reason: Literal["ready", "clock", "unknown"]
    as_of: Time


class GroupSequencePage(Model):
    run_id: Id
    workflow_id: Id
    workflow_version: Version
    approval_hash: Hash
    data: Annotated[list[GroupSequenceRef], Field(max_length=MAX_PAGE)]
    next_cursor: Ordinal | None


def _worker(mode: Connection[Any], run_id: str) -> tuple[Any, ...] | None:
    return mode.execute(
        "SELECT auth_version,policy_hash FROM workflow.committed_group_workers WHERE run_id=%s",
        (run_id,),
    ).fetchone()


def _bound_frame(
    mode: Connection[Any],
    row: tuple[Any, ...],
    payload: store.Imported,
    group: StockGroup,
    run_id: str,
    auth_version: int,
    now: datetime,
    managed: tuple[Any, ...] | None,
) -> sequence.Frame:
    frame = sequence.checked_frame(row, run_id, auth_version)
    refresh.verify_outcome(mode, frame)
    sequence.check_policy(payload, group, frame.policy)
    if (
        frame.approval_hash != payload.graph.approval_hash()
        or frame.group_checksum != group.checksum()
        or frame.policy.as_of > now
        or (managed is not None and managed[1] != frame.policy.checksum())
    ):
        raise store.Conflict("group monitor frame binding")
    return frame


def history(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    run_id: str,
    auth_version: int,
    before: int | None,
    limit: int,
) -> GroupSequencePage:
    """Metadata-only page for an exact imported Group run; no source replay."""
    sequence.require_group_lane(mode, run_id)
    maximum = sequence.history_size(mode, run_id, auth_version)
    if not maximum or (before is not None and not 1 <= before <= maximum):
        raise KeyError("group cursor not found")
    if not 1 <= limit <= MAX_PAGE:
        raise ValueError("group history page capacity")
    managed = _worker(mode, run_id)
    if managed is not None and managed[0] != auth_version:
        raise PermissionDenied("group worker authority changed")
    group = sequence.definition(payload)

    # Include the cursor itself as an integrity/authority anchor without returning it.
    through = maximum if before is None else before
    size = min(through, limit + int(before is not None))
    rows = mode.execute(
        "SELECT ordinal,request_id,auth_version,as_of,frame,frame_hash "
        "FROM workflow.committed_group_history WHERE run_id=%s AND ordinal<=%s "
        "ORDER BY ordinal DESC LIMIT %s",
        (run_id, through, size),
    ).fetchall()
    if len(rows) != size:
        raise store.Conflict("group history page gap")
    now = sequence.market_snapshot(market)
    info = sequence.bindings(market, group)
    refs = []
    previous = None
    for index, row in enumerate(rows):
        frame = _bound_frame(mode, row, payload, group, run_id, auth_version, now, managed)
        # A time-only frame still has the same pinned member permission versions.
        sequence.check_frame_shape(group, frame, info, now)
        at = frame.policy.as_of
        if frame.ordinal != through - index or (previous and at >= previous):
            raise store.Conflict("group history page order")
        previous = at
        if frame.ordinal != before:
            refs.append(
                GroupSequenceRef(
                    ordinal=frame.ordinal,
                    request_id=frame.request_id,
                    frame_hash=row[5],
                    reason=frame.reason,
                    as_of=at,
                )
            )
    return GroupSequencePage(
        run_id=run_id,
        workflow_id=payload.graph.workflow_id,
        workflow_version=payload.graph.workflow_version,
        approval_hash=payload.graph.approval_hash(),
        data=refs,
        next_cursor=refs[-1].ordinal if refs and refs[-1].ordinal > 1 else None,
    )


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
    managed = _worker(mode, run_id)
    if row[2] != auth_version or (managed is not None and managed[0] != auth_version):
        return GroupMonitor(status="authority_changed")
    group = sequence.definition(payload)
    frame = _bound_frame(mode, row, payload, group, run_id, auth_version, now, managed)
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

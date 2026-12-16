"""Metadata-only mixed monitor; original condition results require explicit replay."""

from datetime import datetime
from typing import Annotated, Any, Literal

from psycopg import Connection
from pydantic import Field

from autoaxe.domain.stock_groups import Id, Model, Time, Version
from autoaxe.domain.workflow_core import Hash, RunState
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_mixed_preview as mixed
from autoaxe.infrastructure import workflow_mixed_readiness as readiness
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_refresh_monitor
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied
from autoaxe.infrastructure.workflow_group_monitor import GroupMonitor, GroupPoll
from autoaxe.infrastructure.workflow_ingress_readiness import RECENT_SECONDS

MAX_PAGE = 20
Ordinal = Annotated[int, Field(strict=True, ge=1, le=sequence.MAX_FRAMES)]


class MixedSequenceRef(Model):
    ordinal: Ordinal
    request_id: Id
    frame_hash: Hash
    reason: Literal["ready", "clock", "unknown"]
    as_of: Time


class MixedSequencePage(Model):
    run_id: Id
    workflow_id: Id
    workflow_version: Version
    approval_hash: Hash
    data: Annotated[list[MixedSequenceRef], Field(max_length=MAX_PAGE)]
    next_cursor: Ordinal | None


def _worker(mode: Connection[Any], run_id: str) -> tuple[Any, ...] | None:
    return mode.execute(
        "SELECT auth_version,policy_hash FROM workflow.committed_mixed_workers WHERE run_id=%s",
        (run_id,),
    ).fetchone()


def _bound_frame(
    row: tuple[Any, ...],
    payload: store.Imported,
    run_id: str,
    auth_version: int,
    now: datetime,
    managed: tuple[Any, ...] | None,
) -> sequence.Frame:
    frame = sequence.checked_frame(row, run_id, auth_version)
    mixed.contracts(payload, frame.policies)
    if (
        frame.approval_hash != payload.graph.approval_hash()
        or frame.as_of > now
        or sequence.normalized(frame.policies, frame.as_of) != frame.policies
        or (managed is not None and managed[1] != readiness.policy_hash(frame.policies))
    ):
        raise store.Conflict("mixed monitor frame binding")
    return frame


def history(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    run_id: str,
    auth_version: int,
    before: int | None,
    limit: int,
) -> MixedSequencePage:
    """Owner metadata only, under the same pinned run lock as exact replay."""
    maximum = sequence.history_size(mode, run_id, auth_version)
    if not maximum or (before is not None and not 1 <= before <= maximum):
        raise KeyError("mixed cursor not found")
    if not 1 <= limit <= MAX_PAGE:
        raise ValueError("mixed history page capacity")
    managed = _worker(mode, run_id)
    if managed is not None and managed[0] != auth_version:
        raise PermissionDenied("mixed worker authority changed")

    # Recheck the cursor row across pages, even for the empty page before #1.
    through = maximum if before is None else before
    size = min(through, limit + int(before is not None))
    rows = mode.execute(
        "SELECT ordinal,request_id,auth_version,as_of,frame,frame_hash "
        "FROM workflow.committed_mixed_history WHERE run_id=%s AND ordinal<=%s "
        "ORDER BY ordinal DESC LIMIT %s",
        (run_id, through, size),
    ).fetchall()
    if len(rows) != size:
        raise store.Conflict("mixed history page gap")
    now = ingress.market_snapshot(market)
    refs = []
    previous = None
    authority_hash = None
    for index, row in enumerate(rows):
        frame = _bound_frame(row, payload, run_id, auth_version, now, managed)
        if frame.ordinal != through - index or (previous and frame.as_of >= previous):
            raise store.Conflict("mixed history page order")
        previous = frame.as_of
        # Each frame's contracts bind the same imported dependencies. Read current
        # permission/mapping pins once, never observations, quotes or replay results.
        if authority_hash is None:
            authority_hash = sequence.authority(market, payload, frame.policies)
        if frame.authority_hash != authority_hash:
            raise PermissionDenied("mixed source authority changed")
        if frame.ordinal != before:
            refs.append(
                MixedSequenceRef(
                    ordinal=frame.ordinal,
                    request_id=frame.request_id,
                    frame_hash=row[5],
                    reason=frame.reason,
                    as_of=frame.as_of,
                )
            )
    return MixedSequencePage(
        run_id=run_id,
        workflow_id=payload.graph.workflow_id,
        workflow_version=payload.graph.workflow_version,
        approval_hash=payload.graph.approval_hash(),
        data=refs,
        next_cursor=refs[-1].ordinal if refs and refs[-1].ordinal > 1 else None,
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
        "FROM workflow.committed_mixed_history WHERE run_id=%s ORDER BY ordinal DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    if row is None:
        return None
    managed = _worker(mode, run_id)
    if row[2] != auth_version or (managed is not None and managed[0] != auth_version):
        return GroupMonitor(status="authority_changed")
    frame = _bound_frame(row, payload, run_id, auth_version, now, managed)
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

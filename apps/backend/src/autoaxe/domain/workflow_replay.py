"""Bounded, in-memory replay of synthetic scalar Workflow conditions only."""

import json
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, localcontext
from hashlib import sha256
from itertools import pairwise

from autoaxe.domain.calendars import EventRevision, point_in_time
from autoaxe.domain.types import decimal_string, utc_datetime, utc_string
from autoaxe.domain.workflow_core import (
    Evaluation,
    EvaluationResult,
    Graph,
    IndicatorNode,
    Observation,
    RunState,
    evaluate,
)

MAX_REPLAY_CUTOFFS = 256
MAX_REPLAY_ROWS = 1024

_ReplayTape = tuple[tuple[datetime, EventRevision], ...]

_CONDITION_NODES = frozenset(
    {
        "indicator",
        "logic",
        "branch",
        "fork",
        "join",
        "switch",
        "sequence",
        "latch",
        "wait",
        "timeout",
        "cooldown",
        "condition_result",
    }
)


@dataclass(frozen=True)
class WorkflowReplayFrame:
    """Offered reference and the evaluator's independent replay snapshot.

    The reference was known at this cut. The evaluator may still decline it
    under its session, continuity, freshness, or watermark rules.
    """

    cutoff: datetime
    observation_id: str | None
    result: EvaluationResult


@dataclass(frozen=True)
class WorkflowReplayCheckpoint:
    """A canonical synthetic prefix receipt, not a trusted evaluator state."""

    cutoffs: tuple[datetime, ...]
    canonical_json: str
    sha256: str


@dataclass(frozen=True)
class _PreparedReplay:
    graph: Graph
    series_id: str
    source_id: str
    event_key: str
    cutoffs: tuple[datetime, ...]
    tape: _ReplayTape


def _pinned_tape(
    rows: tuple[EventRevision, ...], source_id: str, event_key: str, last_cut: datetime
) -> _ReplayTape:
    tape: list[tuple[datetime, EventRevision]] = []
    revisions: set[int] = set()
    for row in rows:
        if (row.source_id, row.event_key) != (source_id, event_key):
            continue
        available_at = utc_datetime(row.available_at)
        release_at = utc_datetime(row.released_at) if row.released_at is not None else available_at
        known_at = max(available_at, release_at)
        if known_at > last_cut:
            continue
        if utc_datetime(row.first_seen_at) > available_at:
            raise ValueError("replay availability precedes first observation")
        if type(row.revision) is not int or not 1 <= row.revision <= 9_007_199_254_740_991:
            raise ValueError("invalid pinned replay revision")
        if row.revision in revisions:
            raise ValueError("duplicate pinned replay revision")
        revisions.add(row.revision)
        tape.append((known_at, row))
    return tuple(tape)


def _observation(tape: _ReplayTape, series_id: str, cut: datetime) -> Observation | None:
    # Apply both clocks before latest-revision selection. A future higher
    # revision must not replace an already known release at an earlier cut.
    chosen = point_in_time([row for known_at, row in tape if known_at <= cut], cut)
    if not chosen:
        return None
    (row,) = chosen
    if row.actual is None or row.released_at is None:
        return None
    release = utc_datetime(row.released_at)
    return Observation(
        series_id=series_id,
        observation_id=f"{row.event_key}-v{row.revision}",
        unit=row.unit,
        value=row.actual,
        source_event_at=release,
        available_at=max(release, utc_datetime(row.available_at)),
        quality="fixture",
    )


def _prepare_replay(
    graph: Graph,
    series_id: str,
    source_id: str,
    event_key: str,
    rows: tuple[EventRevision, ...],
    cutoffs: tuple[datetime, ...],
) -> _PreparedReplay:
    if not 1 <= len(cutoffs) <= MAX_REPLAY_CUTOFFS:
        raise ValueError(f"replay cutoff limit is 1 to {MAX_REPLAY_CUTOFFS}")
    if len(rows) > MAX_REPLAY_ROWS:
        raise ValueError(f"replay row limit is {MAX_REPLAY_ROWS}")
    cuts = tuple(utc_datetime(cut) for cut in cutoffs)
    if any(left >= right for left, right in pairwise(cuts)):
        raise ValueError("replay cutoffs must be strictly increasing")
    if not source_id or not event_key:
        raise ValueError("replay requires a pinned source and event")

    # Revalidate and detach the fixed graph, including fixture-only mode.
    strategy = Graph.model_validate(graph.model_dump())
    if any(node.node_type not in _CONDITION_NODES for node in strategy.nodes):
        raise ValueError("replay requires a scalar condition-only graph")
    if {node.config.series_id for node in strategy.nodes if isinstance(node, IndicatorNode)} != {
        series_id
    }:
        raise ValueError("replay graph must use only the pinned series")

    tape = _pinned_tape(rows, source_id, event_key, cuts[-1])
    return _PreparedReplay(strategy, series_id, source_id, event_key, cuts, tape)


def _advance_frames(
    replay: _PreparedReplay, cuts: tuple[datetime, ...], state: RunState | None = None
) -> tuple[WorkflowReplayFrame, ...]:
    if state is None:
        state = RunState(run_id="phase4-condition-replay")
    frames: list[WorkflowReplayFrame] = []
    # Use the evaluator's normal Decimal defaults, not a caller's local context.
    with localcontext(Context(prec=28, rounding=ROUND_HALF_EVEN)):
        for index, cut in enumerate(cuts, state.evaluation_seq + 1):
            observation = _observation(replay.tape, replay.series_id, cut)
            result = evaluate(
                replay.graph,
                state,
                Evaluation(
                    event_id=f"replay-{index}",
                    evaluation_at=cut,
                    observations=() if observation is None else (observation,),
                ),
            )
            state = result.state
            if (
                result.refresh_requests
                or result.new_intents
                or state.pending
                or state.emitted
                or state.refresh_attempted
                or state.action_activations
                or state.children
                or state.stopped
            ):
                raise ValueError("condition-only replay produced unsupported effects")
            frames.append(
                WorkflowReplayFrame(
                    cut,
                    None if observation is None else observation.observation_id,
                    result.model_copy(deep=True),
                )
            )
    return tuple(frames)


def replay_workflow_conditions(
    graph: Graph,
    *,
    series_id: str,
    source_id: str,
    event_key: str,
    rows: tuple[EventRevision, ...],
    cutoffs: tuple[datetime, ...],
) -> tuple[WorkflowReplayFrame, ...]:
    """Advance a fresh fixture run only at the supplied ordered virtual cuts.

    One series, source and event family are pinned. No groups, referenced
    workflows, refreshes, stops or intents are part of this replay.
    """
    replay = _prepare_replay(graph, series_id, source_id, event_key, rows, cutoffs)
    return _advance_frames(replay, replay.cutoffs)


def _evidence(known_at: datetime, row: EventRevision) -> dict[str, str | int | None]:
    # Do not import unused provider metadata or an undated actual into a receipt.
    actual = (
        decimal_string(row.actual)
        if row.released_at is not None and row.actual is not None
        else None
    )
    return {
        "revision": row.revision,
        "first_seen_at": utc_string(row.first_seen_at),
        "released_at": None if row.released_at is None else utc_string(row.released_at),
        "available_at": utc_string(row.available_at),
        "known_at": utc_string(known_at),
        "unit": row.unit,
        "actual": actual,
    }


def _checkpoint(
    replay: _PreparedReplay, prefix: tuple[WorkflowReplayFrame, ...]
) -> WorkflowReplayCheckpoint:
    cuts = tuple(frame.cutoff for frame in prefix)
    payload = {
        "format_version": "workflow-replay-checkpoint-v1",
        "graph": replay.graph.model_dump(mode="json", exclude={"presentation"}),
        "scope": {
            "series_id": replay.series_id,
            "source_id": replay.source_id,
            "event_key": replay.event_key,
        },
        "cutoffs": [utc_string(cut) for cut in cuts],
        "eligible_evidence": [
            _evidence(known_at, row)
            for known_at, row in sorted(replay.tape, key=lambda item: item[1].revision)
            if known_at <= cuts[-1]
        ],
        "offered_refs": [frame.observation_id for frame in prefix],
        "state": prefix[-1].result.state.model_dump(mode="json"),
    }
    body = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return WorkflowReplayCheckpoint(cuts, body, sha256(body.encode("utf-8")).hexdigest())


def build_workflow_replay_checkpoint(
    graph: Graph,
    *,
    series_id: str,
    source_id: str,
    event_key: str,
    rows: tuple[EventRevision, ...],
    cutoffs: tuple[datetime, ...],
) -> WorkflowReplayCheckpoint:
    """Evaluate a fresh prefix and pin its semantic graph, tape, clock and state."""
    replay = _prepare_replay(graph, series_id, source_id, event_key, rows, cutoffs)
    return _checkpoint(replay, _advance_frames(replay, replay.cutoffs))


def resume_workflow_replay_conditions(
    graph: Graph,
    checkpoint: WorkflowReplayCheckpoint,
    *,
    trusted_sha256: str,
    series_id: str,
    source_id: str,
    event_key: str,
    rows: tuple[EventRevision, ...],
    cutoffs: tuple[datetime, ...],
) -> tuple[WorkflowReplayFrame, ...]:
    """Replay and verify the prefix from the supplied full tape, then run only the suffix.

    The separately retained checksum pins exact bytes, not caller identity.
    No deserialized or caller-supplied RunState is used to resume.
    """
    prefix_count = len(checkpoint.cutoffs)
    if not prefix_count or not cutoffs or prefix_count + len(cutoffs) > MAX_REPLAY_CUTOFFS:
        raise ValueError(
            "replay cutoff limit requires nonempty prefix and suffix, "
            f"up to {MAX_REPLAY_CUTOFFS} total"
        )
    mismatch = "replay checkpoint differs from pinned prefix"
    if checkpoint.sha256 != trusted_sha256:
        raise ValueError(mismatch)

    # Preserve the same duplicate-tape and ordered-clock validation as an
    # uninterrupted replay over the full requested horizon.
    replay = _prepare_replay(
        graph, series_id, source_id, event_key, rows, checkpoint.cutoffs + cutoffs
    )
    prefix = _advance_frames(replay, replay.cutoffs[:prefix_count])
    rebuilt = _checkpoint(replay, prefix)
    if rebuilt.sha256 != trusted_sha256 or rebuilt.canonical_json != checkpoint.canonical_json:
        raise ValueError(mismatch)
    return _advance_frames(replay, replay.cutoffs[prefix_count:], prefix[-1].result.state)

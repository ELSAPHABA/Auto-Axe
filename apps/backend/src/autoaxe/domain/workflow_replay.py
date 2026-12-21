"""Bounded, in-memory replay of synthetic scalar Workflow conditions only."""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, localcontext
from itertools import pairwise

from autoaxe.domain.calendars import EventRevision, point_in_time
from autoaxe.domain.types import utc_datetime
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


def _pinned_tape(
    rows: tuple[EventRevision, ...], source_id: str, event_key: str, last_cut: datetime
) -> tuple[tuple[datetime, EventRevision], ...]:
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


def _observation(
    tape: tuple[tuple[datetime, EventRevision], ...], series_id: str, cut: datetime
) -> Observation | None:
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
    state = RunState(run_id="phase4-condition-replay")
    frames: list[WorkflowReplayFrame] = []
    # Use the evaluator's normal Decimal defaults, not a caller's local context.
    with localcontext(Context(prec=28, rounding=ROUND_HALF_EVEN)):
        for index, cut in enumerate(cuts, 1):
            observation = _observation(tape, series_id, cut)
            result = evaluate(
                strategy,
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

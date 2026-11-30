"""Bounded independent original-reference replay for stateful Stop paths.

No persisted numerical memory. Reference-only anchors and a bounded suffix
are verified under the mode run lock before admitting another observation.
"""

from datetime import datetime
from typing import Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb
from pydantic import Field, ValidationError

from autoaxe.domain import workflow_mixed_checkpoint as checkpoint
from autoaxe.domain import workflow_mixed_clock as clock
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import GroupPolicy, Id, Model, StockGroup, Time
from autoaxe.domain.workflow_calendar import NY, bounds
from autoaxe.domain.workflow_committed_actions import stateful_stop, stop_graphs
from autoaxe.domain.workflow_committed_clock import boundary, breaks_continuity
from autoaxe.domain.workflow_core import (
    CommittedMixedEvaluation,
    Graph,
    GroupNode,
    Hash,
    IndicatorNode,
    NodeResult,
    RunState,
    TimerNode,
    Truth,
    WorkflowConditionNode,
    evaluate,
    group_pins,
    validate_dependencies,
)
from autoaxe.infrastructure import workflow_group_sequence as groups
from autoaxe.infrastructure import workflow_mixed_preview as mixed
from autoaxe.infrastructure import workflow_mixed_readiness as readiness
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied
from autoaxe.infrastructure.workflow_group_sequence import Frame as GroupFrame

MAX_FRAMES = 65536
CHECKPOINT_INTERVAL = 32
MAX_CHECKPOINT_REFS = 128
LEGACY_PREFIX_LIMIT = 64


class Frame(Model):
    run_id: Id
    stop_id: Id
    ordinal: int
    as_of: Time
    approval_hash: Hash
    authority_hash: Hash
    auth_version: int
    refs: dict[Id, sequence.ScalarRef]
    reason: Literal["ready", "unknown", "clock"]
    previous_hash: Hash | None
    # Empty for historical scalar-only frames: preserve their canonical hashes.
    groups: tuple[GroupFrame, ...] = Field(default=(), exclude_if=lambda v: not v)
    # A missing historical Stop must not become a proof of FALSE after a
    # subsequent snapshot rebuilds condition memory. Old frames omit this.
    coverage: Literal["observed", "uncertain"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    receipt_hash: Hash | None = Field(default=None, exclude_if=lambda v: v is None)


GroupDefinitions = dict[tuple[str, int], StockGroup]
GroupPolicies = dict[tuple[str, int], GroupPolicy]


class Anchor(Model):
    run_id: Id
    stop_id: Id
    ordinal: int
    previous_ordinal: int
    previous_hash: Hash | None
    segment_hash: Hash
    frame_hash: Hash
    result_hash: Hash
    state: checkpoint.ReferenceState
    reference_hashes: dict[int, Hash]
    node: NodeResult


class EnrollmentLink(Model):
    frame_hash: Hash
    result_hash: Hash


class Enrollment(Model):
    run_id: Id
    as_of: Time
    approval_hash: Hash
    authority_hash: Hash
    auth_version: int
    policy_hash: Hash
    scope: str
    seed_ordinal: int
    seed_hash: Hash
    paths: dict[Id, EnrollmentLink]
    terminal_hash: Hash | None = None


def enrollment_paths(payload: store.Imported) -> set[str]:
    return set(
        stop_graphs(
            payload.graph,
            mixed.workflows(payload),
            allow_scalar_stateful=True,
            allow_group_stateful=True,
            allow_temporal=True,
        )
    )


def verify_enrollment_origin(
    proof: Enrollment,
    stop_id: str,
    row: tuple[Any, ...] | None,
) -> None:
    link = proof.paths.get(stop_id)
    if row is None or link is None:
        raise store.Conflict("interrupt enrollment origin missing")
    frame = Frame.model_validate(row[2])
    if (
        (row[0], row[1], frame.run_id, frame.stop_id, frame.ordinal, frame.as_of)
        != (1, proof.as_of, proof.run_id, stop_id, 1, proof.as_of)
        or frame.previous_hash is not None
        or frame.coverage is None
        or frame.reason == "clock"
        or (frame.approval_hash, frame.authority_hash, frame.auth_version)
        != (proof.approval_hash, proof.authority_hash, proof.auth_version)
        or frame.model_dump(mode="json") != row[2]
        or canonical_sha256(row[2]) != row[3]
        or (row[3], row[4]) != (link.frame_hash, link.result_hash)
    ):
        raise store.Conflict("interrupt enrollment origin binding")


def first_row(mode: Connection[Any], run_id: str, stop_id: str) -> tuple[Any, ...] | None:
    return mode.execute(
        "SELECT ordinal,as_of,frame,frame_hash,result_hash "
        "FROM workflow.committed_scalar_interrupt_history "
        "WHERE run_id=%s AND stop_id=%s AND ordinal=1",
        (run_id, stop_id),
    ).fetchone()


def record_enrollment(
    mode: Connection[Any],
    payload: store.Imported,
    seed: sequence.Frame,
    auth_version: int,
    scope: str,
    now: datetime,
    *,
    stopped: bool,
) -> None:
    rows = mode.execute(
        "SELECT stop_id,ordinal,as_of,frame,frame_hash,result_hash "
        "FROM workflow.committed_scalar_interrupt_history WHERE run_id=%s ORDER BY stop_id,ordinal",
        (seed.run_id,),
    ).fetchall()
    expected = enrollment_paths(payload)
    paths = {r[0]: EnrollmentLink(frame_hash=r[4], result_hash=r[5]) for r in rows}
    if (
        len(paths) != len(rows)
        or not paths.keys() <= expected
        or (not stopped and paths.keys() != expected)
    ):
        raise store.Conflict("interrupt enrollment path set")
    terminal = None
    if stopped:
        terminal_row = mode.execute(
            "SELECT as_of,evidence,evidence_hash FROM workflow.committed_mixed_interrupts "
            "WHERE run_id=%s",
            (seed.run_id,),
        ).fetchone()
        if (
            terminal_row is None
            or terminal_row[0] != now
            or canonical_sha256(terminal_row[1]) != terminal_row[2]
        ):
            raise store.Conflict("interrupt enrollment terminal evidence")
        terminal = terminal_row[2]
    proof = Enrollment(
        run_id=seed.run_id,
        as_of=now,
        approval_hash=seed.approval_hash,
        authority_hash=seed.authority_hash,
        auth_version=auth_version,
        policy_hash=readiness.policy_hash(seed.policies),
        scope=scope,
        seed_ordinal=seed.ordinal,
        seed_hash=canonical_sha256(seed.model_dump(mode="json")),
        paths=paths,
        terminal_hash=terminal,
    )
    for row in rows:
        verify_enrollment_origin(proof, row[0], row[1:])
    raw = proof.model_dump(mode="json")
    mode.execute(
        "INSERT INTO workflow.committed_interrupt_enrollments (run_id,proof,proof_hash) "
        "VALUES (%s,%s,%s)",
        (seed.run_id, Jsonb(raw), canonical_sha256(raw)),
    )


def read_enrollment_seed(
    mode: Connection[Any],
    payload: store.Imported,
    run_id: str,
    auth_version: int,
    now: datetime,
    *,
    authority: str | None = None,
) -> tuple[Enrollment, sequence.Frame] | None:
    row = mode.execute(
        """SELECT w.interrupt_baseline_required,w.auth_version,w.policy_hash,w.refresh_scope,
                  w.intent_enabled,e.proof,e.proof_hash
           FROM workflow.committed_mixed_workers w
           LEFT JOIN workflow.committed_interrupt_enrollments e ON e.run_id=w.run_id
           WHERE w.run_id=%s""",
        (run_id,),
    ).fetchone()
    if row is None:
        raise store.Conflict("interrupt enrollment missing worker")
    if not row[0] and row[5] is None:
        return None  # Legacy enrollment, never fabricate its starting point.
    if not row[0] or not row[4] or row[5] is None:
        raise store.Conflict("interrupt enrollment proof missing")
    proof = Enrollment.model_validate(row[5])
    if (
        proof.model_dump(mode="json") != row[5]
        or canonical_sha256(row[5]) != row[6]
        or proof.run_id != run_id
        or proof.as_of > now
        or proof.approval_hash != payload.graph.approval_hash()
        or (authority is not None and proof.authority_hash != authority)
        or (proof.auth_version, proof.policy_hash, proof.scope) != (row[1], row[2], row[3])
        or proof.auth_version != auth_version
        or proof.terminal_hash is not None
        or proof.paths.keys() != enrollment_paths(payload)
        or not 1 <= proof.seed_ordinal <= sequence.MAX_FRAMES
    ):
        raise store.Conflict("interrupt enrollment proof binding")
    seed = mode.execute(
        "SELECT ordinal,request_id,auth_version,as_of,frame,frame_hash,result_hash "
        "FROM workflow.committed_mixed_history WHERE run_id=%s AND ordinal=%s",
        (run_id, proof.seed_ordinal),
    ).fetchone()
    if seed is None:
        raise store.Conflict("interrupt enrollment seed missing")
    frame = sequence.checked_frame(seed, run_id, auth_version)
    if (
        seed[5] != proof.seed_hash
        or frame.as_of > proof.as_of
        or frame.approval_hash != proof.approval_hash
        or frame.authority_hash != proof.authority_hash
        or readiness.policy_hash(frame.policies) != proof.policy_hash
    ):
        raise store.Conflict("interrupt enrollment seed binding")
    return proof, frame


def read_enrollment(
    mode: Connection[Any],
    payload: store.Imported,
    run_id: str,
    auth_version: int,
    authority: str,
    now: datetime,
) -> Enrollment | None:
    saved = read_enrollment_seed(mode, payload, run_id, auth_version, now, authority=authority)
    return saved[0] if saved else None


def resolve(
    market: Connection[Any],
    deps: dict[str, tuple[str, int]],
    frame: Frame,
    now: datetime,
    *,
    definitions: GroupDefinitions | None = None,
    policies: GroupPolicies | None = None,
) -> checkpoint.Evidence:
    definitions, policies = definitions or {}, policies or {}
    if (
        frame.as_of > now
        or (frame.reason != "unknown" and frame.refs.keys() != deps.keys())
        or (frame.reason == "unknown" and (frame.refs or frame.groups))
        or (frame.reason != "unknown" and len(frame.groups) != len(definitions))
        or definitions.keys() != policies.keys()
        or any(ref.series_id != sid for sid, ref in frame.refs.items())
    ):
        raise store.Conflict("scalar interrupt source binding")
    snapshots = []
    if frame.reason != "unknown":
        for (key, definition), saved in zip(sorted(definitions.items()), frame.groups, strict=True):
            if (
                saved.run_id != frame.run_id
                or saved.approval_hash != frame.approval_hash
                or saved.policy != policies[key].model_copy(update={"as_of": frame.as_of})
                or saved.reason != "ready"
                or saved.request_id != "mixed-preview"
                or saved.ordinal != 1
                or saved.discontinuity is not None
                or saved.refresh_generation is not None
                or saved.refresh_reason is not None
            ):
                raise store.Conflict("interrupt group frame binding")
            snapshot = groups.resolve(
                market, definition, saved, groups.bindings(market, definition), now
            )
            assert snapshot is not None
            snapshots.append(
                snapshot.model_copy(
                    update={
                        "baseline_times": {
                            i: p.baseline.source_event_at for i, p in saved.pairs.items()
                        }
                    }
                )
            )
    source_vector(frame)
    return (
        tuple(
            sequence.scalar_value(market, ref, *deps[sid], frame.as_of, now)
            for sid, ref in sorted(frame.refs.items())
        ),
        tuple(snapshots),
    )


def source_vector(frame: Frame) -> dict[str, tuple[int, datetime, str]]:
    result = {
        sid: (r.series_version, r.source_event_at, r.observation_id)
        for sid, r in frame.refs.items()
    }
    for g in frame.groups:
        for pair in g.pairs.values():
            r = pair.current
            item = (r.series_version, r.source_event_at, r.observation_id)
            if r.series_id in result and result[r.series_id] != item:
                raise store.Conflict("inconsistent interrupt source identity")
            result[r.series_id] = item
    return result


def group_identity(frames: tuple[groups.Frame, ...]) -> tuple[Any, ...]:
    # as_of advances each poll; it is not a new observation.
    return tuple((g.group_checksum, g.policy.checksum(), g.permissions, g.pairs) for g in frames)


def group_gap(old: Frame, new: Frame) -> bool:
    before, after = source_vector(old), source_vector(new)
    if before.keys() != after.keys() or len(old.groups) != len(new.groups):
        raise store.Conflict("interrupt source set changed")
    if any(
        after[k][0] < before[k][0]
        or after[k][1] < before[k][1]
        or (after[k][0] == before[k][0] and after[k] != before[k])
        for k in before
    ):
        raise store.Conflict("interrupt source regression")
    gap = any(
        after[k][0] - before[k][0] > 1 or (after[k] != before[k] and after[k][1] <= before[k][1])
        for k in before
    )
    for prior, current in zip(old.groups, new.groups, strict=True):
        if (
            prior.group_checksum,
            prior.policy.checksum(),
            prior.permissions,
            prior.pairs.keys(),
        ) != (
            current.group_checksum,
            current.policy.checksum(),
            current.permissions,
            current.pairs.keys(),
        ):
            raise store.Conflict("interrupt group identity changed")
        for i, pair in prior.pairs.items():
            next_pair = current.pairs[i]
            if (
                pair.current.series_version == next_pair.current.series_version
                and pair.current != next_pair.current
            ):
                raise store.Conflict("interrupt group reference regression")
            gap |= (
                pair.baseline != next_pair.baseline
                or not 0
                <= (new.as_of - pair.current.source_event_at).total_seconds()
                <= prior.policy.max_age_seconds
            )
    return gap


def temporal_graph(graph: Graph, workflows: dict[tuple[str, int], Graph]) -> bool:
    return any(
        n.node_type in {"latch", "wait", "timeout", "cooldown"}
        for g in (graph, *validate_dependencies(graph, workflows))
        for n in g.nodes
    )


def speed_groups(graph: Graph, workflows: dict[tuple[str, int], Graph]) -> set[str]:
    return {
        n.config.group_checksum
        for g in (graph, *validate_dependencies(graph, workflows))
        for n in g.nodes
        if isinstance(n, GroupNode) and n.config.metric == "GROUP_RETURN_SPEED"
    }


def discontinuity(
    graph: Graph,
    state: RunState,
    previous: Frame | None,
    frame: Frame,
    deps: dict[str, tuple[str, int]],
) -> bool:
    if previous is None:
        return True
    gap = previous.reason == "unknown" or frame.reason == "unknown"
    if not gap:
        if previous.groups or frame.groups:
            gap |= group_gap(previous, frame)
            gap |= speed_expired(previous, frame.groups)
        for sid, old in previous.refs.items():
            new = frame.refs[sid]
            if (
                new.series_version < old.series_version
                or new.source_event_at < old.source_event_at
                or (new.series_version == old.series_version and new != old)
            ):
                raise store.Conflict("scalar interrupt source regression")
            gap |= (
                new.series_version - old.series_version > 1
                or (new != old and new.source_event_at <= old.source_event_at)
                or (frame.as_of - old.source_event_at).total_seconds() > deps[sid][1]
            )
    return gap or boundary(graph, state, frame.as_of)[2]


def attach_speed(
    graph: Graph,
    workflows: dict[tuple[str, int], Graph],
    previous: Frame | None,
    frame: Frame,
    *,
    gap: bool,
) -> Frame:
    """Canonical speed evidence is derived from the independent lane, never capture."""
    required = speed_groups(graph, workflows)
    prior = {g.group_checksum: g for g in previous.groups} if previous and not gap else {}
    bound = []
    for g in frame.groups:
        clean = g.model_copy(update={"speed_prior": None})
        old = prior.get(g.group_checksum)
        bound.append(groups.attach_speed(clean, old) if g.group_checksum in required else clean)
    return frame.model_copy(update={"groups": tuple(bound)})


def coverage_for(
    graph: Graph,
    state: RunState,
    previous: Frame | None,
    frame: Frame,
    deps: dict[str, tuple[str, int]],
) -> Literal["observed", "uncertain"]:
    """An in-session gap is unresolved for the lifetime of this run.

    Resetting condition memory or advancing a session does not establish
    that a missed terminal achievement never occurred.
    """
    if previous is None:
        session = bounds(frame.as_of.astimezone(NY).date(), graph.reset_policy.calendar_version)
        if frame.reason == "unknown" and session and session[0] <= frame.as_of < session[1]:
            return "uncertain"
        return "observed"
    if previous.coverage == "uncertain":
        return "uncertain"
    if previous.reason != "unknown" and frame.reason != "unknown":
        old, new = source_vector(previous), source_vector(frame)
        if old.keys() != new.keys():
            raise store.Conflict("interrupt coverage source set changed")
        # A session boundary cannot prove that omitted versions were all
        # outside the preceding regular session.
        if any(new[sid][0] - old[sid][0] > 1 for sid in old):
            return "uncertain"
    _, active, crossed = boundary(graph, state, frame.as_of)
    if active and (
        frame.reason == "unknown"
        or (not crossed and discontinuity(graph, state, previous, frame, deps))
    ):
        return "uncertain"
    return "observed"


def verify_coverage(
    graph: Graph,
    state: RunState,
    previous: Frame | None,
    frame: Frame,
    deps: dict[str, tuple[str, int]],
) -> None:
    if frame.coverage is None:
        if previous and previous.coverage is not None:
            raise store.Conflict("interrupt coverage evidence removed")
        return  # Legacy frames keep their exact prior hashes.
    if frame.coverage != coverage_for(graph, state, previous, frame, deps):
        raise store.Conflict("interrupt coverage predecessor binding")


def speed_expired(previous: Frame, current: tuple[GroupFrame, ...]) -> bool:
    """An unchanged current quote does not keep its older speed prior fresh."""
    return any(
        old.speed_prior is not None
        and old.pairs == new.pairs
        and not groups.comparable_speed(new, old.speed_prior)
        for old, new in zip(previous.groups, current, strict=True)
    )


def invalidate_due_waits(
    graph: Graph,
    state: RunState,
    at: datetime,
    workflows: dict[tuple[str, int], Graph],
    *,
    inherited: bool = False,
) -> RunState:
    """A fresh event arriving after expiry cannot bridge a broken continuous wait."""
    if state.evaluation_at is None:
        return state
    broken = inherited or breaks_continuity(graph, state, at, workflows)
    memory, children = dict(state.memory), dict(state.children)
    for n in graph.nodes:
        if broken and isinstance(n, TimerNode) and n.node_type == "wait":
            old = memory.get(n.node_id)
            if old is not None:
                memory[n.node_id] = old.model_copy(
                    update={"since": None, "last_raw": Truth.UNKNOWN}
                )
        if isinstance(n, WorkflowConditionNode) and n.node_id in children:
            child = workflows[(n.config.workflow_id, n.config.workflow_version)]
            children[n.node_id] = invalidate_due_waits(
                child,
                children[n.node_id],
                at,
                workflows,
                inherited=broken,
            )
    return state.model_copy(update={"memory": memory, "children": children})


def advance(
    market: Connection[Any],
    graph: Graph,
    workflows: dict[tuple[str, int], Graph],
    deps: dict[str, tuple[str, int]],
    state: RunState,
    previous: Frame | None,
    frame: Frame,
    now: datetime,
    *,
    evidence: checkpoint.Evidence | None = None,
    definitions: GroupDefinitions | None = None,
    policies: GroupPolicies | None = None,
) -> tuple[RunState, NodeResult, str]:
    if (
        frame.as_of > now
        or (frame.reason != "unknown" and frame.refs.keys() != deps.keys())
        or (frame.reason == "unknown" and (frame.refs or frame.groups))
        or (previous is not None and frame.as_of <= previous.as_of)
    ):
        raise store.Conflict("scalar interrupt frame integrity")
    observations, snapshots = (
        resolve(market, deps, frame, now, definitions=definitions, policies=policies)
        if evidence is None
        else evidence
    )
    if len(snapshots) != len(frame.groups) or len(observations) != len(frame.refs):
        raise store.Conflict("scalar interrupt source binding")
    temporal = temporal_graph(graph, workflows)
    gap = discontinuity(graph, state, previous, frame, deps)
    verify_coverage(graph, state, previous, frame, deps)
    if attach_speed(graph, workflows, previous, frame, gap=gap) != frame:
        raise store.Conflict("interrupt speed predecessor binding")
    if previous is not None:
        if (
            (temporal or speed_groups(graph, workflows))
            and frame.reason == "ready"
            and previous.reason != "unknown"
            and frame.refs == previous.refs
            and group_identity(frame.groups) == group_identity(previous.groups)
            and not boundary(graph, state, frame.as_of)[2]
        ):
            raise store.Conflict(
                "duplicate temporal interrupt observation"
                if temporal
                else "duplicate speed interrupt observation"
            )
        if gap and frame.reason != "clock":
            state = state.model_copy(update={"memory": {}, "children": {}})
    digest = canonical_sha256(frame.model_dump(mode="json"))
    if frame.reason == "clock":
        # The original vector is only a freshness/continuity proof, not
        # another market event. The shared clock contract never promotes TRUE.
        if (
            not temporal
            or previous is None
            or previous.reason == "unknown"
            or gap
            or frame.refs != previous.refs
            or group_identity(frame.groups) != group_identity(previous.groups)
            or not clock.needed(graph, state, frame.as_of, invalidate=False, workflows=workflows)
        ):
            raise store.Conflict("invalid interrupt clock frame")
        result = clock.transition(graph, state, frame.as_of, invalidate=False, workflows=workflows)
    else:
        if temporal and previous is not None and not gap:
            state = invalidate_due_waits(graph, state, frame.as_of, workflows)
        result = evaluate(
            graph,
            state,
            CommittedMixedEvaluation(
                event_id=digest,
                evaluation_at=frame.as_of,
                observations=observations,
                snapshots=snapshots,
            ),
            groups=definitions or {},
            workflows=workflows,
        )
    if (
        result.new_intents
        or result.refresh_requests
        or result.state.stopped
        or result.state.evaluation_seq != frame.ordinal
    ):
        raise store.Conflict("scalar interrupt replay side effect")
    node = result.nodes[frame.stop_id]
    if frame.coverage == "uncertain" and node.effective != Truth.TRUE:
        node = NodeResult(
            raw=Truth.UNKNOWN,
            effective=Truth.UNKNOWN,
            reason="interrupt_coverage_uncertain",
            input_refs=node.input_refs,
        )
        result = result.model_copy(update={"nodes": {**result.nodes, frame.stop_id: node}})
    return result.state, node, canonical_sha256(result.model_dump(mode="json"))


def chain_start(previous_hash: str | None) -> str:
    return canonical_sha256(["scalar-interrupt-segment-v1", previous_hash])


def chain_next(chain: str, ordinal: int, frame_hash: str, result_hash: str) -> str:
    return canonical_sha256([chain, ordinal, frame_hash, result_hash])


class Ledger:
    """One pinned Stop path; all writes require the caller's mode run lock."""

    def __init__(
        self,
        mode: Connection[Any],
        market: Connection[Any],
        graph: Graph,
        workflows: dict[tuple[str, int], Graph],
        deps: dict[str, tuple[str, int]],
        run_id: str,
        stop_id: str,
        approval: str,
        authority: str,
        auth_version: int,
        now: datetime,
        *,
        definitions: GroupDefinitions | None = None,
        policies: GroupPolicies | None = None,
    ) -> None:
        self.mode, self.market, self.graph, self.workflows, self.deps = (
            mode,
            market,
            graph,
            workflows,
            deps,
        )
        self.run_id, self.stop_id, self.now = run_id, stop_id, now
        self.pin = approval, authority, auth_version
        self.definitions, self.policies = definitions or {}, policies or {}
        self.state = RunState(run_id=canonical_sha256([run_id, "scalar-interrupt", stop_id]))
        self.previous: Frame | None = None
        self.last_hash: str | None = None
        self.last_node: NodeResult | None = None
        self.anchor_ordinal = 0
        self.anchor_hash: str | None = None
        self.chain = chain_start(None)
        self.pool: checkpoint.Pool = {}
        self.hashes: dict[int, str] = {}

    def rows(self, start: int, end: int) -> list[tuple[Any, ...]]:
        if not 0 <= end - start <= max(LEGACY_PREFIX_LIMIT, CHECKPOINT_INTERVAL):
            raise store.Conflict("scalar interrupt replay segment capacity")
        rows = self.mode.execute(
            "SELECT ordinal,as_of,frame,frame_hash,result_hash "
            "FROM workflow.committed_scalar_interrupt_history "
            "WHERE run_id=%s AND stop_id=%s AND ordinal>%s AND ordinal<=%s ORDER BY ordinal",
            (self.run_id, self.stop_id, start, end),
        ).fetchall()
        if len(rows) != end - start or any(r[0] != i for i, r in enumerate(rows, start + 1)):
            raise store.Conflict("scalar interrupt history gap")
        return rows

    def checked(self, row: tuple[Any, ...]) -> Frame:
        frame = Frame.model_validate(row[2])
        if (
            (frame.run_id, frame.stop_id, frame.ordinal, frame.as_of)
            != (self.run_id, self.stop_id, row[0], row[1])
            or frame.model_dump(mode="json") != row[2]
            or canonical_sha256(row[2]) != row[3]
            or frame.as_of > self.now
        ):
            raise store.Conflict("scalar interrupt ledger integrity")
        if (frame.approval_hash, frame.authority_hash, frame.auth_version) != self.pin:
            raise PermissionDenied("scalar interrupt authority changed")
        if frame.receipt_hash is not None:
            from autoaxe.infrastructure import workflow_interrupt_receipts

            workflow_interrupt_receipts.verify_link(self.mode, frame)
        return frame

    def read_anchor(self, through: int) -> tuple[Anchor, str] | None:
        row = self.mode.execute(
            "SELECT ordinal,anchor,anchor_hash FROM workflow.committed_scalar_interrupt_anchors "
            "WHERE run_id=%s AND stop_id=%s AND ordinal<=%s ORDER BY ordinal DESC LIMIT 1",
            (self.run_id, self.stop_id, through),
        ).fetchone()
        if row is None:
            return None
        a = Anchor.model_validate(row[1])
        if (
            (a.run_id, a.stop_id, a.ordinal) != (self.run_id, self.stop_id, row[0])
            or a.ordinal % CHECKPOINT_INTERVAL
            or a.ordinal - a.previous_ordinal != CHECKPOINT_INTERVAL
            or a.previous_ordinal < 0
            or a.model_dump(mode="json") != row[1]
            or canonical_sha256(row[1]) != row[2]
            or a.node.value is not None
            or a.node.effective == Truth.TRUE
        ):
            raise store.Conflict("scalar interrupt anchor integrity")
        return a, str(row[2])

    def restore(self, a: Anchor, digest: str) -> None:
        prior = self.read_anchor(a.ordinal - 1)
        if (a.previous_ordinal, a.previous_hash) != (
            (prior[0].ordinal, prior[1]) if prior else (0, None)
        ):
            raise store.Conflict("scalar interrupt anchor predecessor")
        chain = chain_start(a.previous_hash)
        previous = None
        previous_hash = None
        if prior:
            row = self.rows(prior[0].ordinal - 1, prior[0].ordinal)[0]
            previous, previous_hash = self.checked(row), row[3]
            if (row[3], row[4]) != (prior[0].frame_hash, prior[0].result_hash):
                raise store.Conflict("scalar interrupt previous anchor binding")
        rows = self.rows(a.previous_ordinal, a.ordinal)
        for row in rows:
            frame = self.checked(row)
            if frame.previous_hash != previous_hash or (
                previous is not None and frame.as_of <= previous.as_of
            ):
                raise store.Conflict("scalar interrupt anchor chain")
            if previous is not None and (
                (previous.coverage is not None and frame.coverage is None)
                or (previous.coverage == "uncertain" and frame.coverage != "uncertain")
            ):
                raise store.Conflict("interrupt coverage anchor regression")
            chain = chain_next(chain, row[0], row[3], row[4])
            previous, previous_hash = frame, row[3]
        if chain != a.segment_hash or (rows[-1][3], rows[-1][4]) != (a.frame_hash, a.result_hash):
            raise store.Conflict("scalar interrupt anchor segment mismatch")
        refs = {link.ordinal for link in a.state.links}
        if (
            refs != a.reference_hashes.keys()
            or len(refs) > MAX_CHECKPOINT_REFS
            or any(not 1 <= i <= a.ordinal for i in refs)
        ):
            raise store.Conflict("scalar interrupt anchor references")
        for i in sorted(refs | {a.ordinal}):
            row = self.rows(i - 1, i)[0]
            frame = self.checked(row)
            if any(g.speed_prior is not None for g in frame.groups):
                if i == 1:
                    raise store.Conflict("interrupt speed predecessor binding")
                predecessor_row = self.rows(i - 2, i - 1)[0]
                predecessor = self.checked(predecessor_row)
                if (
                    frame.previous_hash != predecessor_row[3]
                    or predecessor.reason == "unknown"
                    or attach_speed(self.graph, self.workflows, predecessor, frame, gap=False)
                    != frame
                ):
                    raise store.Conflict("interrupt speed predecessor binding")
            evidence = resolve(
                self.market,
                self.deps,
                frame,
                self.now,
                definitions=self.definitions,
                policies=self.policies,
            )
            if i in refs:
                if frame.reason != "ready" or row[3] != a.reference_hashes[i]:
                    raise store.Conflict("scalar interrupt anchor reference binding")
                self.pool[i], self.hashes[i] = evidence, row[3]
        self.state = checkpoint.unpack(
            self.graph, self.definitions, a.state, self.pool, self.workflows
        )
        assert previous is not None
        if previous.coverage == "uncertain" and (
            a.node.effective != Truth.UNKNOWN or a.node.reason != "interrupt_coverage_uncertain"
        ):
            raise store.Conflict("interrupt coverage anchor result binding")
        if (self.state.run_id, self.state.evaluation_seq, self.state.evaluation_at) != (
            canonical_sha256([self.run_id, "scalar-interrupt", self.stop_id]),
            a.ordinal,
            previous.as_of,
        ):
            raise store.Conflict("scalar interrupt anchor state binding")
        self.previous, self.last_hash, self.last_node = previous, a.frame_hash, a.node
        self.anchor_ordinal, self.anchor_hash = a.ordinal, digest
        self.chain = chain_start(digest)

    def advance_frame(self, frame: Frame) -> str:
        if frame.previous_hash != self.last_hash:
            raise store.Conflict("scalar interrupt frame predecessor")
        evidence = resolve(
            self.market,
            self.deps,
            frame,
            self.now,
            definitions=self.definitions,
            policies=self.policies,
        )
        self.state, self.last_node, result_hash = advance(
            self.market,
            self.graph,
            self.workflows,
            self.deps,
            self.state,
            self.previous,
            frame,
            self.now,
            evidence=evidence,
            definitions=self.definitions,
            policies=self.policies,
        )
        digest = canonical_sha256(frame.model_dump(mode="json"))
        if frame.reason == "ready":
            self.pool[frame.ordinal], self.hashes[frame.ordinal] = evidence, digest
        self.previous, self.last_hash = frame, digest
        self.chain = chain_next(self.chain, frame.ordinal, digest, result_hash)
        return result_hash

    def seal(self, result_hash: str) -> None:
        frame, node = self.previous, self.last_node
        assert frame is not None and node is not None and self.last_hash is not None
        if frame.ordinal % CHECKPOINT_INTERVAL or node.effective == Truth.TRUE:
            return
        if frame.ordinal - self.anchor_ordinal != CHECKPOINT_INTERVAL or node.value is not None:
            raise store.Conflict("scalar interrupt checkpoint boundary")
        packed = checkpoint.pack(
            self.graph, self.definitions, self.state, self.pool, self.workflows
        )
        refs = {link.ordinal for link in packed.links}
        pool = {i: self.pool[i] for i in refs}
        if (
            len(refs) > MAX_CHECKPOINT_REFS
            or checkpoint.unpack(self.graph, self.definitions, packed, pool, self.workflows)
            != self.state
        ):
            raise store.Conflict("scalar interrupt checkpoint roundtrip")
        anchor = Anchor(
            run_id=self.run_id,
            stop_id=self.stop_id,
            ordinal=frame.ordinal,
            previous_ordinal=self.anchor_ordinal,
            previous_hash=self.anchor_hash,
            segment_hash=self.chain,
            frame_hash=self.last_hash,
            result_hash=result_hash,
            state=packed,
            reference_hashes={i: self.hashes[i] for i in refs},
            node=node,
        )
        raw = anchor.model_dump(mode="json")
        digest = canonical_sha256(raw)
        self.mode.execute(
            "INSERT INTO workflow.committed_scalar_interrupt_anchors "
            "(run_id,stop_id,ordinal,anchor,anchor_hash) VALUES (%s,%s,%s,%s,%s)",
            (self.run_id, self.stop_id, frame.ordinal, Jsonb(raw), digest),
        )
        self.anchor_ordinal, self.anchor_hash = frame.ordinal, digest
        self.chain = chain_start(digest)
        self.pool, self.hashes = pool, anchor.reference_hashes

    def load(self) -> int:
        totals = self.mode.execute(
            "SELECT count(*),coalesce(max(ordinal),0) "
            "FROM workflow.committed_scalar_interrupt_history WHERE run_id=%s AND stop_id=%s",
            (self.run_id, self.stop_id),
        ).fetchone()
        assert totals is not None
        count, end = totals
        if count != end:
            raise store.Conflict("scalar interrupt history gap")
        if end > MAX_FRAMES:
            raise store.Conflict("scalar interrupt history capacity")
        latest = self.read_anchor(end)
        if latest:
            # Recompute the latest segment from its predecessor, rather than
            # trusting a cached Stop result. The older anchor is verified by
            # its chain/reference binding, as with the mixed ledger.
            prior = self.read_anchor(latest[0].ordinal - 1)
            if prior:
                self.restore(*prior)
            expected = latest[0]
            if end - self.anchor_ordinal >= 2 * CHECKPOINT_INTERVAL:
                raise store.Conflict("scalar interrupt checkpoint gap")
        else:
            expected = None
            if end > LEGACY_PREFIX_LIMIT:
                raise store.Conflict("scalar interrupt checkpoint missing")
        for start in range(self.anchor_ordinal, end, CHECKPOINT_INTERVAL):
            for row in self.rows(start, min(start + CHECKPOINT_INTERVAL, end)):
                result_hash = self.advance_frame(self.checked(row))
                if result_hash != row[4] or (
                    self.last_node is not None and self.last_node.effective == Truth.TRUE
                ):
                    raise store.Conflict(
                        "scalar interrupt historical result mismatch or unstopped run"
                    )
                if expected is not None and row[0] == expected.ordinal:
                    # Check the entire anchor against independently replayed
                    # control, original refs and last result before reuse.
                    packed = checkpoint.pack(
                        self.graph, self.definitions, self.state, self.pool, self.workflows
                    )
                    refs = {link.ordinal for link in packed.links}
                    if (
                        expected.previous_ordinal != self.anchor_ordinal
                        or expected.previous_hash != self.anchor_hash
                        or expected.segment_hash != self.chain
                        or expected.frame_hash != self.last_hash
                        or expected.result_hash != result_hash
                        or expected.state != packed
                        or expected.reference_hashes != {i: self.hashes[i] for i in refs}
                        or expected.node != self.last_node
                        or len(refs) > MAX_CHECKPOINT_REFS
                    ):
                        raise store.Conflict("scalar interrupt checkpoint replay mismatch")
                    assert latest is not None
                    self.anchor_ordinal, self.anchor_hash = expected.ordinal, latest[1]
                    self.chain = chain_start(latest[1])
                    self.pool = {i: self.pool[i] for i in refs}
                    self.hashes = expected.reference_hashes
                    expected = None
                else:
                    self.seal(result_hash)
        if expected is not None:
            raise store.Conflict("scalar interrupt checkpoint not replayed")
        return int(end)


def poll(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    run_id: str,
    auth_version: int,
    authority: str,
    capture: mixed.Capture | None,
    deps: dict[str, tuple[str, int]],
    now: datetime,
    *,
    policies: GroupPolicies | None = None,
    include_stateless: bool = False,
    initial_enrollment: bool = False,
    receipt_hash: str | None = None,
) -> dict[str, NodeResult]:
    children = {(g.workflow_id, g.workflow_version): g for g in payload.children}
    with mode.transaction():
        results: dict[str, NodeResult] = {}
        failure: ValueError | None = None
        for stop_id, graph in stop_graphs(
            payload.graph,
            children,
            allow_scalar_stateful=True,
            allow_group_stateful=True,
            allow_temporal=True,
        ).items():
            if not include_stateless and not stateful_stop(graph, children):
                continue
            # Isolate only expected path-local proof failures. A connection,
            # SQL or unexpected programming failure still aborts the whole run.
            try:
                with mode.transaction():
                    node = poll_path(
                        mode,
                        market,
                        payload,
                        run_id,
                        auth_version,
                        authority,
                        capture,
                        deps,
                        now,
                        stop_id,
                        graph,
                        children,
                        policies,
                        initial_enrollment=initial_enrollment,
                        **({"receipt_hash": receipt_hash} if receipt_hash is not None else {}),
                    )
            except (store.Conflict, PermissionDenied, ValidationError) as exc:
                if failure is None:
                    failure = exc
                results[stop_id] = NodeResult(
                    raw=Truth.UNKNOWN,
                    effective=Truth.UNKNOWN,
                    reason="interrupt_path_unverified",
                )
                continue
            results[stop_id] = node
            if node.effective == Truth.TRUE:
                # The failed lane was rolled back; the proven terminal lane and
                # its evidence remain in the caller's transaction.
                return results
        if failure is not None:
            # Preserve the existing fail-closed error contract if no Stop is
            # proven. The enclosing savepoint rolls back even healthy advances.
            raise failure
        return results


def poll_path(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    run_id: str,
    auth_version: int,
    authority: str,
    capture: mixed.Capture | None,
    deps: dict[str, tuple[str, int]],
    now: datetime,
    stop_id: str,
    graph: Graph,
    children: dict[tuple[str, int], Graph],
    policies: GroupPolicies | None,
    *,
    initial_enrollment: bool = False,
    receipt_hash: str | None = None,
) -> NodeResult:
    if not initial_enrollment:
        proof = read_enrollment(mode, payload, run_id, auth_version, authority, now)
        if proof is not None:
            verify_enrollment_origin(proof, stop_id, first_row(mode, run_id, stop_id))
    referenced = validate_dependencies(graph, children)
    workflows = {(g.workflow_id, g.workflow_version): g for g in referenced}
    series = {
        n.config.series_id
        for g in (graph, *referenced)
        for n in g.nodes
        if isinstance(n, IndicatorNode)
    }
    required = {sid: deps[sid] for sid in series}
    keys = {
        (p.group_id, p.group_version)
        for g in (graph, *referenced)
        for n in g.nodes
        for p in group_pins(n)
    }
    definitions = {
        (g.group_id, g.version): g for g in payload.groups if (g.group_id, g.version) in keys
    }
    group_policies = {k: v for k, v in (policies or {}).items() if k in keys}
    if definitions.keys() != keys or group_policies.keys() != keys:
        raise store.Conflict("interrupt pinned group dependency mismatch")
    ledger = Ledger(
        mode,
        market,
        graph,
        workflows,
        required,
        run_id,
        stop_id,
        payload.graph.approval_hash(),
        authority,
        auth_version,
        now,
        definitions=definitions,
        policies=group_policies,
    )
    end = ledger.load()
    if initial_enrollment and end:
        raise store.Conflict("interrupt enrollment history already exists")
    previous, last_hash, last_node = ledger.previous, ledger.last_hash, ledger.last_node
    refs = {}
    group_refs: dict[tuple[str, int], groups.Frame] = {}
    if capture is not None:
        ready_ids = {o.series_id for o in capture.observations}
        for ref in capture.evidence:
            sid = ref.get("series_id")
            if sid in required and sid in ready_ids:
                refs[sid] = sequence.ScalarRef.model_validate(
                    {k: ref[k] for k in sequence.ScalarRef.model_fields}
                )
        for key, definition in definitions.items():
            candidates = [
                ref
                for ref in capture.evidence
                if ref.get("group_checksum") == definition.checksum()
            ]
            ready = [s for s in capture.snapshots if (s.group_id, s.version) == key]
            if len(candidates) > 1 or len(ready) > 1:
                raise store.Conflict("duplicate interrupt group evidence")
            if candidates and ready:
                group_refs[key] = groups.Frame.model_validate(candidates[0])
    reason: Literal["ready", "unknown", "clock"] = (
        "ready" if refs.keys() == series and group_refs.keys() == keys else "unknown"
    )
    if reason == "unknown":
        refs = {}
        group_refs = {}
    group_frames = tuple(group_refs[k] for k in sorted(group_refs))
    if previous is not None:
        if now < previous.as_of:
            raise store.Conflict("scalar interrupt time regression")
        same = (
            previous.refs == refs
            and (previous.reason == reason or (previous.reason == "clock" and reason == "ready"))
            and group_identity(previous.groups) == group_identity(group_frames)
        )
        if same and reason == "ready" and speed_expired(previous, group_frames):
            # An expired speed prior is not a fresh market achievement.
            # Persist an uncertainty fence rather than reuse cached FALSE.
            reason, refs, group_frames = "unknown", {}, ()
            same = False
        crossed = boundary(graph, ledger.state, now)[2]
        due = (
            same
            and reason == "ready"
            and not crossed
            and temporal_graph(graph, workflows)
            and clock.needed(graph, ledger.state, now, invalidate=False, workflows=workflows)
        )
        if now == previous.as_of or (same and not crossed and not due):
            assert last_node is not None
            if now == previous.as_of and not same:
                raise store.Conflict("scalar interrupt conflicting same-time snapshot")
            return last_node
        if due:
            reason = "clock"
    if end >= MAX_FRAMES:
        raise store.Conflict("scalar interrupt history capacity")
    current = Frame(
        run_id=run_id,
        stop_id=stop_id,
        ordinal=end + 1,
        as_of=now,
        approval_hash=payload.graph.approval_hash(),
        authority_hash=authority,
        auth_version=auth_version,
        refs=refs,
        reason=reason,
        previous_hash=last_hash,
        groups=group_frames,
        receipt_hash=receipt_hash,
    )
    current = attach_speed(
        graph,
        workflows,
        previous,
        current,
        gap=discontinuity(graph, ledger.state, previous, current, required),
    )
    current = current.model_copy(
        update={
            "coverage": coverage_for(graph, ledger.state, previous, current, required),
        }
    )
    result_hash = ledger.advance_frame(current)
    node = ledger.last_node
    assert node is not None
    raw = current.model_dump(mode="json")
    mode.execute(
        "INSERT INTO workflow.committed_scalar_interrupt_history "
        "(run_id,stop_id,ordinal,as_of,frame,frame_hash,result_hash) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (run_id, stop_id, current.ordinal, now, Jsonb(raw), canonical_sha256(raw), result_hash),
    )
    ledger.seal(result_hash)
    return node


def terminal_links(
    mode: Connection[Any], run_id: str, results: dict[str, NodeResult], now: datetime
) -> dict[str, dict[str, Any]]:
    """Bind a newly achieved stateful Stop to its immutable terminal frame."""
    links = {}
    for stop_id, node in results.items():
        if node.effective != Truth.TRUE:
            continue
        row = mode.execute(
            "SELECT ordinal,as_of,frame_hash,result_hash "
            "FROM workflow.committed_scalar_interrupt_history "
            "WHERE run_id=%s AND stop_id=%s ORDER BY ordinal DESC LIMIT 1",
            (run_id, stop_id),
        ).fetchone()
        if row is None or row[1] != now:
            raise store.Conflict("scalar interrupt terminal evidence missing")
        links[stop_id] = {"ordinal": row[0], "frame_hash": row[2], "result_hash": row[3]}
    return links

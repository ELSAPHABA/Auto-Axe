"""Bounded independent original-reference replay for scalar stateful Stop paths.

No persisted numerical memory. Reference-only anchors and a bounded suffix
are verified under the mode run lock before admitting another observation.
"""

from datetime import datetime
from typing import Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb

from autoaxe.domain import workflow_mixed_checkpoint as checkpoint
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.workflow_committed_actions import stateful_stop, stop_graphs
from autoaxe.domain.workflow_committed_clock import boundary
from autoaxe.domain.workflow_core import (
    CommittedMixedEvaluation,
    Graph,
    Hash,
    IndicatorNode,
    NodeResult,
    RunState,
    Truth,
    evaluate,
    validate_dependencies,
)
from autoaxe.infrastructure import workflow_mixed_preview as mixed
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied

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
    reason: Literal["ready", "unknown"]
    previous_hash: Hash | None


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


def resolve(
    market: Connection[Any], deps: dict[str, tuple[str, int]], frame: Frame, now: datetime
) -> checkpoint.Evidence:
    if (
        frame.as_of > now
        or (frame.reason == "ready" and frame.refs.keys() != deps.keys())
        or (frame.reason == "unknown" and frame.refs)
        or any(ref.series_id != sid for sid, ref in frame.refs.items())
    ):
        raise store.Conflict("scalar interrupt source binding")
    return (
        tuple(
            sequence.scalar_value(market, ref, *deps[sid], frame.as_of, now)
            for sid, ref in sorted(frame.refs.items())
        ),
        (),
    )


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
) -> tuple[RunState, NodeResult, str]:
    if (
        frame.as_of > now
        or (frame.reason == "ready" and frame.refs.keys() != deps.keys())
        or (frame.reason == "unknown" and frame.refs)
        or (previous is not None and frame.as_of <= previous.as_of)
    ):
        raise store.Conflict("scalar interrupt frame integrity")
    observations, snapshots = resolve(market, deps, frame, now) if evidence is None else evidence
    if snapshots or len(observations) != len(frame.refs):
        raise store.Conflict("scalar interrupt source binding")
    if previous is not None:
        gap = previous.reason != "ready" or frame.reason != "ready"
        if not gap:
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
        gap |= boundary(graph, state, frame.as_of)[2]
        if gap:
            state = state.model_copy(update={"memory": {}, "children": {}})
    digest = canonical_sha256(frame.model_dump(mode="json"))
    result = evaluate(
        graph,
        state,
        CommittedMixedEvaluation(
            event_id=digest,
            evaluation_at=frame.as_of,
            observations=observations,
            snapshots=(),
        ),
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
            evidence = resolve(self.market, self.deps, frame, self.now)
            if i in refs:
                if frame.reason != "ready" or row[3] != a.reference_hashes[i]:
                    raise store.Conflict("scalar interrupt anchor reference binding")
                self.pool[i], self.hashes[i] = evidence, row[3]
        self.state = checkpoint.unpack(self.graph, {}, a.state, self.pool, self.workflows)
        assert previous is not None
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
        evidence = resolve(self.market, self.deps, frame, self.now)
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
        packed = checkpoint.pack(self.graph, {}, self.state, self.pool, self.workflows)
        refs = {link.ordinal for link in packed.links}
        pool = {i: self.pool[i] for i in refs}
        if (
            len(refs) > MAX_CHECKPOINT_REFS
            or checkpoint.unpack(self.graph, {}, packed, pool, self.workflows) != self.state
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
                    packed = checkpoint.pack(self.graph, {}, self.state, self.pool, self.workflows)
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
) -> dict[str, NodeResult]:
    children = {(g.workflow_id, g.workflow_version): g for g in payload.children}
    results = {}
    for stop_id, graph in stop_graphs(payload.graph, children, allow_scalar_stateful=True).items():
        if not stateful_stop(graph, children):
            continue
        referenced = validate_dependencies(graph, children)
        workflows = {(g.workflow_id, g.workflow_version): g for g in referenced}
        series = {
            n.config.series_id
            for g in (graph, *referenced)
            for n in g.nodes
            if isinstance(n, IndicatorNode)
        }
        required = {sid: deps[sid] for sid in series}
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
        )
        end = ledger.load()
        previous, last_hash, last_node = ledger.previous, ledger.last_hash, ledger.last_node
        refs = {}
        if capture is not None:
            ready_ids = {o.series_id for o in capture.observations}
            for ref in capture.evidence:
                sid = ref.get("series_id")
                if sid in required and sid in ready_ids:
                    refs[sid] = sequence.ScalarRef.model_validate(
                        {k: ref[k] for k in sequence.ScalarRef.model_fields}
                    )
        reason: Literal["ready", "unknown"] = "ready" if refs.keys() == series else "unknown"
        if reason == "unknown":
            refs = {}
        if previous is not None:
            if now < previous.as_of:
                raise store.Conflict("scalar interrupt time regression")
            if now == previous.as_of or (
                previous.refs == refs
                and previous.reason == reason
                and not boundary(graph, ledger.state, now)[2]
            ):
                assert last_node is not None
                if now == previous.as_of and (previous.refs != refs or previous.reason != reason):
                    raise store.Conflict("scalar interrupt conflicting same-time snapshot")
                results[stop_id] = last_node
                continue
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
        results[stop_id] = node
        if node.effective == Truth.TRUE:
            # The remaining paths need not advance once this run must stop.
            break
    return results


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

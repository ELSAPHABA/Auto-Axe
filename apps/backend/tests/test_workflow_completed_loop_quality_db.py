"""A completed ordinary Loop retains its checkpoint without reusing old source proof."""

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_member_quorum_db import group_and_clock_ledgers
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import (
    Evaluation,
    EvaluationResult,
    Graph,
    NodeResult,
    Observation,
    RunState,
    Truth,
)

T = datetime(2026, 11, 27, 15, tzinfo=UTC)
SERIES = "s271-fixture-level"
RUN = "s271-completed-loop"
TIMEOUT = 5


def definitions():
    common = {"workflow_version": 1, "reset_policy": {"calendar_version": XNYS_VERSION}}
    child = Graph.model_validate(
        {
            **common,
            "workflow_id": "s271-child",
            "name": "S271 pinned level condition",
            "nodes": [
                node(
                    "signal",
                    "indicator",
                    series_id=SERIES,
                    unit="index",
                    operator="GTE",
                    threshold="10",
                    trigger="level",
                    freshness_seconds=20,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "out")],
        }
    )
    root = Graph.model_validate(
        {
            **common,
            "workflow_id": "s271-parent",
            "name": "S271 completed loop with current source proof",
            "nodes": [
                node(
                    "loop",
                    "controlled_loop",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                    iterations=2,
                    timeout_seconds=TIMEOUT,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("loop", "out")],
        }
    )
    return child, root


def source(label, offset, value):
    stamp = T + timedelta(seconds=offset)
    return Observation(
        series_id=SERIES,
        observation_id=f"s271-original-{label}",
        unit="index",
        value=value,
        source_event_at=stamp,
        available_at=stamp,
        quality="fixture",
    )


@pytest.mark.integration
def test_ordinary_completed_loop_retains_checkpoint_but_requires_current_proof(sequence_owner):
    owner, app, mode = sequence_owner
    child, root = definitions()
    records, versions = {}, []
    for graph in (child, root):
        data = graph.model_dump(mode="json")
        record = {"data": data, "approval_hash": graph.approval_hash()}
        address = ROOT + "/workflows/" + graph.workflow_id
        saved = owner.put(address, json={"expected_version": 0, "definition": data})
        assert (saved.status_code, saved.json()) == (200, record)
        records[address] = record
        versions.append((graph.workflow_id, 1, record["approval_hash"], data))
    root_record = records[ROOT + "/workflows/" + root.workflow_id]
    pin = {"graph": root_record["data"], "children": [versions[0][3]], "groups": []}
    digest = canonical_sha256(pin)

    def references():
        with psycopg.connect(app) as conn:
            return conn.execute(
                "SELECT workflow_id,workflow_version,child_id,child_version "
                "FROM control.workflow_references"
            ).fetchall()

    link = [(root.workflow_id, 1, child.workflow_id, 1)]
    assert references() == link
    path = ROOT + "/dry-runs/" + RUN
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": root.workflow_id,
            "workflow_version": 1,
            "approval_hash": root_record["approval_hash"],
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=RUN).model_dump(mode="json"),
    )

    p, q, f, r = (
        source(label, offset, value)
        for label, offset, value in (("P", 0, "11"), ("Q", 1, "11"), ("F", 5, "9"), ("R", 7, "9"))
    )
    p_hash, q_hash = (canonical_sha256([sample.observation_id]) for sample in (p, q))
    steps = (
        (0, p, 1, Truth.TRUE, Truth.FALSE),
        (1, q, 2, Truth.TRUE, Truth.TRUE),
        (TIMEOUT, f, 2, Truth.FALSE, Truth.TRUE),
        (TIMEOUT + 1, None, 2, Truth.UNKNOWN, Truth.UNKNOWN),
        (TIMEOUT + 2, r, 2, Truth.FALSE, Truth.TRUE),
    )
    invocation = canonical_sha256([RUN, 0, "loop", "s271-e1"])
    final_child_id = canonical_sha256([invocation, 1])
    key = canonical_sha256(["series", SERIES])
    watermarks = {}
    rows, results, commits, audit = [], [], [], []
    for seq, (offset, sample, stage, raw_truth, effective) in enumerate(steps, 1):
        at = T + timedelta(seconds=offset)
        assert in_regular_session(at, XNYS_VERSION)
        current = ()
        if sample is not None:
            assert sample.source_event_at == sample.available_at == at
            current = (sample.observation_id,)
            watermarks[key] = (at, sample.observation_id)
        event = Evaluation(
            event_id=f"s271-e{seq}",
            evaluation_at=at,
            observations=(sample,) if sample is not None else (),
        )
        body = event.model_dump(mode="json")
        reply = owner.post(path + "/evaluate", json=body)
        assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
        result = reply.json()
        actual = EvaluationResult.model_validate(result)
        state = actual.state
        assert (state.run_id, state.evaluation_seq, state.evaluation_at, state.reset_epoch) == (
            RUN,
            seq,
            at,
            0,
        )
        assert not any(
            (
                state.stopped,
                state.pending,
                state.emitted,
                state.refresh_attempted,
                state.action_activations,
            )
        )
        assert not actual.new_intents and not actual.refresh_requests
        assert actual.source_quality_ok is (sample is not None)
        assert state.watermarks == watermarks
        assert actual.nodes == {
            "loop": NodeResult(
                raw=raw_truth,
                effective=effective,
                reason=f"loop:{stage}/2",
                hits=stage,
                input_refs=current,
            ),
            "out": NodeResult(
                raw=effective,
                effective=effective,
                reason="condition_result",
                input_refs=current,
            ),
        }
        assert set(state.memory) == {"loop"}
        memory = state.memory["loop"]
        assert (memory.stage, memory.since, memory.loop_invocation, memory.loop_seen_refs) == (
            stage,
            T,
            invocation,
            (p_hash,) if stage == 1 else (p_hash, q_hash),
        )

        if seq == 1:
            assert not state.children
        else:
            assert set(state.children) == {"loop"}
            inner = state.children["loop"]
            assert (inner.run_id, inner.evaluation_seq, inner.evaluation_at, inner.reset_epoch) == (
                final_child_id,
                1,
                T + timedelta(seconds=1),
                0,
            )
            assert inner.cycle == state.cycle and not inner.children
            assert inner.watermarks == {key: (q.source_event_at, q.observation_id)}
            assert not any(
                (
                    inner.stopped,
                    inner.pending,
                    inner.emitted,
                    inner.refresh_attempted,
                    inner.action_activations,
                )
            )
            assert set(inner.memory) == {"signal"}
            signal = inner.memory["signal"]
            assert (signal.last_raw, signal.last_value, signal.last_ref) == (
                Truth.TRUE,
                "11",
                q_hash,
            )
            if seq > 2:
                # Later current checks affect the reply, not the saved completed body.
                frozen = results[1]["state"]
                assert result["state"]["memory"] == frozen["memory"]
                assert result["state"]["children"] == frozen["children"]
        if sample is None:
            assert body["observations"] == []
            assert state.watermarks == {key: (f.source_event_at, f.observation_id)}
            assert state.evaluation_at - q.source_event_at < timedelta(seconds=20)
        else:
            audit.append((RUN, sample.observation_id, canonical_sha256(body["observations"][0])))

        results.append(result)
        rows.append((RUN, event.event_id, seq, canonical_sha256(body), body, result))
        assert len(audit) == seq - int(seq >= 4)
        durable = sequence_ledger(app, mode)
        assert durable == (
            [(child.workflow_id, OWNER, 1), (root.workflow_id, OWNER, 1)],
            versions,
            [(RUN, OWNER, root.workflow_id, 1, "imported", pin, digest)],
            [(RUN, OWNER, root.workflow_id, 1, digest, pin, result["state"], seq, False)],
            rows,
            sorted(audit),
            (0, 0, 0, 0, 0),
        )
        aux = group_and_clock_ledgers(app, mode)
        assert aux[:4] == ([], [], [], (0, 0)) and aux[5] == (0, 0, 0)
        assert aux[4][:-1] == commits and len(aux[4]) == seq
        assert aux[4][-1][:3] == rows[-1][:3] and aux[4][-1][3] is not None
        commits = aux[4]

    for address, expected in records.items():
        pinned = owner.get(address, params={"version": 1})
        assert (pinned.status_code, pinned.json()) == (200, expected)
    detail = owner.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        root_record,
        results[-1]["state"],
        results[-1],
    )
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    history = owner.get(path + "/evaluations")
    assert (history.status_code, history.headers["cache-control"], history.json()) == (
        200,
        "no-store",
        {"data": results, "next_cursor": None},
    )
    for _, _, _, _, body, result in rows:
        replay = owner.post(path + "/evaluate", json=body)
        assert (replay.status_code, replay.headers["cache-control"], replay.json()) == (
            200,
            "no-store",
            result,
        )
    assert owner.get(path + "/detail").content == detail.content
    assert owner.get(path + "/evaluations").content == history.content
    assert references() == link
    assert sequence_ledger(app, mode) == durable and group_and_clock_ledgers(app, mode) == aux

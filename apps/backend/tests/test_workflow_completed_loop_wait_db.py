"""Missing current Loop proof restarts continuous Wait without losing completed stages."""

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
SERIES = "s283-fixture-level"
RUN = "s283-completed-loop-wait"


def definitions():
    common = {"workflow_version": 1, "reset_policy": {"calendar_version": XNYS_VERSION}}
    child = Graph.model_validate(
        {
            **common,
            "workflow_id": "s283-child",
            "name": "S283 pinned level condition",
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
            "workflow_id": "s283-root",
            "name": "S283 continuous Wait after completed Loop",
            "nodes": [
                node(
                    "loop",
                    "controlled_loop",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                    iterations=2,
                    timeout_seconds=30,
                ),
                node("wait", "wait", seconds=2),
                node("out", "condition_result"),
            ],
            "edges": [edge("loop", "wait"), edge("wait", "out")],
        }
    )
    return child, root


def source(label, ms, value):
    stamp = T + timedelta(milliseconds=ms)
    return Observation(
        series_id=SERIES,
        observation_id=f"s283-original-{label}",
        unit="index",
        value=value,
        source_event_at=stamp,
        available_at=stamp,
        quality="fixture",
    )


@pytest.mark.integration
def test_ordinary_completed_loop_wait_restarts_after_missing_current_proof(sequence_owner):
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

    p, q, f = source("P", 0, "11"), source("Q", 1000, "11"), source("F", 3000, "9")
    p_hash, q_hash = (canonical_sha256([sample.observation_id]) for sample in (p, q))
    first_since, resumed_since = T + timedelta(seconds=1), T + timedelta(seconds=3)
    assert first_since + timedelta(seconds=2) == resumed_since
    hi, low, unknown = Truth.TRUE, Truth.FALSE, Truth.UNKNOWN
    steps = (
        (0, p, hi, low, low, None, 1),
        (1000, q, hi, hi, low, first_since, 2),
        (2000, None, unknown, unknown, unknown, None, 2),
        (3000, f, low, hi, low, resumed_since, 3),
        (4999, f, low, hi, low, resumed_since, 3),
        (5000, f, low, hi, hi, resumed_since, 3),
    )
    inv = canonical_sha256([RUN, 0, "loop", "s283-e1"])
    child_id = canonical_sha256([inv, 1])
    mark = canonical_sha256(["series", SERIES])
    watermarks, audit = {}, {}
    rows, results, commits = [], [], []
    for seq, (ms, sample, loop_raw, loop_now, wait_now, since, audit_count) in enumerate(steps, 1):
        at = T + timedelta(milliseconds=ms)
        assert in_regular_session(at, XNYS_VERSION) and at - T < timedelta(seconds=30)
        evidence = ()
        if sample is not None:
            stamp = sample.source_event_at
            assert stamp is not None and stamp == sample.available_at <= at
            assert at - stamp < timedelta(seconds=20)
            evidence = (sample.observation_id,)
            watermarks[mark] = (stamp, sample.observation_id)
        event = Evaluation(
            event_id=f"s283-e{seq}",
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
                state.stop_reason,
                state.pending,
                state.emitted,
                state.refresh_attempted,
                state.action_activations,
            )
        )
        assert not actual.refresh_requests and not actual.new_intents
        assert actual.source_quality_ok is (sample is not None)
        assert state.watermarks == watermarks

        stage = min(seq, 2)
        assert actual.nodes == {
            "loop": NodeResult(
                raw=loop_raw,
                effective=loop_now,
                reason=f"loop:{stage}/2",
                hits=stage,
                input_refs=evidence,
            ),
            "wait": NodeResult(
                raw=loop_now, effective=wait_now, reason="wait", input_refs=evidence
            ),
            "out": NodeResult(
                raw=wait_now, effective=wait_now, reason="condition_result", input_refs=evidence
            ),
        }
        assert set(state.memory) == {"loop", "wait"}
        loop, wait = (state.memory[key] for key in ("loop", "wait"))
        assert (loop.stage, loop.since, loop.loop_invocation, loop.loop_seen_refs) == (
            stage,
            T,
            inv,
            (p_hash,) if stage == 1 else (p_hash, q_hash),
        )
        assert (wait.since, wait.last_raw) == (since, loop_now)
        if seq == 1:
            assert not state.children
        else:
            assert set(state.children) == {"loop"}
            inner = state.children["loop"]
            assert (inner.run_id, inner.evaluation_seq, inner.evaluation_at, inner.reset_epoch) == (
                child_id,
                1,
                first_since,
                0,
            )
            assert inner.cycle == state.cycle and not inner.children
            assert inner.watermarks == {mark: (first_since, q.observation_id)}
            assert set(inner.memory) == {"signal"}
            signal = inner.memory["signal"]
            assert (signal.last_raw, signal.last_value, signal.last_ref) == (hi, "11", q_hash)
            if seq > 2:
                # Rechecking current proof never promotes a transient body over the frozen one.
                frozen = results[1]["state"]
                assert result["state"]["children"] == frozen["children"]
                assert result["state"]["memory"]["loop"] == frozen["memory"]["loop"]

        if seq == 3:
            assert body["observations"] == [] and at - first_since == timedelta(seconds=1)
        if seq > 4:
            assert body["observations"] == rows[3][4]["observations"]
            assert at - resumed_since == timedelta(milliseconds=1999 if seq == 5 else 2000)
        if sample is not None:
            audit[sample.observation_id] = canonical_sha256(body["observations"][0])
        assert len(audit) == audit_count

        results.append(result)
        rows.append((RUN, event.event_id, seq, canonical_sha256(body), body, result))
        durable = sequence_ledger(app, mode)
        assert durable == (
            [(child.workflow_id, OWNER, 1), (root.workflow_id, OWNER, 1)],
            versions,
            [(RUN, OWNER, root.workflow_id, 1, "imported", pin, digest)],
            [(RUN, OWNER, root.workflow_id, 1, digest, pin, result["state"], seq, False)],
            rows,
            [(RUN, ref, hash_) for ref, hash_ in sorted(audit.items())],
            (0, 0, 0, 0, 0),
        )
        aux = group_and_clock_ledgers(app, mode)
        assert aux[:4] == ([], [], [], (0, 0)) and aux[5] == (0, 0, 0)
        assert len(aux[4]) == seq and aux[4][:-1] == commits
        assert aux[4][-1][:3] == rows[-1][:3] and aux[4][-1][3] is not None
        if commits:
            assert commits[-1][3] < aux[4][-1][3]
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

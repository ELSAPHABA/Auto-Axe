"""Deactivating a pinned child discards its latch, even on same-node re-entry."""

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
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState, evaluate

T = datetime(2026, 11, 27, 15, tzinfo=UTC)
RUN = "s260-child-reentry"


def definitions():
    common = {"workflow_version": 1, "reset_policy": {"calendar_version": XNYS_VERSION}}

    def source(name, trigger):
        return node(
            name,
            "indicator",
            series_id=f"s260-{name}",
            unit="index",
            operator="GTE",
            threshold="10",
            trigger=trigger,
            freshness_seconds=20,
        )

    child = Graph.model_validate(
        {
            **common,
            "workflow_id": "s260-child",
            "name": "S260 reusable crossing and relative latch",
            "nodes": [
                source("signal", "cross_up"),
                node("hold", "latch", hits=1, expires_seconds=30),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "hold"), edge("hold", "out")],
        }
    )
    parent = Graph.model_validate(
        {
            **common,
            "workflow_id": "s260-parent",
            "name": "S260 same node re-entry",
            "nodes": [
                source("guard", "level"),
                node(
                    "call",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("guard", "call", target_port="activation"), edge("call", "out")],
        }
    )
    return child, parent


def source(name, number, offset, value):
    stamp = T + timedelta(seconds=offset)
    return Observation(
        series_id=f"s260-{name}",
        observation_id=f"s260-{name}-{number}",
        unit="index",
        value=value,
        source_event_at=stamp,
        available_at=stamp,
        quality="fixture",
    )


@pytest.mark.integration
def test_ordinary_same_child_reentry_cannot_inherit_latch(sequence_owner):
    owner, app, dry = sequence_owner
    child, parent = definitions()
    records, versions = {}, []
    for graph in (child, parent):
        payload = graph.model_dump(mode="json")
        record = {"data": payload, "approval_hash": graph.approval_hash()}
        url = ROOT + "/workflows/" + graph.workflow_id
        saved = owner.put(url, json={"expected_version": 0, "definition": payload})
        assert (saved.status_code, saved.json()) == (200, record)
        records[url] = record
        versions.append((graph.workflow_id, 1, record["approval_hash"], payload))
    parent_record = records[ROOT + "/workflows/" + parent.workflow_id]
    pin = {"graph": versions[1][3], "children": [versions[0][3]], "groups": []}
    pin_hash = canonical_sha256(pin)

    def references():
        with psycopg.connect(app) as conn:
            return conn.execute(
                "SELECT workflow_id,workflow_version,child_id,child_version "
                "FROM control.workflow_references"
            ).fetchall()

    assert references() == [(parent.workflow_id, 1, child.workflow_id, 1)]
    path = ROOT + "/dry-runs/" + RUN
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": parent.workflow_id,
            "workflow_version": 1,
            "approval_hash": parent_record["approval_hash"],
        },
    )
    prior = RunState(run_id=RUN)
    assert (started.status_code, started.json()) == (200, prior.model_dump(mode="json"))
    g1, g2, g3 = (
        source("guard", 1, 0, "11"),
        source("guard", 2, 2, "9"),
        source("guard", 3, 3, "11"),
    )
    p, h, q, k = (
        source("signal", 1, 0, "9"),
        source("signal", 2, 1, "11"),
        source("signal", 3, 4, "9"),
        source("signal", 4, 5, "11"),
    )
    steps = (
        (g1, p, "UNKNOWN", 1),
        (g1, h, "TRUE", 2),
        (g2, h, "SKIPPED", None),
        (g3, h, "UNKNOWN", 1),
        (g3, q, "FALSE", 2),
        (g3, k, "TRUE", 3),
    )
    child_id = canonical_sha256([RUN, "call"])
    rows, results, commits = [], [], []
    raw_refs = {}
    for seq, (guard, signal, truth, inner_seq) in enumerate(steps, 1):
        at = T + timedelta(seconds=seq - 1)
        for sample in (guard, signal):
            stamp = sample.source_event_at
            assert stamp is not None and stamp <= sample.available_at <= at
            assert 0 <= (at - stamp).total_seconds() < 20
            assert in_regular_session(stamp, XNYS_VERSION)
        assert in_regular_session(at, XNYS_VERSION)
        event = Evaluation(event_id=f"s260-e{seq}", evaluation_at=at, observations=(guard, signal))
        raw = event.model_dump(mode="json")
        response = owner.post(path + "/evaluate", json=raw)
        assert (response.status_code, response.headers["cache-control"]) == (200, "no-store")
        result = response.json()
        state = RunState.model_validate(result["state"])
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
        assert result["new_intents"] == result["refresh_requests"] == []
        off = seq == 3
        assert result["source_quality_ok"] is not off
        assert state.watermarks == {
            canonical_sha256(["series", s.series_id]): (s.source_event_at, s.observation_id)
            for s in (guard, signal)
        }
        guard_node, call, terminal = (result["nodes"][name] for name in ("guard", "call", "out"))
        assert (guard_node["raw"], guard_node["effective"], guard_node["input_refs"]) == (
            "FALSE" if off else "TRUE",
            "FALSE" if off else "TRUE",
            [guard.observation_id],
        )
        proof = [] if off else [signal.observation_id]
        assert (call["raw"], call["effective"], call["reason"], call["input_refs"]) == (
            truth,
            truth,
            "inactive" if off else "child:condition_result",
            proof,
        )
        assert (
            terminal["raw"],
            terminal["effective"],
            terminal["reason"],
            terminal["input_refs"],
        ) == (truth, truth, "unselected_path" if off else "condition_result", proof)

        # Child-node detail is reconstructed from the exact committed parent pre-state and pin.
        trace = {}
        rebuilt = evaluate(
            parent, prior, event, workflows={(child.workflow_id, 1): child}, invocation_trace=trace
        )
        assert rebuilt.model_dump(mode="json") == result
        if off:
            assert not state.children and not trace
        else:
            assert set(state.children) == {"call"} and set(trace) == {("call",)}
            inner = state.children["call"]
            actual_child = trace[("call",)]
            assert actual_child.state == inner and actual_child.source_quality_ok
            assert (inner.run_id, inner.evaluation_seq, inner.evaluation_at, inner.reset_epoch) == (
                child_id,
                inner_seq,
                at,
                0,
            )
            assert inner.watermarks == {
                canonical_sha256(["series", signal.series_id]): (
                    signal.source_event_at,
                    signal.observation_id,
                )
            }
            hits = 1 if seq in (2, 6) else 0
            expiry = at + timedelta(seconds=30) if hits else None
            sig, latch, end = (actual_child.nodes[name] for name in ("signal", "hold", "out"))
            assert (sig.raw, sig.effective, sig.reason, sig.input_refs, sig.value) == (
                truth,
                truth,
                "evaluated",
                tuple(proof),
                signal.value,
            )
            assert (latch.raw, latch.effective, latch.reason, latch.input_refs, latch.hits) == (
                truth,
                truth,
                "latched",
                tuple(proof),
                hits,
            )
            assert (end.raw, end.effective, end.input_refs) == (truth, truth, tuple(proof))
            hold = inner.memory["hold"]
            assert (hold.hits, hold.expires, hold.last_ref) == (
                hits,
                expiry,
                canonical_sha256(proof) if hits else None,
            )
            if expiry is not None:
                assert expiry > T + timedelta(seconds=5)
        if seq in (3, 4):
            assert raw["observations"][1] == rows[1][4]["observations"][1]
        prior = state

        results.append(result)
        rows.append((RUN, event.event_id, seq, canonical_sha256(raw), raw, result))
        for item in raw["observations"]:
            raw_refs[item["observation_id"]] = canonical_sha256(item)
        durable = sequence_ledger(app, dry)
        assert durable == (
            [(child.workflow_id, OWNER, 1), (parent.workflow_id, OWNER, 1)],
            versions,
            [(RUN, OWNER, parent.workflow_id, 1, "imported", pin, pin_hash)],
            [(RUN, OWNER, parent.workflow_id, 1, pin_hash, pin, result["state"], seq, False)],
            rows,
            [(RUN, ref, hash_) for ref, hash_ in sorted(raw_refs.items())],
            (0, 0, 0, 0, 0),
        )
        aux = group_and_clock_ledgers(app, dry)
        assert aux[:4] == ([], [], [], (0, 0)) and aux[5] == (0, 0, 0)
        assert len(aux[4]) == seq and aux[4][:-1] == commits
        assert aux[4][-1][:3] == rows[-1][:3] and aux[4][-1][3] is not None
        commits = aux[4]
    assert len(raw_refs) == 7

    for url, record in records.items():
        stored = owner.get(url, params={"version": 1})
        assert (stored.status_code, stored.json()) == (200, record)
    detail = owner.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        parent_record,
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
    assert references() == [(parent.workflow_id, 1, child.workflow_id, 1)]
    assert sequence_ledger(app, dry) == durable and group_and_clock_ledgers(app, dry) == aux

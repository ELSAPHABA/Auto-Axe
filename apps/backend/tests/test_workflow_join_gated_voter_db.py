"""Ordinary pinned Join ALL distinguishes skipped, unevaluated and false voters."""

from datetime import UTC, datetime, timedelta

import pytest
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_member_quorum_db import group_and_clock_ledgers
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState

T = datetime(2026, 11, 27, 15, tzinfo=UTC)
TTL = 5


def gated_join_graph():
    return Graph.model_validate(
        {
            "workflow_id": "s263-gated-join-all",
            "workflow_version": 1,
            "name": "S263 Join ALL with an independently gated voter",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *(
                    node(
                        name,
                        "indicator",
                        series_id=f"s263-{name}",
                        unit="index",
                        operator="GTE",
                        threshold="10",
                        trigger="level",
                        freshness_seconds=TTL,
                    )
                    for name in ("left", "gate", "right")
                ),
                node("join", "join", policy="ALL"),
                node("out", "condition_result"),
            ],
            "edges": [
                edge("gate", "right", "result", "activation"),
                edge("left", "join"),
                edge("right", "join"),
                edge("join", "out"),
            ],
        }
    )


def observation(name, offset, value):
    at = T + timedelta(seconds=offset)
    return Observation(
        series_id=f"s263-{name}",
        observation_id=f"s263-{name}-{offset}",
        unit="index",
        value=value,
        source_event_at=at,
        available_at=at,
        quality="fixture",
    )


@pytest.mark.integration
def test_ordinary_join_all_excludes_only_skipped_voter(sequence_owner):
    owner, app, mode = sequence_owner
    graph = gated_join_graph()
    definition = graph.model_dump(mode="json")
    approval = graph.approval_hash()
    record = {"data": definition, "approval_hash": approval}
    workflow_path = ROOT + "/workflows/" + graph.workflow_id
    saved = owner.put(workflow_path, json={"expected_version": 0, "definition": definition})
    assert (saved.status_code, saved.json()) == (200, record)
    pin = {"graph": definition, "children": [], "groups": []}
    digest = canonical_sha256(pin)
    run_id = "s263-ordinary"
    path = ROOT + "/dry-runs/" + run_id
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": run_id,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": approval,
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=run_id).model_dump(mode="json"),
    )

    left, right = observation("left", 0, "11"), observation("right", 0, "9")
    low, high = observation("gate", 0, "9"), observation("gate", 2, "11")
    steps = (
        (low, "FALSE", "SKIPPED", "TRUE", True),
        (None, "UNKNOWN", "UNEVALUATED", "UNKNOWN", False),
        (high, "TRUE", "FALSE", "FALSE", True),
    )
    rows, results, commits = [], [], []
    raw_refs, watermarks = {}, {}
    for seq, (gate, gate_truth, right_truth, joined, quality) in enumerate(steps, 1):
        offset = seq - 1
        at = T + timedelta(seconds=offset)
        assert in_regular_session(at, XNYS_VERSION)
        # Constant, eligible L and R; even G's old FALSE would still be fresh if present.
        assert 0 <= offset <= TTL and left.source_event_at == right.source_event_at == T
        assert low.source_event_at == T
        if gate is not None:
            assert gate.source_event_at == gate.available_at == at
        event = Evaluation(
            event_id=f"s263-e{seq}",
            evaluation_at=at,
            # Submit R before L; proof order follows the definition, not this payload.
            observations=(right, left) if gate is None else (right, gate, left),
        )
        body = event.model_dump(mode="json")
        response = owner.post(path + "/evaluate", json=body)
        assert (response.status_code, response.headers["cache-control"]) == (200, "no-store")
        result = response.json()
        state = result["state"]
        assert (
            state["run_id"],
            state["evaluation_seq"],
            state["evaluation_at"],
            state["reset_epoch"],
            state["stopped"],
        ) == (run_id, seq, body["evaluation_at"], 0, False)
        assert not any(
            state.get(key)
            for key in ("children", "pending", "emitted", "refresh_attempted", "action_activations")
        )
        assert result["new_intents"] == result["refresh_requests"] == []
        assert result["source_quality_ok"] is quality

        left_refs = [left.observation_id]
        right_refs = [right.observation_id] if seq == 3 else []
        gate_refs = [gate.observation_id] if gate is not None else []
        joined_refs = left_refs + right_refs
        expected = {
            "left": ("TRUE", "evaluated" if seq == 1 else "same_observation", left_refs, "11"),
            "gate": (
                gate_truth,
                "invalid_input" if gate is None else "evaluated",
                gate_refs,
                None if gate is None else gate.value,
            ),
            "right": (
                right_truth,
                "evaluated" if seq == 3 else "inactive",
                right_refs,
                "9" if seq == 3 else None,
            ),
            "join": (joined, "join", joined_refs, None),
            "out": (joined, "condition_result", joined_refs, None),
        }
        assert result["nodes"].keys() == expected.keys()
        for name, (truth, reason, refs, value) in expected.items():
            actual = result["nodes"][name]
            assert (
                actual["raw"],
                actual["effective"],
                actual["reason"],
                actual["input_refs"],
                actual["value"],
                actual["selected_port"],
            ) == (truth, truth, reason, refs, value, None), name

        memory = state["memory"]
        assert set(memory) == ({"left", "gate", "right"} if seq == 3 else {"left", "gate"})
        for name in memory:
            truth, _, refs, value = expected[name]
            assert (
                memory[name]["last_raw"],
                memory[name]["last_value"],
                memory[name]["last_ref"],
            ) == (truth, value, canonical_sha256(refs) if refs else None), name
        if results:
            assert memory["left"] == results[0]["state"]["memory"]["left"]

        # Preserve raw evidence independently of activation, and the missing G watermark.
        for raw in body["observations"]:
            raw_refs[raw["observation_id"]] = canonical_sha256(raw)
            watermarks[canonical_sha256(["series", raw["series_id"]])] = [
                raw["source_event_at"],
                raw["observation_id"],
            ]
        assert state["watermarks"] == watermarks
        assert len(raw_refs) == (3, 3, 4)[offset]
        results.append(result)
        rows.append((run_id, event.event_id, seq, canonical_sha256(body), body, result))
        durable = sequence_ledger(app, mode)
        assert durable == (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, approval, definition)],
            [(run_id, OWNER, graph.workflow_id, 1, "imported", pin, digest)],
            [(run_id, OWNER, graph.workflow_id, 1, digest, pin, state, seq, False)],
            rows,
            [(run_id, ref, hash_) for ref, hash_ in sorted(raw_refs.items())],
            (0, 0, 0, 0, 0),
        )
        aux = group_and_clock_ledgers(app, mode)
        assert aux[:4] == ([], [], [], (0, 0)) and aux[5] == (0, 0, 0)
        assert aux[4][:-1] == commits and len(aux[4]) == seq
        assert aux[4][-1][:3] == rows[-1][:3] and aux[4][-1][3] is not None
        commits = aux[4]

    pinned = owner.get(workflow_path, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, record)
    detail = owner.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        record,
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
    assert sequence_ledger(app, mode) == durable and group_and_clock_ledgers(app, mode) == aux

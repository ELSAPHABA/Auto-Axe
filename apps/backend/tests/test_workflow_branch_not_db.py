"""An ordinary Branch-gated NOT separates inactive, stale and proven FALSE inputs."""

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


def condition_graph():
    return Graph.model_validate(
        {
            "workflow_id": "s254-branch-not",
            "workflow_version": 1,
            "name": "S254 Branch-gated NOT",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *(
                    node(
                        name,
                        "indicator",
                        series_id=f"s254-{name}",
                        unit="index",
                        operator="GTE",
                        threshold="10",
                        trigger="level",
                        freshness_seconds=ttl,
                    )
                    for name, ttl in (("guard", 30), ("child", 5))
                ),
                node("branch", "branch"),
                node("not", "logic", operator="NOT"),
                node("out", "condition_result"),
            ],
            "edges": [
                edge("guard", "branch"),
                edge("branch", "child", "true", "activation"),
                edge("child", "not"),
                edge("not", "out"),
            ],
        }
    )


def observation(name, ordinal, offset, value):
    at = T + timedelta(seconds=offset)
    return Observation(
        series_id=f"s254-{name}",
        observation_id=f"s254-{name}-{ordinal}",
        unit="index",
        value=value,
        source_event_at=at,
        available_at=at,
        quality="fixture",
    )


@pytest.mark.integration
def test_ordinary_branch_gated_not_requires_current_false_proof(sequence_owner):
    owner, app, dry = sequence_owner
    graph = condition_graph()
    definition = graph.model_dump(mode="json")
    record = {"data": definition, "approval_hash": graph.approval_hash()}
    workflow_url = ROOT + "/workflows/" + graph.workflow_id
    saved = owner.put(workflow_url, json={"expected_version": 0, "definition": definition})
    assert (saved.status_code, saved.json()) == (200, record)
    pin = {"graph": definition, "children": [], "groups": []}
    pin_hash = canonical_sha256(pin)
    run_id = "s254-ordinary"
    path = ROOT + "/dry-runs/" + run_id
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": run_id,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": record["approval_hash"],
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=run_id).model_dump(mode="json"),
    )

    g1, g2, g3 = (
        observation("guard", 1, 0, "9"),
        observation("guard", 2, 6, "11"),
        observation("guard", 3, 8, "9"),
    )
    c1, c2 = observation("child", 1, 0, "9"), observation("child", 2, 7, "9")
    steps = (
        (0, g1, c1, "FALSE", "SKIPPED", "inactive", "SKIPPED"),
        (6, g2, c1, "TRUE", "UNKNOWN", "invalid_input", "UNKNOWN"),
        (7, g2, c2, "TRUE", "FALSE", "evaluated", "TRUE"),
        (8, g3, c2, "FALSE", "SKIPPED", "inactive", "SKIPPED"),
    )
    rows, results, commits = [], [], []
    raw_refs = {}
    for seq, (offset, guard, child, branch_truth, child_truth, child_reason, final) in enumerate(
        steps, 1
    ):
        at = T + timedelta(seconds=offset)
        assert in_regular_session(at, XNYS_VERSION)
        assert guard.source_event_at is not None and child.source_event_at is not None
        assert 0 <= (at - guard.source_event_at).total_seconds() <= 30
        age = (at - child.source_event_at).total_seconds()
        assert age == (0, 6, 0, 1)[seq - 1]
        event = Evaluation(event_id=f"s254-e{seq}", evaluation_at=at, observations=(guard, child))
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
        ) == (run_id, seq, body["evaluation_at"], 0)
        assert not state["stopped"] and not any(
            state.get(key)
            for key in ("children", "pending", "emitted", "refresh_attempted", "action_activations")
        )
        assert result["new_intents"] == result["refresh_requests"] == []
        assert result["source_quality_ok"] is (seq != 2)
        child_proof = [child.observation_id] if seq == 3 else []
        skipped = final == "SKIPPED"
        for name, truth, reason, refs, value in (
            (
                "guard",
                branch_truth,
                "same_observation" if seq == 3 else "evaluated",
                [guard.observation_id],
                guard.value,
            ),
            ("branch", branch_truth, "branch", [guard.observation_id], None),
            ("child", child_truth, child_reason, child_proof, "9" if seq == 3 else None),
            ("not", final, "unselected_path" if skipped else "logic", child_proof, None),
            ("out", final, "unselected_path" if skipped else "condition_result", child_proof, None),
        ):
            actual = result["nodes"][name]
            assert (
                actual["raw"],
                actual["effective"],
                actual["reason"],
                actual["input_refs"],
                actual["value"],
                actual["selected_port"],
            ) == (truth, truth, reason, refs, value, None)

        child_memory = state["memory"].get("child")
        if skipped:
            assert child_memory is None
        else:
            assert child_memory is not None
            assert (
                child_memory["last_raw"],
                child_memory["last_value"],
                child_memory["last_ref"],
            ) == (
                child_truth,
                "9" if seq == 3 else None,
                canonical_sha256(child_proof) if child_proof else None,
            )
        # Raw watermarks and audit refs are not evidence that the child was evaluated.
        assert state["watermarks"] == {
            canonical_sha256(["series", o["series_id"]]): [
                o["source_event_at"],
                o["observation_id"],
            ]
            for o in body["observations"]
        }

        results.append(result)
        rows.append((run_id, event.event_id, seq, canonical_sha256(body), body, result))
        for raw in body["observations"]:
            raw_refs[raw["observation_id"]] = canonical_sha256(raw)
        durable = sequence_ledger(app, dry)
        assert durable == (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, record["approval_hash"], definition)],
            [(run_id, OWNER, graph.workflow_id, 1, "imported", pin, pin_hash)],
            [(run_id, OWNER, graph.workflow_id, 1, pin_hash, pin, state, seq, False)],
            rows,
            [(run_id, ref, hash_) for ref, hash_ in sorted(raw_refs.items())],
            (0, 0, 0, 0, 0),
        )
        aux = group_and_clock_ledgers(app, dry)
        assert aux[:4] == ([], [], [], (0, 0)) and aux[5] == (0, 0, 0)
        assert aux[4][:-1] == commits and len(aux[4]) == seq
        assert aux[4][-1][:3] == rows[-1][:3] and aux[4][-1][3] is not None
        commits = aux[4]
    assert len(raw_refs) == 5

    pinned = owner.get(workflow_url, params={"version": 1})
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
    assert sequence_ledger(app, dry) == durable and group_and_clock_ledgers(app, dry) == aux

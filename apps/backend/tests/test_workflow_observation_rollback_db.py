"""Ordinary fixture evaluation rolls back a rejected pair of source observations."""

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState, fresh
from autoaxe.infrastructure import workflow_store


@pytest.mark.integration
def test_ordinary_rejected_observation_pair_rolls_back_before_corrected_retry(
    monkeypatch, sequence_owner
):
    client, app, dry = sequence_owner
    graph = Graph.model_validate(
        {
            "workflow_id": "ordinary-observation-pair",
            "workflow_version": 1,
            "name": "Ordinary binary fixture condition",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *(
                    node(
                        series,
                        "indicator",
                        series_id=series,
                        unit="index",
                        trigger="level",
                        operator="GTE",
                        threshold="10",
                        freshness_seconds=10,
                    )
                    for series in ("a", "b")
                ),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("a", "both"), edge("b", "both"), edge("both", "out")],
        }
    )
    definition = graph.model_dump(mode="json")
    pin = {"data": definition, "approval_hash": graph.approval_hash()}
    workflow_url = ROOT + "/workflows/" + graph.workflow_id
    saved = client.put(workflow_url, json={"expected_version": 0, "definition": definition})
    assert (saved.status_code, saved.json()) == (200, pin)
    run_id = "s223-ordinary-pair"
    run_url = ROOT + "/dry-runs/" + run_id
    started = client.post(
        ROOT + "/dry-runs",
        json={
            "run_id": run_id,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": pin["approval_hash"],
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=run_id).model_dump(mode="json"),
    )
    payload = {"graph": definition, "groups": [], "children": []}
    digest = canonical_sha256(payload)

    t0 = datetime(2026, 11, 27, 15, tzinfo=UTC)
    t1 = t0 + timedelta(seconds=1)
    assert all(in_regular_session(at, XNYS_VERSION) for at in (t0, t1))

    def sample(series, ordinal, value, stamp):
        return Observation(
            series_id=series,
            observation_id=f"s223-{series}-{ordinal}",
            unit="index",
            value=value,
            source_event_at=stamp,
            available_at=stamp,
            quality="fixture",
        )

    a1, b1 = sample("a", 1, "9", t0), sample("b", 1, "9", t0)
    a2, b2 = sample("a", 2, "11", t1), sample("b", 2, "12", t1)
    contradictory_b = Observation.model_validate({**b1.model_dump(mode="json"), "value": "12"})
    initial = Evaluation(event_id="s223-e1", evaluation_at=t0, observations=(a1, b1))
    rejected = Evaluation(event_id="s223-e2", evaluation_at=t1, observations=(a2, contradictory_b))
    corrected = Evaluation(event_id="s223-e2", evaluation_at=t1, observations=(a2, b2))
    for frame in (initial, rejected, corrected):
        assert all(fresh(o, frame.evaluation_at, "index", 10) for o in frame.observations)
    first, refused, retry_body = (
        event.model_dump(mode="json") for event in (initial, rejected, corrected)
    )
    assert refused == {
        **retry_body,
        "observations": [
            retry_body["observations"][0],
            {**first["observations"][1], "value": "12"},
        ],
    }

    def submit(raw, seq, truth):
        reply = client.post(run_url + "/evaluate", json=raw)
        assert reply.status_code == 200, reply.json()
        result = reply.json()
        observations = raw["observations"]
        proofs = [sample["observation_id"] for sample in observations]
        for sample in observations:
            indicator = result["nodes"][sample["series_id"]]
            assert (indicator["raw"], indicator["effective"], indicator["value"]) == (
                truth,
                truth,
                sample["value"],
            )
            assert indicator["reason"] == "evaluated"
            assert indicator["input_refs"] == [sample["observation_id"]]
        for name in ("both", "out"):
            condition = result["nodes"][name]
            assert (condition["raw"], condition["effective"], condition["input_refs"]) == (
                truth,
                truth,
                proofs,
            )
        state = result["state"]
        assert (
            state["run_id"],
            state["evaluation_seq"],
            state["evaluation_at"],
            state["reset_epoch"],
        ) == (run_id, seq, raw["evaluation_at"], 0)
        assert state["watermarks"] == {
            canonical_sha256(["series", o["series_id"]]): [
                o["source_event_at"],
                o["observation_id"],
            ]
            for o in observations
        }
        assert result["source_quality_ok"] is True and not state["stopped"]
        assert not state["pending"] and not state["emitted"] and not state["children"]
        assert "action_activations" not in state
        assert result["new_intents"] == result["refresh_requests"] == []
        return result

    def expected(*accepted):
        seq = len(accepted)
        return (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, pin["approval_hash"], definition)],
            [(run_id, OWNER, graph.workflow_id, 1, "imported", payload, digest)],
            [
                (
                    run_id,
                    OWNER,
                    graph.workflow_id,
                    1,
                    digest,
                    payload,
                    accepted[-1][1]["state"],
                    seq,
                    False,
                )
            ],
            [
                (run_id, raw["event_id"], i, canonical_sha256(raw), raw, result)
                for i, (raw, result) in enumerate(accepted, 1)
            ],
            sorted(
                (run_id, obs["observation_id"], canonical_sha256(obs))
                for raw, _ in accepted
                for obs in raw["observations"]
            ),
            (0, 0, 0, 0, 0),
        )

    def readbacks(history):
        info = client.get(run_url + "/detail")
        page = client.get(run_url + "/evaluations")
        assert info.status_code == page.status_code == 200
        view = info.json()
        assert view["definition"] == pin and view["latest"] == history[-1]
        assert view["state"] == history[-1]["state"] and view["clock"]["status"] == "manual"
        assert page.json() == {"data": history, "next_cursor": None}
        return view, page.json()

    def supplementary_rows():
        with psycopg.connect(app) as conn:
            pins = conn.execute(
                "SELECT (SELECT count(*) FROM control.workflow_references),"
                "(SELECT count(*) FROM control.group_references)"
            ).fetchone()
        with psycopg.connect(dry) as conn:
            commits = conn.execute(
                "SELECT event_id,evaluation_seq,committed_at FROM workflow.evaluations "
                "WHERE run_id=%s ORDER BY evaluation_seq",
                (run_id,),
            ).fetchall()
            effects = conn.execute(
                "SELECT (SELECT count(*) FROM workflow.worker_pool),"
                "(SELECT count(*) FROM workflow.refresh_snapshots),"
                "(SELECT count(*) FROM workflow.market_captures)"
            ).fetchone()
        return pins, commits, effects

    result1 = submit(first, 1, "FALSE")
    before = expected((first, result1))
    assert sequence_ledger(app, dry) == before
    extra_before = supplementary_rows()
    assert extra_before[0] == (0, 0) and extra_before[2] == (0, 0, 0)
    [(event, seq, committed)] = extra_before[1]
    assert (event, seq) == ("s223-e1", 1) and committed is not None
    pristine = readbacks([result1])

    # Read the candidate only inside the same real Mode transaction. The normal
    # reference function still runs unchanged, including the refusal on B.
    original_reference = workflow_store._reference
    trace = []

    def observe_reference(conn, active_run, observation_id, value):
        trace.append(("entry", active_run, observation_id))
        original_reference(conn, active_run, observation_id, value)
        if active_run == run_id and observation_id == a2.observation_id:
            row = conn.execute(
                "SELECT content_hash FROM workflow.observation_refs "
                "WHERE run_id=%s AND observation_id=%s",
                (active_run, observation_id),
            ).fetchone()
            trace.append(("local-a", row))

    with monkeypatch.context() as observer:
        observer.setattr(workflow_store, "_reference", observe_reference)
        refusal = client.post(run_url + "/evaluate", json=refused)
    assert refusal.status_code == 409
    assert (
        refusal.json()["error"]["message"] == "immutable observation ID reused with different data"
    )
    assert trace == [
        ("entry", run_id, a2.observation_id),
        ("local-a", (canonical_sha256(refused["observations"][0]),)),
        ("entry", run_id, b1.observation_id),
    ]
    assert sequence_ledger(app, dry) == before and supplementary_rows() == extra_before
    assert readbacks([result1]) == pristine

    result2 = submit(retry_body, 2, "TRUE")
    after = expected((first, result1), (retry_body, result2))
    assert sequence_ledger(app, dry) == after
    extra_after = supplementary_rows()
    assert extra_after[0] == extra_before[0] and extra_after[2] == extra_before[2]
    assert len(extra_after[1]) == 2 and extra_after[1][0] == extra_before[1][0]
    event, seq, committed = extra_after[1][1]
    assert (event, seq) == ("s223-e2", 2) and committed is not None
    current = readbacks([result1, result2])

    for raw, result in ((first, result1), (retry_body, result2)):
        replay = client.post(run_url + "/evaluate", json=raw)
        assert (replay.status_code, replay.json()) == (200, result)
    pinned = client.get(workflow_url, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, pin)
    assert readbacks([result1, result2]) == current
    assert sequence_ledger(app, dry) == after and supplementary_rows() == extra_after

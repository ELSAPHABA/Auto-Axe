"""Ordinary signed percent condition boundaries on a fixed synthetic baseline."""

from datetime import UTC, datetime, timedelta
from fractions import Fraction

import psycopg
import pytest
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState


@pytest.mark.integration
def test_ordinary_change_pct_uses_exact_positive_fixed_baseline(sequence_owner):
    client, app, dry = sequence_owner
    graph = Graph.model_validate(
        {
            "workflow_id": "ordinary-fixed-percent-baseline",
            "workflow_version": 1,
            "name": "Ordinary fixed synthetic percent bounds",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *(
                    node(
                        name,
                        "indicator",
                        series_id="signal",
                        unit="index",
                        trigger="change_pct",
                        operator=operator,
                        threshold=threshold,
                        freshness_seconds=10,
                    )
                    for name, operator, threshold in (("upper", "GTE", "5"), ("lower", "LTE", "-5"))
                ),
                node("either", "logic", operator="OR"),
                node("out", "condition_result"),
            ],
            "edges": [edge("upper", "either"), edge("lower", "either"), edge("either", "out")],
        }
    )
    definition = graph.model_dump(mode="json")
    pin = {"data": definition, "approval_hash": graph.approval_hash()}
    workflow_url = ROOT + "/workflows/" + graph.workflow_id
    saved = client.put(workflow_url, json={"expected_version": 0, "definition": definition})
    assert (saved.status_code, saved.json()) == (200, pin)
    run_id = "s224-fixed-percent"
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
    payload = {"graph": definition, "children": [], "groups": []}
    digest = canonical_sha256(payload)

    values = ("80", "83.99999999999999999", "84", "76.00000000000000001", "76")
    base = Fraction(values[0])
    changes = [(Fraction(value) - base) * 100 / base for value in values]
    epsilon = Fraction(1, 8 * 10**16)
    assert changes == [0, 5 - epsilon, 5, -5 + epsilon, -5]
    pairs = [(change >= 5, change <= -5) for change in changes]
    assert pairs == [(False, False), (False, False), (True, False), (False, False), (False, True)]

    t0 = datetime(2026, 11, 27, 15, tzinfo=UTC)
    mark = canonical_sha256(["series", "signal"])
    history, rows, refs = [], [], []
    for seq, (value, (up, down)) in enumerate(zip(values, pairs, strict=True), 1):
        at = t0 + timedelta(seconds=seq - 1)
        assert in_regular_session(at, XNYS_VERSION)
        event = Evaluation(
            event_id=f"s224-e{seq}",
            evaluation_at=at,
            observations=(
                Observation(
                    series_id="signal",
                    observation_id=f"s224-signal-{seq}",
                    unit="index",
                    value=value,
                    source_event_at=at,
                    available_at=at,
                    quality="fixture",
                ),
            ),
        )
        raw = event.model_dump(mode="json")
        sample = raw["observations"][0]
        assert sample["value"] == value
        reply = client.post(run_url + "/evaluate", json=raw)
        assert reply.status_code == 200, reply.json()
        result = reply.json()
        state, nodes = result["state"], result["nodes"]
        proof = [sample["observation_id"]]
        for name, reached in (("upper", up), ("lower", down)):
            truth = "TRUE" if reached else "FALSE"
            indicator = nodes[name]
            # Output retains the original decimal string, not the derived percentage.
            assert (indicator["raw"], indicator["effective"], indicator["value"]) == (
                truth,
                truth,
                value,
            )
            assert (indicator["reason"], indicator["input_refs"]) == ("evaluated", proof)
            memory = state["memory"][name]
            assert (
                memory["baseline"],
                memory["last_value"],
                memory["last_raw"],
                memory["last_ref"],
            ) == ("80", value, truth, canonical_sha256(proof))

        outcome = "TRUE" if up or down else "FALSE"
        for name, reason in (("either", "logic"), ("out", "condition_result")):
            projected = nodes[name]
            assert (
                projected["raw"],
                projected["effective"],
                projected["reason"],
                projected["input_refs"],
            ) == (outcome, outcome, reason, proof)
        assert (
            state["run_id"],
            state["evaluation_seq"],
            state["evaluation_at"],
            state["reset_epoch"],
        ) == (run_id, seq, raw["evaluation_at"], 0)
        assert state["watermarks"] == {mark: [sample["source_event_at"], sample["observation_id"]]}
        if history:
            assert state["cycle"] == history[0]["state"]["cycle"]
        assert result["source_quality_ok"] is True and not state["stopped"]
        assert not state["pending"] and not state["emitted"] and not state["children"]
        assert "action_activations" not in state
        assert result["new_intents"] == result["refresh_requests"] == []
        rows.append((run_id, event.event_id, seq, canonical_sha256(raw), raw, result))
        refs.append((run_id, sample["observation_id"], canonical_sha256(sample)))
        history.append(result)

    def current():
        detail = client.get(run_url + "/detail")
        page = client.get(run_url + "/evaluations")
        assert detail.status_code == page.status_code == 200
        info = detail.json()
        assert info["definition"] == pin and info["latest"] == history[-1]
        assert info["state"] == history[-1]["state"] and info["clock"]["status"] == "manual"
        assert page.json() == {"data": history, "next_cursor": None}
        return info, page.json()

    views = current()
    ledger = (
        [(graph.workflow_id, OWNER, 1)],
        [(graph.workflow_id, 1, pin["approval_hash"], definition)],
        [(run_id, OWNER, graph.workflow_id, 1, "imported", payload, digest)],
        [(run_id, OWNER, graph.workflow_id, 1, digest, payload, history[-1]["state"], 5, False)],
        rows,
        sorted(refs),
        (0, 0, 0, 0, 0),
    )
    assert sequence_ledger(app, dry) == ledger

    def extra_rows():
        with psycopg.connect(app) as conn:
            references = conn.execute(
                "SELECT (SELECT count(*) FROM control.workflow_references),"
                "(SELECT count(*) FROM control.group_references)"
            ).fetchone()
        with psycopg.connect(dry) as conn:
            committed = conn.execute(
                "SELECT event_id,evaluation_seq,committed_at FROM workflow.evaluations "
                "WHERE run_id=%s ORDER BY evaluation_seq",
                (run_id,),
            ).fetchall()
            effects = conn.execute(
                "SELECT (SELECT count(*) FROM workflow.worker_pool),"
                "(SELECT count(*) FROM workflow.refresh_snapshots),"
                "(SELECT count(*) FROM workflow.market_captures)"
            ).fetchone()
        return references, committed, effects

    original = extra_rows()
    assert original[0] == (0, 0) and original[2] == (0, 0, 0)
    assert [(event, idx) for event, idx, _ in original[1]] == [(row[1], row[2]) for row in rows]
    assert all(at is not None for _, _, at in original[1])
    for _, _, _, _, raw, accepted in rows:
        retry = client.post(run_url + "/evaluate", json=raw)
        assert (retry.status_code, retry.json()) == (200, accepted)
    earlier = rows[1][4]
    rounded = {**earlier, "observations": [{**earlier["observations"][0], "value": "84"}]}
    conflict = client.post(run_url + "/evaluate", json=rounded)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["message"] == "event idempotency payload mismatch"
    pinned = client.get(workflow_url, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, pin)
    assert current() == views
    assert sequence_ledger(app, dry) == ledger and extra_rows() == original

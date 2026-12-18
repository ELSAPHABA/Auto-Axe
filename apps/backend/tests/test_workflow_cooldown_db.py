"""Ordinary owner condition-only Cooldown boundary on disposable PostgreSQL 17."""

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.types import utc_string
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState


@pytest.mark.integration
def test_ordinary_cooldown_requires_new_raw_high_at_expiry(sequence_owner):
    client, app, dry = sequence_owner
    graph = Graph.model_validate(
        {
            "workflow_id": "ordinary-cooldown-deadline",
            "workflow_version": 1,
            "name": "Ordinary condition cooldown deadline",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "signal",
                    "indicator",
                    series_id="signal",
                    unit="index",
                    trigger="level",
                    operator="GTE",
                    threshold="10",
                    freshness_seconds=10,
                ),
                node("cooldown", "cooldown", seconds=5),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "cooldown"), edge("cooldown", "out")],
        }
    )
    definition = graph.model_dump(mode="json")
    record = {"data": definition, "approval_hash": graph.approval_hash()}
    workflow_url = ROOT + "/workflows/" + graph.workflow_id
    saved = client.put(workflow_url, json={"expected_version": 0, "definition": definition})
    assert (saved.status_code, saved.json()) == (200, record)
    pin = client.get(workflow_url, params={"version": 1})
    assert (pin.status_code, pin.json()) == (200, record)
    payload = {"graph": definition, "children": [], "groups": []}
    digest = canonical_sha256(payload)

    t0 = datetime(2026, 11, 27, 15, tzinfo=UTC)
    offsets = (0, 1000, 4999, 5000, 5001, 5002)
    # Columns: admitted raw value, effective Cooldown truth, last pulse time (ms).
    # The first TRUE has no previous raw sample. Only #3 differs between the runs.
    cases = {
        "edge": (
            ("11", "TRUE", 0),
            ("9", "FALSE", 0),
            ("9", "FALSE", 0),
            ("11", "TRUE", 5000),
            ("9", "FALSE", 5000),
            ("11", "FALSE", 5000),
        ),
        "held": (
            ("11", "TRUE", 0),
            ("9", "FALSE", 0),
            ("11", "FALSE", 0),
            ("11", "FALSE", 0),
            ("9", "FALSE", 0),
            ("11", "TRUE", 5002),
        ),
    }
    mark = canonical_sha256(["series", "signal"])
    imports, runs, rows, refs, reads = [], [], [], [], []
    for lane, steps in cases.items():
        run_id = "s220-" + lane
        path = ROOT + "/dry-runs/" + run_id
        started = client.post(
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
        originals = []
        for seq, (elapsed, (value, output, since)) in enumerate(
            zip(offsets, steps, strict=True), 1
        ):
            at = t0 + timedelta(milliseconds=elapsed)
            assert in_regular_session(at, XNYS_VERSION)
            obs = Observation(
                series_id="signal",
                observation_id=f"s220-signal-{seq}",
                unit="index",
                value=value,
                source_event_at=at,
                available_at=at,
                quality="fixture",
            )
            raw = Evaluation(
                event_id=f"s220-e{seq}", evaluation_at=at, observations=(obs,)
            ).model_dump(mode="json")
            response = client.post(path + "/evaluate", json=raw)
            assert response.status_code == 200, response.json()
            result = response.json()
            state, nodes = result["state"], result["nodes"]
            sample = raw["observations"][0]
            proof = [obs.observation_id]
            raw_truth = "TRUE" if value == "11" else "FALSE"
            signal, timer, out = nodes["signal"], nodes["cooldown"], nodes["out"]
            assert (signal["raw"], signal["effective"], signal["reason"]) == (
                raw_truth,
                raw_truth,
                "evaluated",
            )
            assert (signal["input_refs"], signal["value"]) == (proof, value)
            assert (timer["raw"], timer["effective"], timer["reason"], timer["input_refs"]) == (
                raw_truth,
                output,
                "cooldown",
                proof,
            )
            assert (out["raw"], out["effective"], out["input_refs"]) == (output, output, proof)
            memory = state["memory"]["cooldown"]
            assert (memory["last_raw"], memory["since"]) == (
                raw_truth,
                utc_string(t0 + timedelta(milliseconds=since)),
            )
            assert (
                state["run_id"],
                state["evaluation_seq"],
                state["evaluation_at"],
                state["reset_epoch"],
            ) == (run_id, seq, raw["evaluation_at"], 0)
            assert state["watermarks"] == {mark: [sample["source_event_at"], obs.observation_id]}
            assert result["source_quality_ok"] is True and not state["stopped"]
            assert not state["pending"] and not state["emitted"]
            assert "action_activations" not in state
            assert result["new_intents"] == result["refresh_requests"] == []
            originals.append(result)
            rows.append((run_id, raw["event_id"], seq, canonical_sha256(raw), raw, result))
            refs.append((run_id, obs.observation_id, canonical_sha256(sample)))

        detail = client.get(path + "/detail")
        history = client.get(path + "/evaluations")
        assert detail.status_code == history.status_code == 200
        info = detail.json()
        assert info["definition"] == record and info["state"] == originals[-1]["state"]
        assert info["latest"] == originals[-1] and info["clock"]["status"] == "manual"
        assert history.json() == {"data": originals, "next_cursor": None}
        reads.append((path, info, history.json()))
        imports.append((run_id, OWNER, graph.workflow_id, 1, "imported", payload, digest))
        runs.append((run_id, OWNER, graph.workflow_id, 1, digest, payload, info["state"], 6, False))

    for index in (0, 1, 3, 4, 5):
        assert rows[index][4] == rows[index + 6][4]
    low, high = rows[2][4], rows[8][4]
    assert {**low, "observations": [{**low["observations"][0], "value": "11"}]} == high

    ledger = (
        [(graph.workflow_id, OWNER, 1)],
        [(graph.workflow_id, 1, record["approval_hash"], definition)],
        imports,
        runs,
        rows,
        sorted(refs),
        (0, 0, 0, 0, 0),
    )
    assert sequence_ledger(app, dry) == ledger

    def supplemental():
        with psycopg.connect(app) as conn:
            references = conn.execute(
                "SELECT (SELECT count(*) FROM control.workflow_references),"
                "(SELECT count(*) FROM control.group_references)"
            ).fetchone()
        with psycopg.connect(dry) as conn:
            committed = conn.execute(
                "SELECT run_id,event_id,committed_at FROM workflow.evaluations "
                "ORDER BY run_id,evaluation_seq"
            ).fetchall()
            effects = conn.execute(
                "SELECT (SELECT count(*) FROM workflow.worker_pool),"
                "(SELECT count(*) FROM workflow.refresh_snapshots),"
                "(SELECT count(*) FROM workflow.market_captures)"
            ).fetchone()
        return references, committed, effects

    extra = supplemental()
    assert extra[0] == (0, 0) and extra[2] == (0, 0, 0)
    assert [(rid, eid) for rid, eid, _ in extra[1]] == [(row[0], row[1]) for row in rows]
    assert all(at is not None for _, _, at in extra[1])
    for run_id, _, _, _, request, original in rows:
        retry = client.post(ROOT + "/dry-runs/" + run_id + "/evaluate", json=request)
        assert (retry.status_code, retry.json()) == (200, original)
    conflict = client.post(ROOT + "/dry-runs/s220-edge/evaluate", json=high)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["message"] == "event idempotency payload mismatch"
    for path, current, history in reads:
        assert client.get(path + "/detail").json() == current
        assert client.get(path + "/evaluations").json() == history
    assert sequence_ledger(app, dry) == ledger and supplemental() == extra

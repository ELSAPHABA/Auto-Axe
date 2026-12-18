"""Ordinary activated Timeout boundary and reselection on disposable PostgreSQL 17."""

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
def test_ordinary_timeout_resets_only_when_unselected(sequence_owner):
    client, app, dry = sequence_owner
    graph = Graph.model_validate(
        {
            "workflow_id": "ordinary-activated-timeout",
            "workflow_version": 1,
            "name": "Ordinary gated timeout reselection",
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
                    for series in ("gate", "signal")
                ),
                node("timeout", "timeout", seconds=5),
                node("out", "condition_result"),
            ],
            "edges": [
                edge("gate", "timeout", target_port="activation"),
                edge("signal", "timeout"),
                edge("timeout", "out"),
            ],
        }
    )
    definition = graph.model_dump(mode="json")
    record = {"data": definition, "approval_hash": graph.approval_hash()}
    workflow_url = ROOT + "/workflows/" + graph.workflow_id
    saved = client.put(workflow_url, json={"expected_version": 0, "definition": definition})
    assert (saved.status_code, saved.json()) == (200, record)
    pinned = client.get(workflow_url, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, record)
    payload = {"graph": definition, "children": [], "groups": []}
    digest = canonical_sha256(payload)

    t0 = datetime(2026, 11, 27, 15, tzinfo=UTC)
    offsets = (0, 4999, 5000, 5001, 5002)
    effective = {
        "retained": ("FALSE", "TRUE", "UNKNOWN", "UNKNOWN", "UNKNOWN"),
        "reselected": ("FALSE", "TRUE", "UNKNOWN", "SKIPPED", "TRUE"),
    }
    marks = {series: canonical_sha256(["series", series]) for series in ("gate", "signal")}
    imports, runs, rows, refs, reads = [], [], [], [], []
    for lane, outputs in effective.items():
        run_id = "s222-" + lane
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
        history = []
        for seq, (elapsed, output) in enumerate(zip(offsets, outputs, strict=True), 1):
            at = t0 + timedelta(milliseconds=elapsed)
            inactive = lane == "reselected" and elapsed == 5001
            assert in_regular_session(at, XNYS_VERSION)
            samples = tuple(
                Observation(
                    series_id=series,
                    observation_id=f"s222-{series}-{seq}",
                    unit="index",
                    value=value,
                    source_event_at=at,
                    available_at=at,
                    quality="fixture",
                )
                for series, value in (
                    ("gate", "9" if inactive else "11"),
                    ("signal", "9" if seq == 1 else "11"),
                )
            )
            raw = Evaluation(
                event_id=f"s222-e{seq}", evaluation_at=at, observations=samples
            ).model_dump(mode="json")
            response = client.post(path + "/evaluate", json=raw)
            assert response.status_code == 200, response.json()
            result = response.json()
            state, nodes = result["state"], result["nodes"]
            truths = {
                "gate": "FALSE" if inactive else "TRUE",
                "signal": "FALSE" if seq == 1 else "TRUE",
            }
            for obs in raw["observations"]:
                series = obs["series_id"]
                indicator = nodes[series]
                assert (
                    indicator["raw"],
                    indicator["effective"],
                    indicator["value"],
                    indicator["reason"],
                    indicator["input_refs"],
                ) == (
                    truths[series],
                    truths[series],
                    obs["value"],
                    "evaluated",
                    [obs["observation_id"]],
                )
                refs.append((run_id, obs["observation_id"], canonical_sha256(obs)))

            timer, out = nodes["timeout"], nodes["out"]
            proof = [] if inactive else [samples[1].observation_id]
            last_raw = "SKIPPED" if inactive else truths["signal"]
            assert (timer["raw"], timer["effective"], timer["reason"], timer["input_refs"]) == (
                last_raw,
                output,
                "inactive" if inactive else "timeout",
                proof,
            )
            assert (out["raw"], out["effective"], out["reason"], out["input_refs"]) == (
                output,
                output,
                "unselected_path" if inactive else "condition_result",
                proof,
            )
            assert set(state["memory"]) == (
                {"gate", "signal"} if inactive else {"gate", "signal", "timeout"}
            )
            if not inactive:
                anchor = at if lane == "reselected" and seq == 5 else t0
                timeout = state["memory"]["timeout"]
                assert (timeout["last_raw"], timeout["since"]) == (last_raw, utc_string(anchor))

            assert (
                state["run_id"],
                state["evaluation_seq"],
                state["evaluation_at"],
                state["reset_epoch"],
            ) == (run_id, seq, raw["evaluation_at"], 0)
            assert state["watermarks"] == {
                marks[obs["series_id"]]: [obs["source_event_at"], obs["observation_id"]]
                for obs in raw["observations"]
            }
            assert result["source_quality_ok"] is True and not state["stopped"]
            assert not state["pending"] and not state["emitted"] and not state["children"]
            assert "action_activations" not in state
            assert result["new_intents"] == result["refresh_requests"] == []
            history.append(result)
            rows.append((run_id, raw["event_id"], seq, canonical_sha256(raw), raw, result))

        detail = client.get(path + "/detail")
        page = client.get(path + "/evaluations")
        assert detail.status_code == page.status_code == 200
        info = detail.json()
        assert info["definition"] == record and info["state"] == history[-1]["state"]
        assert info["latest"] == history[-1] and info["clock"]["status"] == "manual"
        assert page.json() == {"data": history, "next_cursor": None}
        reads.append((path, info, page.json()))
        imports.append((run_id, OWNER, graph.workflow_id, 1, "imported", payload, digest))
        runs.append((run_id, OWNER, graph.workflow_id, 1, digest, payload, info["state"], 5, False))

    for idx in (0, 1, 2, 4):
        assert rows[idx][4] == rows[idx + 5][4]
    on, off = rows[3][4], rows[8][4]
    assert {
        **on,
        "observations": [{**on["observations"][0], "value": "9"}, on["observations"][1]],
    } == off

    ordered_rows = sorted(rows, key=lambda row: (row[0], row[2]))
    ledger = (
        [(graph.workflow_id, OWNER, 1)],
        [(graph.workflow_id, 1, record["approval_hash"], definition)],
        sorted(imports, key=lambda row: row[0]),
        sorted(runs, key=lambda row: row[0]),
        ordered_rows,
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
    assert [(rid, eid) for rid, eid, _ in extra[1]] == [(row[0], row[1]) for row in ordered_rows]
    assert all(at is not None for _, _, at in extra[1])
    for run_id, _, _, _, original, saved_result in rows:
        replay = client.post(ROOT + "/dry-runs/" + run_id + "/evaluate", json=original)
        assert (replay.status_code, replay.json()) == (200, saved_result)
    clash = client.post(ROOT + "/dry-runs/s222-retained/evaluate", json=off)
    assert clash.status_code == 409
    assert clash.json()["error"]["message"] == "event idempotency payload mismatch"
    for path, detail, page in reads:
        assert client.get(path + "/detail").json() == detail
        assert client.get(path + "/evaluations").json() == page
    assert client.get(workflow_url, params={"version": 1}).json() == record
    assert sequence_ledger(app, dry) == ledger and supplemental() == extra

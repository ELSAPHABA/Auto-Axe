"""Ordinary owner-initiated scalar reversal continuity on disposable PostgreSQL 17."""

from datetime import UTC, datetime, timedelta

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
def test_ordinary_reverse_down_uses_previous_peak_source_freshness(sequence_owner):
    client, app, dry = sequence_owner
    graph = Graph.model_validate(
        {
            "workflow_id": "ordinary-reverse-down",
            "workflow_version": 1,
            "name": "Ordinary reverse down",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "signal",
                    "indicator",
                    series_id="signal",
                    unit="index",
                    trigger="reverse_down",
                    threshold="110",
                    reversal="5",
                    freshness_seconds=5,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "out")],
        }
    )
    definition = graph.model_dump(mode="json")
    record = {"data": definition, "approval_hash": graph.approval_hash()}
    url = ROOT + "/workflows/" + graph.workflow_id
    saved = client.put(url, json={"expected_version": 0, "definition": definition})
    assert (saved.status_code, saved.json()) == (200, record)
    pinned = client.get(url, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, record)
    payload = {"graph": definition, "groups": [], "children": []}
    digest = canonical_sha256(payload)
    t = datetime(2026, 11, 27, 15, tzinfo=UTC)
    peak, current, held = (t + timedelta(seconds=s) for s in (1, 6, 7))

    def sample(key, value, source, available):
        return Observation(
            series_id="signal",
            observation_id=key,
            unit="index",
            value=value,
            source_event_at=source,
            available_at=available,
            quality="fixture",
        )

    first = sample("s218-110", "110", t, t)
    now = sample("s218-115", "115", current, current)
    mark = canonical_sha256(["series", "signal"])
    imports, runs, rows, refs, reads = [], [], [], [], []
    for lane, peak_source in (("exact", peak), ("expired", peak - timedelta(milliseconds=1))):
        exact = lane == "exact"
        run_id = "s218-" + lane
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
        high = sample("s218-120", "120", peak_source, peak)
        history = []
        for seq, (stamp, obs) in enumerate(
            zip((t, peak, current, held), (first, high, now, now), strict=True), 1
        ):
            assert in_regular_session(stamp, XNYS_VERSION)
            raw = Evaluation(
                event_id=f"s218-e{seq}", evaluation_at=stamp, observations=(obs,)
            ).model_dump(mode="json")
            response = client.post(path + "/evaluate", json=raw)
            assert response.status_code == 200, response.json()
            result = response.json()
            state, signal, out = result["state"], result["nodes"]["signal"], result["nodes"]["out"]
            latest = raw["observations"][0]
            accepted = [obs.observation_id]
            pulse = "TRUE" if exact and seq == 3 else "FALSE"
            assert (
                signal["raw"],
                signal["effective"],
                signal["reason"],
                signal["input_refs"],
                signal["value"],
            ) == (
                pulse,
                pulse,
                "same_observation" if seq == 4 else "evaluated",
                accepted,
                obs.value,
            )
            assert (out["raw"], out["effective"], out["input_refs"]) == (pulse, pulse, accepted)
            assert (
                state["run_id"],
                state["evaluation_seq"],
                state["evaluation_at"],
                state["reset_epoch"],
            ) == (run_id, seq, raw["evaluation_at"], 0)
            assert state["watermarks"] == {mark: [latest["source_event_at"], obs.observation_id]}
            memory = state["memory"]["signal"]
            assert (
                memory["armed"],
                memory["extreme"],
                memory["baseline"],
                memory["last_raw"],
                memory["last_value"],
                memory["last_ref"],
            ) == (
                exact and seq >= 3,
                "110" if seq == 1 else "120" if exact or seq == 2 else "115",
                "110" if exact or seq <= 2 else "115",
                "TRUE" if exact and seq >= 3 else "FALSE",
                obs.value,
                canonical_sha256(accepted),
            )
            assert result["source_quality_ok"] is True and not state["stopped"]
            assert not state["pending"] and not state["emitted"]
            assert result["new_intents"] == result["refresh_requests"] == []
            if seq == 4:
                assert memory == history[-1]["state"]["memory"]["signal"]
            else:
                refs.append((run_id, obs.observation_id, canonical_sha256(latest)))
            rows.append((run_id, raw["event_id"], seq, canonical_sha256(raw), raw, result))
            history.append(result)

        detail = client.get(path + "/detail")
        page = client.get(path + "/evaluations")
        assert detail.status_code == page.status_code == 200
        info = detail.json()
        assert info["definition"] == record and info["state"] == history[-1]["state"]
        assert info["latest"] == history[-1] and info["clock"]["status"] == "manual"
        assert page.json() == {"data": history, "next_cursor": None}
        reads.append((path, info, page.json()))
        imports.append((run_id, OWNER, graph.workflow_id, 1, "imported", payload, digest))
        runs.append(
            (run_id, OWNER, graph.workflow_id, 1, digest, payload, history[-1]["state"], 4, False)
        )

    # All requests match across runs except the second original's source timestamp.
    for index in (0, 2, 3):
        assert rows[index][4] == rows[index + 4][4]
    exact_peak, expired_peak = rows[1][4], rows[5][4]
    a, b = exact_peak["observations"][0], expired_peak["observations"][0]
    assert (
        a["source_event_at"] != b["source_event_at"]
        and {**a, "source_event_at": b["source_event_at"]} == b
    )
    assert {**exact_peak, "observations": [b]} == expired_peak
    durable = (
        [(graph.workflow_id, OWNER, 1)],
        [(graph.workflow_id, 1, record["approval_hash"], definition)],
        imports,
        runs,
        rows,
        sorted(refs),
        (0, 0, 0, 0, 0),
    )
    assert sequence_ledger(app, dry) == durable

    def commit_times():
        with psycopg.connect(dry) as conn:
            return conn.execute(
                "SELECT run_id,event_id,committed_at FROM workflow.evaluations "
                "ORDER BY run_id,evaluation_seq"
            ).fetchall()

    times = commit_times()
    assert [(rid, eid) for rid, eid, _ in times] == [(row[0], row[1]) for row in rows]
    assert all(at is not None for _, _, at in times)
    for run_id, _, _, _, raw, result in rows:
        retry = client.post(ROOT + "/dry-runs/" + run_id + "/evaluate", json=raw)
        assert (retry.status_code, retry.json()) == (200, result)
    conflict = client.post(ROOT + "/dry-runs/s218-exact/evaluate", json=expired_peak)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["message"] == "event idempotency payload mismatch"
    for path, detail, page in reads:
        assert client.get(path + "/detail").json() == detail
        assert client.get(path + "/evaluations").json() == page
    assert sequence_ledger(app, dry) == durable and commit_times() == times

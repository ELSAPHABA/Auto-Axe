"""Real signed ordinary live summary for one shared condition and a retained latch."""

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE

RUN_ID = "s229-nested-summary-run"
START = datetime(2026, 11, 27, 15, tzinfo=UTC)

GRAPH = Graph.model_validate(
    {
        "workflow_id": "s229-nested-summary",
        "workflow_version": 1,
        "name": "S229 shared evidence and retained latch",
        "reset_policy": {"calendar_version": XNYS_VERSION},
        "nodes": [
            node("a", "indicator", series_id="s229-a", unit="index", threshold="10"),
            node("b", "indicator", series_id="s229-b", unit="index", threshold="10"),
            node("inner", "logic", operator="AND"),
            node("held", "latch", hits=1, expires_seconds=60),
            node("outer", "logic", operator="OR"),
            node("out", "condition_result"),
            node("c", "indicator", series_id="s229-c", unit="index", threshold="10"),
        ],
        "edges": [
            edge("a", "inner"),
            edge("b", "inner"),
            edge("inner", "held"),
            edge("held", "outer"),
            edge("a", "outer"),
            edge("outer", "out"),
        ],
    }
)


def events():
    for seq, values in ((1, ("11", "12", "11")), (2, ("0", "1", "11"))):
        cut = START + timedelta(seconds=seq - 1)
        yield Evaluation(
            event_id=f"s229-event-{seq}",
            evaluation_at=cut,
            observations=tuple(
                Observation(
                    series_id=f"s229-{key}",
                    observation_id=f"s229-{key}-{seq}",
                    unit="index",
                    value=value,
                    source_event_at=cut,
                    available_at=cut + timedelta(milliseconds=1 if key == "c" and seq == 2 else 0),
                    quality="fixture",
                )
                for key, value in zip("abc", values, strict=True)
            ),
        )


def assert_two_inputs(events_wire, results):
    e1, e2 = results
    assert e1["source_quality_ok"] and not e2["source_quality_ok"]
    assert all(n["raw"] == n["effective"] == "TRUE" for n in e1["nodes"].values())
    assert e2["state"]["evaluation_seq"] == 2
    assert e2["state"]["evaluation_at"] == events_wire[1]["evaluation_at"]
    assert e2["state"]["reset_epoch"] == 0 and not e2["state"]["stopped"]
    for i, result in enumerate(results, 1):
        assert result["state"]["run_id"] == RUN_ID
        assert result["state"]["evaluation_seq"] == i
        assert not result["new_intents"] and not result["refresh_requests"]
        assert not result["state"]["pending"] and not result["state"]["emitted"]

    nodes = e2["nodes"]
    for name in ("a", "b", "inner"):
        assert nodes[name]["raw"] == nodes[name]["effective"] == "FALSE"
    assert (nodes["c"]["raw"], nodes["c"]["effective"], nodes["c"]["reason"]) == (
        "UNKNOWN",
        "UNKNOWN",
        "invalid_input",
    )
    assert not nodes["c"]["input_refs"] and nodes["c"]["value"] is None
    assert e2["state"]["watermarks"][canonical_sha256(["series", "s229-c"])] == [
        events_wire[0]["observations"][2]["source_event_at"],
        "s229-c-1",
    ]
    assert datetime.fromisoformat(events_wire[1]["observations"][2]["available_at"]) == (
        datetime.fromisoformat(events_wire[1]["evaluation_at"]) + timedelta(milliseconds=1)
    )
    for name in ("outer", "out"):
        assert nodes[name]["raw"] == nodes[name]["effective"] == "TRUE"
    assert nodes["held"] == {
        "raw": "FALSE",
        "effective": "TRUE",
        "reason": "latched",
        "input_refs": ["s229-a-2", "s229-b-2"],
        "value": None,
        "hits": 1,
        "selected_port": None,
    }
    assert nodes["held"]["input_refs"] == nodes["outer"]["input_refs"] == nodes["out"]["input_refs"]
    first, held = (result["state"]["memory"]["held"] for result in results)
    assert first["hits"] == held["hits"] == 1
    assert first["last_ref"] == held["last_ref"] == canonical_sha256(["s229-a-1", "s229-b-1"])
    assert datetime.fromisoformat(held["expires"]) == START + timedelta(seconds=60)
    assert first["expires"] == held["expires"]
    assert not first["armed"] and held["armed"]
    return held["expires"]


def assert_initial_ledger(ledgers, record, events_wire, results):
    app, mode = ledgers
    payload = {"graph": record["data"], "groups": [], "children": []}
    digest = canonical_sha256(payload)
    assert {table for table, rows in app.items() if rows} == {
        "workflows",
        "workflow_versions",
        "run_imports",
    }
    [head] = app["workflows"]
    assert (head["workflow_id"], head["owner_ref"], head["latest_version"], head["retired_at"]) == (
        GRAPH.workflow_id,
        OWNER,
        1,
        None,
    )
    [version] = app["workflow_versions"]
    assert (version["definition"], version["checksum"], version["version"]) == (
        record["data"],
        record["approval_hash"],
        1,
    )
    [imported] = app["run_imports"]
    assert (
        imported["run_id"],
        imported["status"],
        imported["payload"],
        imported["payload_hash"],
    ) == (
        RUN_ID,
        "imported",
        payload,
        digest,
    )
    [run] = mode["runs"]
    assert (run["run_id"], run["owner_ref"], run["workflow_id"], run["workflow_version"]) == (
        RUN_ID,
        OWNER,
        GRAPH.workflow_id,
        1,
    )
    assert (run["payload_hash"], run["definition"], run["state"], run["evaluation_seq"]) == (
        digest,
        payload,
        results[1]["state"],
        2,
    )
    accepted = sorted(mode["evaluations"], key=lambda row: row["evaluation_seq"])
    for seq, (row, wire, result) in enumerate(zip(accepted, events_wire, results, strict=True), 1):
        assert (row["run_id"], row["event_id"], row["evaluation_seq"], row["input_hash"]) == (
            RUN_ID,
            wire["event_id"],
            seq,
            canonical_sha256(wire),
        )
        assert (row["input"], row["result"]) == (wire, result) and row["committed_at"] is not None
    assert sorted(
        (row["run_id"], row["observation_id"], row["content_hash"])
        for row in mode["observation_refs"]
    ) == sorted(
        (RUN_ID, raw["observation_id"], canonical_sha256(raw))
        for wire in events_wire
        for raw in wire["observations"]
    )
    assert not any(
        rows
        for table, rows in mode.items()
        if table not in {"runs", "evaluations", "observation_refs"}
    )


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_nested_condition_summary_reads_pinned_held_latch(
    monkeypatch, tmp_path, sequence_owner
):
    seed, app_dsn, dry_dsn = sequence_owner
    definition = GRAPH.model_dump(mode="json")
    record = {"data": definition, "approval_hash": GRAPH.approval_hash()}
    response = seed.put(
        ROOT + "/workflows/" + GRAPH.workflow_id,
        json={"expected_version": 0, "definition": definition},
    )
    assert (response.status_code, response.json()) == (200, record)
    run_path = ROOT + "/dry-runs/" + RUN_ID
    started = seed.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN_ID,
            "workflow_id": GRAPH.workflow_id,
            "workflow_version": 1,
            "approval_hash": record["approval_hash"],
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=RUN_ID).model_dump(mode="json"),
    )
    wire, results = [], []
    for event in events():
        assert in_regular_session(event.evaluation_at, XNYS_VERSION)
        assert all(in_regular_session(s.source_event_at, XNYS_VERSION) for s in event.observations)
        raw = event.model_dump(mode="json")
        response = seed.post(run_path + "/evaluate", json=raw)
        assert response.status_code == 200, response.json()
        wire.append(raw)
        results.append(response.json())
    expiry = assert_two_inputs(wire, results)
    before = typed_roundtrip_rows(app_dsn, dry_dsn)
    assert_initial_ledger(before, record, wire, results)

    rest = seed.get(run_path + "/live-view")
    assert rest.status_code == 200 and rest.headers["cache-control"] == "no-store"
    view = rest.json()
    assert datetime.fromisoformat(view.pop("as_of")).tzinfo is not None
    assert (
        view["run_id"],
        view["workflow_id"],
        view["workflow_version"],
        view["approval_hash"],
    ) == (
        RUN_ID,
        GRAPH.workflow_id,
        1,
        record["approval_hash"],
    )
    assert (view["mode"], view["evaluation_seq"], view["evaluation_at"], view["stopped"]) == (
        "DRY_RUN",
        2,
        wire[1]["evaluation_at"],
        False,
    )
    assert view["clock"]["status"] == "manual"
    assert not view["pending_count"] and not view["intent_count"] and not view["committed_enrolled"]
    assert view["committed"] is view["committed_group"] is view["committed_mixed"] is None
    assert view["condition_summary"] == [
        {
            "node_id": "outer",
            "inputs": ["a", "b", "inner", "held"],
            "edges": definition["edges"][:5],
        },
        {"node_id": "c", "inputs": [], "edges": []},
    ]
    assert {row["node_id"]: row["result"] for row in view["nodes"]} == results[1]["nodes"]
    [held] = [row for row in view["nodes"] if row["node_id"] == "held"]
    assert held["required_hits"] == 1 and held["expires_at"] == expiry
    rest = seed.get(run_path + "/detail")
    assert rest.status_code == 200 and rest.headers["cache-control"] == "no-store"
    detail = rest.json()
    assert (detail["definition"], detail["state"], detail["latest"]) == (
        record,
        results[1]["state"],
        results[1],
    )

    web = Path(__file__).resolve().parents[3] / "apps/web"
    with fixture_https(monkeypatch, tmp_path, web / "dist") as (origin, spki):
        finished = subprocess.run(
            ["node", "tests/strategy-nested-summary-real.mjs"],
            cwd=web,
            input=json.dumps(
                {
                    "origin": origin,
                    "spki": spki,
                    "sid": seed.cookies.get(SESSION_COOKIE),
                    "csrf": seed.cookies.get(CSRF_COOKIE),
                    "detail": detail,
                    "snapshot": view,
                }
            ),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    assert finished.returncode == 0, finished.stderr[-4200:]
    assert json.loads(finished.stdout) == {"result": "ordinary pinned condition summary read-only"}
    assert typed_roundtrip_rows(app_dsn, dry_dsn) == before

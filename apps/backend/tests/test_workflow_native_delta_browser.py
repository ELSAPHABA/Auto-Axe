"""Ordinary fixture evaluations replace the native view on one targeted stream."""

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_db import ISSUER, OWNER, ROOT
from test_workflow_retirement_release_browser import assert_disposable
from test_workflow_sequence_db import sequence_owner as sequence_owner
from test_workflow_switch import definition, inputs

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Graph, RunState, Truth
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE
from autoaxe.infrastructure.sessions import create_session

RUN_ID = "s234-native-same-stream"
GRAPH = Graph.model_validate(
    {
        **definition(),
        "workflow_id": "s234-ordinary-switch",
        "name": "S234 ordinary switch",
        "reset_policy": {"calendar_version": XNYS_VERSION},
        "risk": {},
    }
)


def wire_evaluation(index, branch):
    fixed = inputs(index, branch, Truth.TRUE)
    event = fixed.model_copy(
        update={
            "event_id": f"s234-fixture-event-{index + 1}",
            "observations": tuple(
                sample for sample in fixed.observations if sample.series_id in {"signal", "halt"}
            ),
        }
    )
    assert in_regular_session(event.evaluation_at, XNYS_VERSION)
    assert len(event.observations) == 2
    assert all(
        s.source_event_at == s.available_at == event.evaluation_at for s in event.observations
    )
    return event.model_dump(mode="json")


def assert_evaluation(result, wire, seq, port):
    state = result["state"]
    assert (state["run_id"], state["evaluation_seq"], state["evaluation_at"], state["stopped"]) == (
        RUN_ID,
        seq,
        wire["evaluation_at"],
        False,
    )
    assert state["reset_epoch"] == 0 and not state["pending"] and not state["emitted"]
    assert (
        result["source_quality_ok"] and not result["new_intents"] and not result["refresh_requests"]
    )
    switch = result["nodes"]["switch"]
    assert switch["selected_port"] == port
    assert switch["reason"] == "switch:" + port
    for target, terminal in (
        ("case_1", "one"),
        ("case_2", "two"),
        ("default", "default"),
        ("unknown", "uncertain"),
    ):
        expected = "TRUE" if port == target else "SKIPPED"
        assert (
            result["nodes"][terminal]["raw"] == result["nodes"][terminal]["effective"] == expected
        )


def exact_view(owner, path, record, result):
    reply = owner.get(path + "/live-view")
    assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
    view = reply.json()
    assert datetime.fromisoformat(view.pop("as_of")).tzinfo is not None
    assert (
        view["mode"],
        view["run_id"],
        view["workflow_id"],
        view["workflow_version"],
        view["approval_hash"],
        view["evaluation_seq"],
        view["evaluation_at"],
    ) == (
        "DRY_RUN",
        RUN_ID,
        GRAPH.workflow_id,
        1,
        record["approval_hash"],
        result["state"]["evaluation_seq"],
        result["state"]["evaluation_at"],
    )
    assert view["clock"]["status"] == "manual" and not view["stopped"]
    assert not view["pending_count"] and not view["intent_count"] and not view["committed_enrolled"]
    assert view["committed"] is view["committed_group"] is view["committed_mixed"] is None
    assert {row["node_id"]: row["result"] for row in view["nodes"]} == result["nodes"]
    return view


def assert_ledgers(before, after, record, events, results):
    old_app, old_mode = before
    app, mode = after
    assert app == old_app
    assert {key for key, rows in app.items() if rows} == {
        "workflows",
        "workflow_versions",
        "run_imports",
    }
    [version] = app["workflow_versions"]
    assert (
        version["workflow_id"],
        version["version"],
        version["checksum"],
        version["definition"],
    ) == (
        GRAPH.workflow_id,
        1,
        record["approval_hash"],
        record["data"],
    )
    payload = {"graph": record["data"], "groups": [], "children": []}
    [pin] = app["run_imports"]
    assert (pin["run_id"], pin["status"], pin["payload"], pin["payload_hash"]) == (
        RUN_ID,
        "imported",
        payload,
        canonical_sha256(payload),
    )
    [prior] = old_mode["runs"]
    assert (prior["owner_ref"], prior["run_id"], prior["definition"], prior["payload_hash"]) == (
        OWNER,
        RUN_ID,
        payload,
        pin["payload_hash"],
    )
    assert (prior["evaluation_seq"], prior["state"]) == (1, results[0]["state"])
    assert mode["runs"] == [{**prior, "evaluation_seq": 2, "state": results[1]["state"]}]
    for key in mode.keys() - {"runs", "evaluations", "observation_refs"}:
        assert not old_mode[key] and not mode[key]

    stored = sorted(mode["evaluations"], key=lambda row: row["evaluation_seq"])
    assert stored[:1] == old_mode["evaluations"]
    for seq, (row, wire, result) in enumerate(zip(stored, events, results, strict=True), 1):
        assert (row["run_id"], row["event_id"], row["evaluation_seq"], row["input_hash"]) == (
            RUN_ID,
            wire["event_id"],
            seq,
            canonical_sha256(wire),
        )
        assert (row["input"], row["result"]) == (wire, result)
        assert datetime.fromisoformat(row["committed_at"]).tzinfo is not None
    assert datetime.fromisoformat(stored[0]["committed_at"]) < datetime.fromisoformat(
        stored[1]["committed_at"]
    )

    def references(rows):
        return sorted((r["run_id"], r["observation_id"], r["content_hash"]) for r in rows)

    assert all(row in mode["observation_refs"] for row in old_mode["observation_refs"])
    for ledger, cuts in ((old_mode, events[:1]), (mode, events)):
        assert references(ledger["observation_refs"]) == sorted(
            (RUN_ID, s["observation_id"], canonical_sha256(s))
            for wire in cuts
            for s in wire["observations"]
        )


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_ordinary_run_delta_reaches_same_native_stream(
    monkeypatch, tmp_path, sequence_owner
):
    reader, app_dsn, dry_dsn = sequence_owner
    assert_disposable(app_dsn, dry_dsn)
    record = {"data": GRAPH.model_dump(mode="json"), "approval_hash": GRAPH.approval_hash()}
    saved = reader.put(
        ROOT + "/workflows/" + GRAPH.workflow_id,
        json={"expected_version": 0, "definition": record["data"]},
    )
    assert (saved.status_code, saved.json()) == (200, record)
    path = ROOT + "/dry-runs/" + RUN_ID
    started = reader.post(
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
    events = (wire_evaluation(0, Truth.FALSE), wire_evaluation(1, Truth.TRUE))
    e1 = reader.post(path + "/evaluate", json=events[0])
    assert e1.status_code == 200, e1.json()
    first = e1.json()
    assert_evaluation(first, events[0], 1, "case_2")
    initial = reader.get(path + "/detail")
    assert initial.status_code == 200 and initial.headers["cache-control"] == "no-store"
    detail = initial.json()
    assert (detail["definition"], detail["state"], detail["latest"]) == (
        record,
        first["state"],
        first,
    )
    prior_history = reader.get(path + "/evaluations")
    assert (prior_history.status_code, prior_history.json()) == (
        200,
        {"data": [first], "next_cursor": None},
    )
    initial_view = exact_view(reader, path, record, first)
    with psycopg.connect(app_dsn) as conn:
        writer = create_session(conn, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
    assert writer[0] != reader.cookies.get(SESSION_COOKIE)
    before = typed_roundtrip_rows(app_dsn, dry_dsn)

    web = Path(__file__).resolve().parents[3] / "apps/web"
    with fixture_https(monkeypatch, tmp_path, web / "dist") as (origin, spki):
        result = subprocess.run(
            ["node", "tests/strategy-ordinary-delta-real.mjs"],
            cwd=web,
            input=json.dumps(
                {
                    "origin": origin,
                    "spki": spki,
                    "reader": [reader.cookies.get(SESSION_COOKIE), reader.cookies.get(CSRF_COOKIE)],
                    "writer": writer,
                    "detail": detail,
                    "snapshot": initial_view,
                    "event": events[1],
                }
            ),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    assert result.returncode == 0, result.stderr[-4200:]
    native = json.loads(result.stdout)
    second = native["evaluation"]
    assert_evaluation(second, events[1], 2, "case_1")
    assert native["view"] == exact_view(reader, path, record, second)
    history = reader.get(path + "/evaluations")
    assert (history.status_code, history.json()) == (
        200,
        {"data": [first, second], "next_cursor": None},
    )
    assert native["history"] == history.json()
    detail2 = reader.get(path + "/detail")
    assert (detail2.status_code, detail2.json()) == (
        200,
        {**detail, "state": second["state"], "latest": second},
    )
    assert_ledgers(before, typed_roundtrip_rows(app_dsn, dry_dsn), record, events, (first, second))

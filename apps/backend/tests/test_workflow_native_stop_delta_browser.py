"""An ordinary operator Stop replaces the current view on the same native stream."""

import asyncio
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_core import edge, node
from test_workflow_db import ISSUER, OWNER, ROOT
from test_workflow_retirement_release_browser import assert_disposable
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.types import utc_string
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE
from autoaxe.infrastructure.sessions import create_session

RUN = "s282-native-stop-delta"
PATH = ROOT + "/dry-runs/" + RUN
AT = datetime(2026, 11, 27, 15, tzinfo=UTC)
EXPIRY = utc_string(AT + timedelta(seconds=30))
GRAPH = Graph.model_validate(
    {
        "workflow_id": "s282-ordinary-latch",
        "workflow_version": 1,
        "name": "S282 ordinary latch",
        "reset_policy": {"calendar_version": XNYS_VERSION},
        "nodes": [
            node(
                "signal",
                "indicator",
                series_id="s282-fixture-signal",
                unit="index",
                operator="GTE",
                threshold="10",
                trigger="level",
                freshness_seconds=15,
            ),
            node("hold", "latch", hits=1, expires_seconds=30),
            node("out", "condition_result"),
        ],
        "edges": [edge("signal", "hold"), edge("hold", "out")],
    }
)


def seed_event():
    assert in_regular_session(AT, XNYS_VERSION)
    return Evaluation(
        event_id="s282-first",
        evaluation_at=AT,
        observations=(
            Observation(
                observation_id="s282-original",
                series_id="s282-fixture-signal",
                unit="index",
                value="11",
                source_event_at=AT,
                available_at=AT,
                quality="fixture",
            ),
        ),
    ).model_dump(mode="json")


def live_view(owner):
    reply = owner.get(PATH + "/live-view")
    assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
    body = reply.json()
    assert datetime.fromisoformat(body.pop("as_of")).tzinfo is not None
    return body


def passive_transport(app, rows, trace):
    """Observe exact original stop/stream responses without changing either body."""

    async def wrapped(scope, receive, send):
        route = (scope.get("method"), scope.get("path"))
        stop = route == ("POST", PATH + "/stop")
        if scope["type"] != "http" or not (stop or route == ("GET", PATH + "/stream")):
            await app(scope, receive, send)
            return
        receipt = {"parts": []}
        trace["stop" if stop else "stream"].append(receipt)
        if stop:
            receipt["before"] = await asyncio.to_thread(rows)

        async def observe(message):
            if message["type"] == "http.response.start":
                receipt["status"] = message["status"]
                receipt["headers"] = dict(message["headers"])
                if stop:
                    receipt["after"] = await asyncio.to_thread(rows)
            elif message["type"] == "http.response.body" and message.get("body"):
                receipt["parts"].append(message["body"])
            await send(message)

        await app(scope, receive, observe)

    return wrapped


def assert_exact_delta(before, after, record, wire, first, stopped):
    old_app, old_mode = before
    app, mode = after
    assert app == old_app
    assert {name for name, rows in app.items() if rows} == {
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
    ) == (GRAPH.workflow_id, 1, record["approval_hash"], record["data"])
    payload = {"graph": record["data"], "groups": [], "children": []}
    digest = canonical_sha256(payload)
    [pin] = app["run_imports"]
    assert (pin["run_id"], pin["status"], pin["payload"], pin["payload_hash"]) == (
        RUN,
        "imported",
        payload,
        digest,
    )
    [prior] = old_mode["runs"]
    assert (prior["owner_ref"], prior["run_id"], prior["definition"], prior["payload_hash"]) == (
        OWNER,
        RUN,
        payload,
        digest,
    )
    assert (prior["evaluation_seq"], prior["state"], prior["stopped"]) == (1, first["state"], False)
    assert mode["runs"] == [{**prior, "state": stopped, "stopped": True}]
    assert old_mode["stop_audit"] == []
    [audit] = mode["stop_audit"]
    assert (audit["run_id"], audit["reason"]) == (RUN, "operator")
    assert all(old_mode[k] == mode[k] for k in mode.keys() - {"runs", "stop_audit"})
    [saved_evaluation] = mode["evaluations"]
    assert saved_evaluation["run_id"] == RUN and saved_evaluation["evaluation_seq"] == 1
    assert saved_evaluation["event_id"] == wire["event_id"]
    assert (
        saved_evaluation["input"],
        saved_evaluation["input_hash"],
        saved_evaluation["result"],
    ) == (wire, canonical_sha256(wire), first)
    committed = datetime.fromisoformat(saved_evaluation["committed_at"])
    audited = datetime.fromisoformat(audit["created_at"])
    assert committed.tzinfo is not None and audited.tzinfo is not None and committed < audited
    [original] = wire["observations"]
    assert mode["observation_refs"] == [
        {
            "run_id": RUN,
            "observation_id": original["observation_id"],
            "content_hash": canonical_sha256(original),
        }
    ]
    assert not any(
        rows
        for name, rows in mode.items()
        if name not in {"runs", "stop_audit", "evaluations", "observation_refs"}
    )


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_ordinary_operator_stop_delta_masks_current_view_not_history(
    monkeypatch, tmp_path, sequence_owner
):
    signed_stop_roundtrip(monkeypatch, tmp_path, sequence_owner)


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_ordinary_terminal_delta_disables_only_plain_evaluation_controls(
    monkeypatch, tmp_path, sequence_owner
):
    signed_stop_roundtrip(monkeypatch, tmp_path, sequence_owner, terminal_controls=True)


def signed_stop_roundtrip(monkeypatch, tmp_path, sequence_owner, *, terminal_controls=False):
    owner, app, mode = sequence_owner
    assert_disposable(app, mode)

    def ledger():
        return typed_roundtrip_rows(app, mode)

    data, approval = GRAPH.model_dump(mode="json"), GRAPH.approval_hash()
    record = {"data": data, "approval_hash": approval}
    saved = owner.put(
        ROOT + "/workflows/" + GRAPH.workflow_id, json={"expected_version": 0, "definition": data}
    )
    assert (saved.status_code, saved.json()) == (200, record)
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": GRAPH.workflow_id,
            "workflow_version": 1,
            "approval_hash": approval,
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=RUN).model_dump(mode="json"),
    )
    wire = seed_event()
    seeded = owner.post(PATH + "/evaluate", json=wire)
    assert (seeded.status_code, seeded.headers["cache-control"]) == (200, "no-store")
    first = seeded.json()
    state = first["state"]
    assert (state["run_id"], state["evaluation_seq"], state["evaluation_at"], state["stopped"]) == (
        RUN,
        1,
        utc_string(AT),
        False,
    )
    assert state["stop_reason"] is None and first["source_quality_ok"]
    assert first["new_intents"] == first["refresh_requests"] == [] and not state["pending"]
    assert all(n["raw"] == n["effective"] == "TRUE" for n in first["nodes"].values())
    latch = state["memory"]["hold"]
    assert (latch["hits"], latch["expires"]) == (1, EXPIRY)
    assert latch["last_ref"] == canonical_sha256(["s282-original"])
    history = {"data": [first], "next_cursor": None}
    loaded = owner.get(PATH + "/detail")
    assert (loaded.status_code, loaded.headers["cache-control"]) == (200, "no-store")
    detail = loaded.json()
    assert (detail["definition"], detail["state"], detail["latest"]) == (record, state, first)

    snapshot = live_view(owner)
    assert (
        snapshot["mode"],
        snapshot["run_id"],
        snapshot["workflow_id"],
        snapshot["workflow_version"],
        snapshot["approval_hash"],
        snapshot["evaluation_seq"],
        snapshot["evaluation_at"],
    ) == ("DRY_RUN", RUN, GRAPH.workflow_id, 1, approval, 1, state["evaluation_at"])
    assert snapshot["clock"]["status"] == "manual" and not snapshot["committed_enrolled"]
    assert snapshot["stopped"] is False and snapshot["stop_reason"] is None
    assert snapshot["pending_count"] == snapshot["intent_count"] == 0
    assert {n["node_id"]: n["result"] for n in snapshot["nodes"]} == first["nodes"]
    [active_latch] = [n for n in snapshot["nodes"] if n["node_id"] == "hold"]
    assert (active_latch["expires_at"], active_latch["required_hits"]) == (EXPIRY, 1)
    assert snapshot["next_reset_at"] == state["cycle"]["last_close"]

    stopped = {**state, "stopped": True, "stop_reason": "operator"}
    masked = {
        **snapshot,
        "stopped": True,
        "stop_reason": "operator",
        "next_reset_at": None,
        "nodes": [{**node, "result": None, "expires_at": None} for node in snapshot["nodes"]],
    }
    with psycopg.connect(app) as conn:
        b = create_session(conn, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
    a = (owner.cookies.get(SESSION_COOKIE), owner.cookies.get(CSRF_COOKIE))
    assert a[0] != b[0] and a[1] != b[1]
    before = ledger()
    trace = {"stop": [], "stream": []}
    web = Path(__file__).resolve().parents[3] / "apps/web"
    with (
        monkeypatch.context() as tls_scope,
        fixture_https(
            tls_scope,
            tmp_path,
            web / "dist",
            wrap_app=lambda app: passive_transport(app, ledger, trace),
        ) as (origin, spki),
    ):
        browser = subprocess.run(
            ["node", "tests/strategy-ordinary-stop-delta-real.mjs"],
            cwd=web,
            input=json.dumps(
                {
                    "origin": origin,
                    "spki": spki,
                    "a": a,
                    "b": b,
                    "detail": detail,
                    "snapshot": snapshot,
                    "masked": masked,
                    "expiry": EXPIRY,
                    "terminalControls": terminal_controls,
                }
            ),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    assert browser.returncode == 0, browser.stderr[-4500:]
    native = json.loads(browser.stdout)
    [stop] = trace["stop"]
    [stream] = trace["stream"]
    assert stop["before"] == before
    assert_exact_delta(before, stop["after"], record, wire, first, stopped)
    assert stop["status"] == native["stop"]["status"] == 200
    assert stop["headers"][b"cache-control"].decode() == native["stop"]["cache"] == "no-store"
    assert stop["headers"][b"x-request-id"].decode() == native["stop"]["id"]
    raw_stop = b"".join(stop["parts"]).decode()
    assert raw_stop == native["stop"]["raw"] and json.loads(raw_stop) == stopped
    assert stream["status"] == 200 and stream["headers"][b"cache-control"] == b"no-store"
    assert stream["headers"][b"x-request-id"].decode() == native["streamId"]
    frames = []
    for raw in b"".join(stream["parts"]).decode().split("\n\n"):
        if raw:
            event, body = raw.splitlines()
            frames.append([event.removeprefix("event: "), body.removeprefix("data: ")])
    assert [f for f in frames if f[0] != "heartbeat"] == native["dataFrames"]
    assert native["heartbeat"] in frames
    assert live_view(owner) == masked
    assert native["history"] == history
    assert owner.get(PATH + "/evaluations").json() == history
    assert owner.get(PATH + "/detail").json() == {**detail, "state": stopped}
    assert ledger() == stop["after"]
    if terminal_controls:
        # Compare presentation only, after authentic Stop, stream, history and DB evidence.
        assert native["terminalControls"] == {"evaluateDisabled": True, "enqueueDisabled": True}, (
            "Exact saved ordinary run has an accepted terminal view, but its plain controls are "
            "still enabled (native disabled flags)"
        )

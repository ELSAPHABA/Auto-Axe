"""Signed ordinary history opens one bounded, explicit page at a time."""

import asyncio
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_retirement_release_browser import assert_disposable
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE

RUN = "s280-ordinary-history"
RUN_PATH = ROOT + "/dry-runs/" + RUN
HISTORY = RUN_PATH + "/evaluations"


def definition():
    return Graph.model_validate(
        {
            "workflow_id": "s280-history-paging",
            "workflow_version": 1,
            "name": "S280 bounded ordinary history",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "signal",
                    "indicator",
                    series_id="s280-fixture-signal",
                    unit="index",
                    operator="GTE",
                    threshold="10",
                    trigger="level",
                    freshness_seconds=5,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "out")],
        }
    )


def event_wires():
    t0 = datetime(2026, 11, 27, 15, tzinfo=UTC)
    for seq in range(1, 22):
        at = t0 + timedelta(seconds=seq - 1)
        assert in_regular_session(at, XNYS_VERSION)
        source = Observation(
            series_id="s280-fixture-signal",
            observation_id=f"s280-raw-{seq:02}",
            unit="index",
            value="11" if seq % 2 else "9",
            source_event_at=at,
            available_at=at,
            quality="fixture",
        )
        yield Evaluation(
            event_id=f"s280-e{seq:02}", evaluation_at=at, observations=(source,)
        ).model_dump(mode="json")


def capture_history(app, rows, observed):
    """Sample protected rows and pass through the exact authorized response."""

    async def wrapped(scope, receive, send):
        if (scope["type"], scope.get("method"), scope.get("path")) != ("http", "GET", HISTORY):
            await app(scope, receive, send)
            return
        before = await asyncio.to_thread(rows)
        status, headers, parts = None, {}, []

        async def relay(message):
            nonlocal status, headers
            if message["type"] == "http.response.start":
                status, headers = message["status"], dict(message["headers"])
            if message["type"] == "http.response.body":
                parts.append(message.get("body", b""))
                if not message.get("more_body"):
                    after = await asyncio.to_thread(rows)
                    observed.append(
                        (scope["query_string"], status, headers, b"".join(parts), before, after)
                    )
            await send(message)

        await app(scope, receive, relay)

    return wrapped


def verify_seed(ledger, record, wires, results):
    app, mode = ledger
    data, approval = record["data"], record["approval_hash"]
    payload = {"graph": data, "groups": [], "children": []}
    digest = canonical_sha256(payload)
    assert {key for key, rows in app.items() if rows} == {
        "workflows",
        "workflow_versions",
        "run_imports",
    }
    [head] = app["workflows"]
    assert (head["workflow_id"], head["latest_version"], head["owner_ref"]) == (
        data["workflow_id"],
        1,
        OWNER,
    )
    [version] = app["workflow_versions"]
    assert (
        version["workflow_id"],
        version["version"],
        version["definition"],
        version["checksum"],
    ) == (data["workflow_id"], 1, data, approval)
    [pinned] = app["run_imports"]
    assert (pinned["run_id"], pinned["status"], pinned["payload"], pinned["payload_hash"]) == (
        RUN,
        "imported",
        payload,
        digest,
    )
    [run] = mode["runs"]
    assert (
        run["run_id"],
        run["owner_ref"],
        run["definition"],
        run["payload_hash"],
        run["evaluation_seq"],
        run["state"],
        run["stopped"],
    ) == (RUN, OWNER, payload, digest, 21, results[-1]["state"], False)
    assert not any(
        rows for key, rows in mode.items() if key not in {"runs", "evaluations", "observation_refs"}
    )
    records = sorted(mode["evaluations"], key=lambda row: row["evaluation_seq"])
    assert len(records) == len(results) == len(wires) == 21
    for seq, (row, wire, result) in enumerate(zip(records, wires, results, strict=True), 1):
        assert (row["run_id"], row["evaluation_seq"], row["event_id"], row["input_hash"]) == (
            RUN,
            seq,
            wire["event_id"],
            canonical_sha256(wire),
        )
        assert (row["input"], row["result"]) == (wire, result)
        assert datetime.fromisoformat(row["committed_at"]).tzinfo is not None
    assert sorted(
        (row["run_id"], row["observation_id"], row["content_hash"])
        for row in mode["observation_refs"]
    ) == sorted(
        (RUN, raw["observation_id"], canonical_sha256(raw))
        for wire in wires
        for raw in wire["observations"]
    )


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_ordinary_history_next_page_retains_latest_run_view(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    assert_disposable(app_dsn, dry_dsn)
    graph = definition()
    record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
    saved = owner.put(
        ROOT + "/workflows/" + graph.workflow_id,
        json={"expected_version": 0, "definition": record["data"]},
    )
    assert (saved.status_code, saved.json()) == (200, record)
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": record["approval_hash"],
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=RUN).model_dump(mode="json"),
    )
    wires = tuple(event_wires())
    originals = []
    for seq, wire in enumerate(wires, 1):
        reply = owner.post(RUN_PATH + "/evaluate", json=wire)
        assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
        result = reply.json()
        state = result["state"]
        assert (
            state["run_id"],
            state["evaluation_seq"],
            state["evaluation_at"],
            state["stopped"],
        ) == (RUN, seq, wire["evaluation_at"], False)
        assert result["source_quality_ok"] is True
        assert result["refresh_requests"] == result["new_intents"] == []
        out = result["nodes"]["out"]
        assert out["raw"] == out["effective"] == ("TRUE" if seq % 2 else "FALSE")
        assert out["input_refs"] == [wire["observations"][0]["observation_id"]]
        originals.append(result)
    first = {"data": originals[:20], "next_cursor": 20}
    tail = {"data": originals[20:], "next_cursor": None}
    for params, value in (({}, first), ({"after": 20}, tail)):
        reply = owner.get(HISTORY, params=params)
        assert (reply.status_code, reply.headers["cache-control"], reply.json()) == (
            200,
            "no-store",
            value,
        )
    latest = owner.get(RUN_PATH + "/detail")
    assert (latest.status_code, latest.headers["cache-control"]) == (200, "no-store")
    detail = latest.json()
    assert (detail["definition"], detail["state"], detail["latest"]) == (
        record,
        originals[-1]["state"],
        originals[-1],
    )

    def rows():
        return typed_roundtrip_rows(app_dsn, dry_dsn)

    before = rows()
    verify_seed(before, record, wires, originals)
    observed = []
    web = Path(__file__).resolve().parents[3] / "apps/web"
    try:
        with (
            monkeypatch.context() as native_scope,
            fixture_https(
                native_scope,
                tmp_path,
                web / "dist",
                wrap_app=lambda app: capture_history(app, rows, observed),
            ) as (origin, spki),
        ):
            process = subprocess.run(
                ["node", "tests/strategy-ordinary-history-paging-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        "origin": origin,
                        "spki": spki,
                        "sid": owner.cookies.get(SESSION_COOKIE),
                        "csrf": owner.cookies.get(CSRF_COOKIE),
                        "detail": detail,
                        "first": first,
                        "tail": tail,
                    }
                ),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
                check=False,
            )
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr or ""
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace")
        stage = [line for line in stderr.splitlines() if line.startswith("s280: ")]
        pytest.fail(
            f"Native timeout {exc.timeout}s; stages={stage}; ASGI reads={[r[:2] for r in observed]}"
        )
    assert rows() == before
    assert all(entry == exit_ == before for _, _, _, _, entry, exit_ in observed)
    if process.returncode:
        excerpt = "\n".join(process.stderr.splitlines()[:32])
        pytest.fail(
            f"Native exit {process.returncode}; ASGI reads={[r[:2] for r in observed]}\n{excerpt}",
            pytrace=False,
        )

    native = json.loads(process.stdout)
    assert len({r["id"] for r in native["pages"]}) == 3
    for (query, status, headers, raw, _, _), wire, wanted, expected in zip(
        observed, native["pages"], (b"", b"after=20", b""), (first, tail, first), strict=True
    ):
        assert (query, status, headers[b"cache-control"], headers[b"x-request-id"]) == (
            wanted,
            200,
            b"no-store",
            wire["id"].encode("ascii"),
        )
        assert raw.decode("utf-8") == wire["body"] and json.loads(raw) == expected
    assert owner.get(RUN_PATH + "/detail").json() == detail
    assert rows() == before

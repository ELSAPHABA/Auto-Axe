"""One signed latest-view stream can coalesce without losing ordinary history."""

import asyncio
import json
import os
import subprocess
from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_db import ISSUER, OWNER, ROOT
from test_workflow_retirement_release_browser import assert_disposable
from test_workflow_sequence_db import sequence_owner as sequence_owner
from test_workflow_switch import definition, inputs

from autoaxe.adapters import workflow_stream
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Graph, RunState, Truth
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE
from autoaxe.infrastructure.sessions import create_session

RUN = "s278-latest-coalescing"
GRAPH = Graph.model_validate(
    {
        **definition(),
        "workflow_id": "s278-ordinary-switch",
        "name": "S278 ordinary Switch view and history",
        "reset_policy": {"calendar_version": XNYS_VERSION},
        "risk": {},
    }
)
PATH = ROOT + "/dry-runs/" + RUN


def event_wire(index, a, b):
    event = inputs(index, a, b)
    source = tuple(row for row in event.observations if row.series_id in {"signal", "halt"})
    assert in_regular_session(event.evaluation_at, XNYS_VERSION) and len(source) == 2
    assert all(row.source_event_at == row.available_at == event.evaluation_at for row in source)
    return event.model_copy(
        update={"event_id": f"s278-e{index + 1}", "observations": source}
    ).model_dump(mode="json")


def causal_probe(monkeypatch, app, rows, trace):
    """Gate the real iterator after its first yield; forward every ASGI message as is."""
    verified_latest = asyncio.Event()
    open_stream = workflow_stream.open_stream

    async def controlled(request, read):
        if request.url.path != PATH + "/stream":
            return await open_stream(request, read)

        def observe_read():
            view = read()
            trace["polls"].append(view.data["evaluation_seq"])
            return view

        response = await open_stream(request, observe_read)
        frames = response.body_iterator

        async def wait_after_snapshot():
            first = True
            async with aclosing(frames):
                async for frame in frames:
                    yield frame
                    if first:
                        first = False
                        assert frame.startswith("event: workflow.snapshot\n")
                        # The response middleware may prefetch after the first yield;
                        # this wrapper does not ask the product iterator for another frame.
                        await asyncio.wait_for(verified_latest.wait(), timeout=10)
                        trace["order"].append("producer-released")

        response.body_iterator = wait_after_snapshot()
        return response

    monkeypatch.setattr(workflow_stream, "open_stream", controlled)

    async def wrapped(scope, receive, send):
        key = (scope.get("method"), scope.get("path"))
        if scope["type"] != "http":
            await app(scope, receive, send)
            return

        if key == ("GET", PATH + "/stream"):
            trace["order"].append("stream-entered")

            async def stream_reply(message):
                await send(message)
                if message["type"] == "http.response.start":
                    trace["stream"].append((message["status"], dict(message["headers"])))
                if message["type"] != "http.response.body" or not message.get("body"):
                    return
                original = message["body"]
                trace["frames"].append(original)
                if original.startswith(b"event: workflow.snapshot\n"):
                    trace["order"].append("snapshot-forwarded")
                elif original.startswith(b"event: workflow.delta\n"):
                    trace["order"].append("delta-forwarded")

            await app(scope, receive, stream_reply)
            return

        is_write = key == ("POST", PATH + "/evaluate")
        if not is_write and key != ("GET", PATH + "/live-view"):
            await app(scope, receive, send)
            return

        status, headers, parts = None, {}, []

        async def ordinary_reply(message):
            nonlocal status, headers
            if message["type"] == "http.response.start":
                status, headers = message["status"], dict(message["headers"])
            if message["type"] != "http.response.body":
                await send(message)
                return
            parts.append(message.get("body", b""))
            if message.get("more_body") or status != 200:
                await send(message)
                return
            body = b"".join(parts)
            data = json.loads(body)
            if is_write:
                seq = data["state"]["evaluation_seq"]
                durable = await asyncio.to_thread(rows)
                trace["writes"].append((seq, status, headers, body, durable))
                trace["order"].append(f"durable-{seq}")
                await send(message)
                trace["order"].append(f"reply-{seq}-forwarded")
                return
            await send(message)
            if data["evaluation_seq"] == 3 and trace["order"][-4:] == [
                "durable-2",
                "reply-2-forwarded",
                "durable-3",
                "reply-3-forwarded",
            ]:
                trace["latest"].append((headers, body))
                trace["order"].append("latest-3-forwarded")
                verified_latest.set()

        await app(scope, receive, ordinary_reply)

    return wrapped


def assert_evaluation(result, wire, seq, selected, values):
    state = result["state"]
    assert (
        state["run_id"],
        state["evaluation_seq"],
        state["evaluation_at"],
        state["reset_epoch"],
        state["stopped"],
        state["stop_reason"],
    ) == (RUN, seq, wire["evaluation_at"], 0, False, None)
    assert not any(
        state.get(k)
        for k in ("pending", "emitted", "refresh_attempted", "children", "action_activations")
    )
    assert result["source_quality_ok"] is True
    assert result["new_intents"] == result["refresh_requests"] == []
    supplied = {sample["series_id"]: sample for sample in wire["observations"]}
    a, b = (supplied[k] for k in ("signal", "halt"))
    assert (a["value"], b["value"]) == values
    refs = [a["observation_id"], b["observation_id"]]
    nodes = result["nodes"]
    for key, sample in (("a", a), ("b", b)):
        current = nodes[key]
        truth = "FALSE" if sample["value"] == "0" else "TRUE"
        assert (
            current["raw"],
            current["effective"],
            current["reason"],
            current["value"],
            current["input_refs"],
        ) == (truth, truth, "evaluated", sample["value"], [sample["observation_id"]])
    switch = nodes["switch"]
    assert (
        switch["raw"],
        switch["effective"],
        switch["selected_port"],
        switch["reason"],
        switch["input_refs"],
    ) == ("TRUE", "TRUE", selected, "switch:" + selected, refs)
    for key, port in (
        ("one", "case_1"),
        ("two", "case_2"),
        ("default", "default"),
        ("uncertain", "unknown"),
    ):
        active = selected == port
        expected = (
            ("TRUE", "condition_result", refs) if active else ("SKIPPED", "unselected_path", [])
        )
        assert (nodes[key]["raw"], nodes[key]["reason"], nodes[key]["input_refs"]) == expected
        assert nodes[key]["effective"] == nodes[key]["raw"]


def exact_view(owner, record, result):
    response = owner.get(PATH + "/live-view")
    assert (response.status_code, response.headers["cache-control"]) == (200, "no-store")
    data = response.json()
    assert datetime.fromisoformat(data.pop("as_of")).tzinfo is not None
    assert (
        data["mode"],
        data["run_id"],
        data["workflow_id"],
        data["workflow_version"],
        data["approval_hash"],
        data["evaluation_seq"],
        data["evaluation_at"],
    ) == (
        "DRY_RUN",
        RUN,
        GRAPH.workflow_id,
        1,
        record["approval_hash"],
        result["state"]["evaluation_seq"],
        result["state"]["evaluation_at"],
    )
    assert data["clock"]["status"] == "manual" and not data["committed_enrolled"]
    assert not data["stopped"] and not data["pending_count"] and not data["intent_count"]
    assert data["committed"] is data["committed_group"] is data["committed_mixed"] is None
    assert {row["node_id"]: row["result"] for row in data["nodes"]} == result["nodes"]
    return data


def assert_ledgers(snapshots, record, wires, results):
    old_app, old_mode = snapshots[0]
    assert {key for key, data in old_app.items() if data} == {
        "workflows",
        "workflow_versions",
        "run_imports",
    }
    payload = {"graph": record["data"], "groups": [], "children": []}
    digest = canonical_sha256(payload)
    [head] = old_app["workflows"]
    assert (head["workflow_id"], head["latest_version"], head["owner_ref"]) == (
        GRAPH.workflow_id,
        1,
        OWNER,
    )
    [version] = old_app["workflow_versions"]
    assert (
        version["workflow_id"],
        version["version"],
        version["checksum"],
        version["definition"],
    ) == (GRAPH.workflow_id, 1, record["approval_hash"], record["data"])
    [pin] = old_app["run_imports"]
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
    durable = []
    for seq, (app, mode) in enumerate(snapshots, 1):
        assert app == old_app
        assert mode["runs"] == [
            {**prior, "evaluation_seq": seq, "state": results[seq - 1]["state"]}
        ]
        assert not any(
            rows
            for key, rows in mode.items()
            if key not in {"runs", "evaluations", "observation_refs"}
        )
        stored = sorted(mode["evaluations"], key=lambda row: row["evaluation_seq"])
        assert len(stored) == seq and stored[:-1] == durable
        row = stored[-1]
        wire = wires[seq - 1]
        assert (row["run_id"], row["event_id"], row["evaluation_seq"], row["input_hash"]) == (
            RUN,
            wire["event_id"],
            seq,
            canonical_sha256(wire),
        )
        assert (row["input"], row["result"]) == (wire, results[seq - 1])
        at = datetime.fromisoformat(row["committed_at"])
        assert at.tzinfo is not None
        if durable:
            assert datetime.fromisoformat(durable[-1]["committed_at"]) < at
        durable = stored
        assert sorted(
            (row["run_id"], row["observation_id"], row["content_hash"])
            for row in mode["observation_refs"]
        ) == sorted(
            (RUN, source["observation_id"], canonical_sha256(source))
            for original in wires[:seq]
            for source in original["observations"]
        )


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_same_stream_coalesces_latest_without_losing_ordinary_history(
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
    started = reader.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": GRAPH.workflow_id,
            "workflow_version": 1,
            "approval_hash": record["approval_hash"],
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=RUN).model_dump(mode="json"),
    )
    wires = (
        event_wire(0, Truth.FALSE, Truth.TRUE),
        event_wire(1, Truth.TRUE, Truth.TRUE),
        event_wire(2, Truth.FALSE, Truth.FALSE),
    )
    first_reply = reader.post(PATH + "/evaluate", json=wires[0])
    assert (first_reply.status_code, first_reply.headers["cache-control"]) == (200, "no-store")
    first = first_reply.json()
    assert_evaluation(first, wires[0], 1, "case_2", ("0", "1"))
    initial = reader.get(PATH + "/detail")
    assert (initial.status_code, initial.headers["cache-control"]) == (200, "no-store")
    detail = initial.json()
    assert (detail["definition"], detail["state"], detail["latest"]) == (
        record,
        first["state"],
        first,
    )
    old_history = reader.get(PATH + "/evaluations")
    assert (old_history.status_code, old_history.json()) == (
        200,
        {"data": [first], "next_cursor": None},
    )
    snapshot = exact_view(reader, record, first)

    with psycopg.connect(app_dsn) as conn:
        writer = create_session(conn, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
    assert writer[0] != reader.cookies.get(SESSION_COOKIE)

    def rows():
        return typed_roundtrip_rows(app_dsn, dry_dsn)

    before = rows()
    trace = {"order": [], "stream": [], "frames": [], "writes": [], "latest": [], "polls": []}

    web = Path(__file__).resolve().parents[3] / "apps/web"
    try:
        with (
            monkeypatch.context() as native_scope,
            fixture_https(
                native_scope,
                tmp_path,
                web / "dist",
                wrap_app=lambda app: causal_probe(native_scope, app, rows, trace),
            ) as (origin, spki),
        ):
            process = subprocess.run(
                ["node", "tests/strategy-ordinary-coalesced-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        "origin": origin,
                        "spki": spki,
                        "reader": [
                            reader.cookies.get(SESSION_COOKIE),
                            reader.cookies.get(CSRF_COOKIE),
                        ],
                        "writer": writer,
                        "detail": detail,
                        "snapshot": snapshot,
                        "events": wires[1:],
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
            stderr = stderr.decode("utf-8", errors="replace")
        stages = [line for line in stderr.splitlines() if line.startswith("s278: ")]
        pytest.fail(f"Native timeout {exc.timeout}s; stages={stages}, ASGI order={trace['order']}")
    if process.returncode:
        pytest.fail(
            f"Native exit {process.returncode}; ASGI order={trace['order']}\n"
            f"{process.stderr[-4200:]}",
            pytrace=False,
        )

    native = json.loads(process.stdout)
    assert trace["order"] == [
        "stream-entered",
        "snapshot-forwarded",
        "durable-2",
        "reply-2-forwarded",
        "durable-3",
        "reply-3-forwarded",
        "latest-3-forwarded",
        "producer-released",
        "delta-forwarded",
    ]
    [initial_poll, *later_polls] = trace["polls"]
    assert initial_poll == 1 and len(later_polls) >= 2 and set(later_polls) == {3}
    [(status, stream_headers)] = trace["stream"]
    assert (status, stream_headers[b"cache-control"], stream_headers[b"x-request-id"]) == (
        200,
        b"no-store",
        native["streamId"].encode("ascii"),
    )
    # CDP exposes the EventSource data string, not HTTP/TLS framing.
    captured = [
        (f"event: {frame['eventName']}\ndata: {frame['data']}\n\n").encode()
        for frame in native["frames"]
    ]
    assert len(captured) >= 3 and trace["frames"][: len(captured)] == captured
    assert [body.splitlines()[0] for body in trace["frames"][2:]] == [b"event: heartbeat"] * (
        len(trace["frames"]) - 2
    )
    [(latest_headers, latest_body)] = trace["latest"]
    assert latest_headers[b"cache-control"] == b"no-store"
    assert latest_headers[b"x-request-id"] == native["latest"]["id"].encode("ascii")
    assert latest_body.decode("utf-8") == native["latest"]["body"]

    results = [first]
    durable = [before]
    for response, witness in zip(native["responses"], trace["writes"], strict=True):
        seq, status, headers, body, committed = witness
        assert (status, headers[b"cache-control"], headers[b"x-request-id"]) == (
            200,
            b"no-store",
            response["id"].encode("ascii"),
        )
        assert body.decode("utf-8") == response["body"]
        result = json.loads(body)
        selected, values = ("case_1", ("11", "1")) if seq == 2 else ("default", ("0", "0"))
        assert_evaluation(result, wires[seq - 1], seq, selected, values)
        results.append(result)
        durable.append(committed)
    assert len(durable) == 3
    assert_ledgers(durable, record, wires, results)
    assert rows() == durable[-1]
    latest = exact_view(reader, record, results[-1])
    assert native["view"] == latest
    history = reader.get(PATH + "/evaluations")
    assert (history.status_code, history.headers["cache-control"], history.json()) == (
        200,
        "no-store",
        {"data": results, "next_cursor": None},
    )
    assert native["history"] == history.json()
    detail3 = reader.get(PATH + "/detail")
    assert (detail3.status_code, detail3.json()) == (
        200,
        {**detail, "state": results[-1]["state"], "latest": results[-1]},
    )
    assert rows() == durable[-1]

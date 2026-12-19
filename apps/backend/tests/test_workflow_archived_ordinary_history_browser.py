"""A signed owner can page the original ordinary run after Stop, release and v1 archive."""

import asyncio
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path

import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_db import ROOT
from test_workflow_ordinary_history_overlap_browser import seed_owner_history
from test_workflow_ordinary_history_paging_browser import HISTORY, RUN, RUN_PATH, verify_seed
from test_workflow_retirement_release_browser import assert_disposable
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE

DETAIL = RUN_PATH + "/detail"
STREAM = RUN_PATH + "/stream"


def ok(reply):
    assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
    return reply.json()


def archive_seed(owner, rows, v1, active):
    initial_app, initial_mode = rows()
    stopped_reply = owner.post(RUN_PATH + "/stop")
    assert stopped_reply.request.method == "POST" and stopped_reply.request.content == b""
    stopped = ok(stopped_reply)
    assert stopped == {**active["state"], "stopped": True, "stop_reason": "operator"}
    after_stop_app, after_stop_mode = rows()
    [run] = initial_mode["runs"]
    [audit] = after_stop_mode["stop_audit"]
    assert (audit["run_id"], audit["reason"]) == (RUN, "operator")
    assert datetime.fromisoformat(audit["created_at"]).tzinfo is not None
    assert after_stop_app == initial_app
    assert after_stop_mode == {
        **initial_mode,
        "runs": [{**run, "stopped": True, "state": stopped}],
        "stop_audit": [audit],
    }

    release_reply = owner.post(ROOT + "/run-reservations/" + RUN + "/release")
    assert release_reply.request.content == b""
    release = ok(release_reply)
    workflow_id = v1["data"]["workflow_id"]
    assert (release["run_id"], release["workflow_id"], release["workflow_version"]) == (
        RUN,
        workflow_id,
        1,
    )
    assert release["status"] == "released"
    released_app, released_mode = rows()
    [release_marker] = released_app["run_reference_releases"]
    assert (release_marker["run_id"], release_marker["disposition"]) == (RUN, "released")
    released_at = datetime.fromisoformat(release_marker["released_at"])
    assert released_at.tzinfo is not None
    assert released_at == datetime.fromisoformat(release["released_at"])
    assert released_app == {**initial_app, "run_reference_releases": [release_marker]}
    assert released_mode == after_stop_mode

    old = v1["data"]
    new_graph = Graph.model_validate(
        {
            **old,
            "workflow_version": 2,
            "name": "S292 canonical v2, not this retained run",
            "nodes": [
                {**n, "config": {**n["config"], "threshold": "12"}}
                if n["node_id"] == "signal"
                else n
                for n in old["nodes"]
            ],
        }
    )
    v2 = {"data": new_graph.model_dump(mode="json"), "approval_hash": new_graph.approval_hash()}
    assert v2["approval_hash"] != v1["approval_hash"]
    path = ROOT + "/workflows/" + workflow_id
    assert ok(owner.put(path, json={"expected_version": 1, "definition": v2["data"]})) == v2
    assert ok(owner.get(path, params={"version": 1})) == v1
    prearchive_app, prearchive_mode = rows()
    [head] = prearchive_app["workflows"]
    assert (head["workflow_id"], head["latest_version"], head["retired_at"]) == (
        workflow_id,
        2,
        None,
    )
    assert len(prearchive_app["workflow_versions"]) == 2
    versions = {row["version"]: row for row in prearchive_app["workflow_versions"]}
    assert versions[1] == initial_app["workflow_versions"][0]
    assert (versions[2]["workflow_id"], versions[2]["checksum"], versions[2]["definition"]) == (
        workflow_id,
        v2["approval_hash"],
        v2["data"],
    )
    assert prearchive_app == {
        **released_app,
        "workflows": [head],
        "workflow_versions": prearchive_app["workflow_versions"],
    }
    assert prearchive_mode == after_stop_mode

    archived = owner.delete(path + "/versions/1")
    assert (archived.status_code, archived.headers["cache-control"], archived.content) == (
        204,
        "no-store",
        b"",
    )
    inactive_v1 = owner.get(path, params={"version": 1})
    assert (inactive_v1.status_code, inactive_v1.headers["cache-control"]) == (404, "no-store")
    assert ok(owner.get(path, params={"version": 2})) == ok(owner.get(path)) == v2
    final_app, final_mode = rows()
    [archive_marker] = final_app["workflow_version_archives"]
    assert (archive_marker["workflow_id"], archive_marker["workflow_version"]) == (workflow_id, 1)
    assert datetime.fromisoformat(archive_marker["archived_at"]).tzinfo is not None
    assert final_app == {**prearchive_app, "workflow_version_archives": [archive_marker]}
    assert final_mode == after_stop_mode
    detail = ok(owner.get(DETAIL))
    assert detail == {
        **active,
        "state": stopped,
        "reservation_status": "released",
        "definition_archived": True,
    }
    live = ok(owner.get(RUN_PATH + "/live-view"))
    assert datetime.fromisoformat(live.pop("as_of")).tzinfo is not None
    assert (
        live["run_id"],
        live["workflow_id"],
        live["workflow_version"],
        live["approval_hash"],
    ) == (
        RUN,
        workflow_id,
        1,
        v1["approval_hash"],
    )
    assert (live["evaluation_seq"], live["evaluation_at"], live["stop_reason"]) == (
        21,
        stopped["evaluation_at"],
        "operator",
    )
    assert live["stopped"] and not live["committed_enrolled"] and live["next_reset_at"] is None
    assert {node["node_id"] for node in live["nodes"]} == {"signal", "out"}
    assert all(node["result"] is None and node["expires_at"] is None for node in live["nodes"])
    assert rows() == (final_app, final_mode)
    return v2, detail, live, (final_app, final_mode)


def passive_receipts(app, rows, receipts):
    async def wrapped(scope, receive, send):
        path = scope.get("path")
        if (scope["type"], scope.get("method")) != ("http", "GET") or path not in {
            DETAIL,
            STREAM,
            HISTORY,
        }:
            await app(scope, receive, send)
            return
        receipt = {"path": path, "query": scope["query_string"], "parts": []}
        receipts.append(receipt)
        if path != STREAM:
            receipt["before"] = await asyncio.to_thread(rows)

        async def observe(message):
            if message["type"] == "http.response.start":
                receipt["status"] = message["status"]
                receipt["headers"] = dict(message["headers"])
            elif message["type"] == "http.response.body":
                receipt["parts"].append(message.get("body", b""))
                if path != STREAM and not message.get("more_body"):
                    receipt["after"] = await asyncio.to_thread(rows)
            await send(message)

        await app(scope, receive, observe)

    return wrapped


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_stopped_released_archived_v1_retains_ordinary_paged_history(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    assert_disposable(app_dsn, dry_dsn)

    def rows():
        return typed_roundtrip_rows(app_dsn, dry_dsn)

    v1, wires, results, active, first, tail = seed_owner_history(owner)
    verify_seed(rows(), v1, wires, results)
    v2, detail, live, before = archive_seed(owner, rows, v1, active)
    for params, expected in (({}, first), ({"after": 20}, tail)):
        assert ok(owner.get(HISTORY, params=params)) == expected
    assert tail["data"] == [detail["latest"]] and not detail["latest"]["state"]["stopped"]
    assert detail["latest"]["nodes"]["signal"]["effective"] == "TRUE"
    assert rows() == before

    receipts = []
    web = Path(__file__).resolve().parents[3] / "apps/web"
    try:
        with (
            monkeypatch.context() as native_scope,
            fixture_https(
                native_scope,
                tmp_path,
                web / "dist",
                wrap_app=lambda app: passive_receipts(app, rows, receipts),
            ) as (origin, spki),
        ):
            process = subprocess.run(
                ["node", "tests/strategy-archived-ordinary-history-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        "origin": origin,
                        "spki": spki,
                        "sid": owner.cookies.get(SESSION_COOKIE),
                        "csrf": owner.cookies.get(CSRF_COOKIE),
                        "v2": v2,
                        "detail": detail,
                        "live": live,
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
            stderr = stderr.decode("utf-8", errors="replace")
        stages = [line for line in stderr.splitlines() if line.startswith("s292: ")]
        pytest.fail(f"Native timeout {exc.timeout}s; stages={stages}; reads={len(receipts)}")
    assert rows() == before
    if process.returncode:
        excerpt = "\n".join(process.stderr.splitlines()[:36])
        traces = [(r["path"], r["query"], r.get("status")) for r in receipts]
        pytest.fail(
            f"Native exit {process.returncode}; ASGI reads={traces}\n{excerpt}", pytrace=False
        )
    native = json.loads(process.stdout)
    assert [(r["path"], r["query"]) for r in receipts] == [
        (DETAIL, b""),
        (STREAM, b""),
        (HISTORY, b""),
        (HISTORY, b"after=20"),
        (HISTORY, b""),
    ]
    stream = receipts[1]
    assert (stream["status"], stream["headers"][b"cache-control"]) == (200, b"no-store")
    assert stream["headers"][b"x-request-id"].decode("ascii") == native["streamId"]
    assert stream["headers"][b"content-type"].startswith(b"text/event-stream")
    snapshot = native["snapshot"]
    frames = b"".join(stream["parts"]).decode("utf-8").split("\n\n")
    snapshots = [frame for frame in frames if frame.startswith("event: workflow.snapshot\n")]
    assert snapshots == ["event: workflow.snapshot\ndata: " + snapshot]
    assert json.loads(snapshot)["data"] == live
    assert len({native["streamId"], *(receipt["id"] for receipt in native["reads"])}) == 5
    for actual, read, expected in zip(
        [receipts[0], *receipts[2:]], native["reads"], (detail, first, tail, first), strict=True
    ):
        assert (actual["status"], actual["headers"][b"cache-control"]) == (200, b"no-store")
        assert actual["headers"][b"x-request-id"].decode("ascii") == read["id"]
        assert actual["before"] == actual["after"] == before
        assert read["url"] == actual["path"] + (
            "?" + actual["query"].decode("ascii") if actual["query"] else ""
        )
        body = b"".join(actual["parts"])
        assert body.decode("utf-8") == read["body"] and json.loads(body) == expected
    assert native["reads"][1]["body"] == native["reads"][3]["body"]
    assert rows() == before
    print(
        "S292 ordinary stopped/released/archived v1 distinct from latest v2; "
        "signed exact detail/terminal stream and bounded 1–20/21/1–20 originals; "
        "all 21 source refs/results durably retained, browser mutation-free."
    )

"""Signed comparison of retained versions that differ only in Sequence input order."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_db import OWNER, ROOT
from test_workflow_retirement_release_browser import assert_disposable
from test_workflow_sequence_db import sequence_owner as sequence_owner
from test_workflow_sequence_edge_order_db import definitions as ordered_graphs

from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE

ID = "s286-retained-sequence-order"
NAME = "S286 retained Sequence inputs"
DIRTY = "S286 local edit outside version comparison"
PATH = ROOT + "/workflows/" + ID


def definitions():
    return [
        Graph.model_validate(
            {
                **graph.model_dump(mode="json"),
                "workflow_id": ID,
                "workflow_version": version,
                "name": NAME,
            }
        )
        for version, graph in enumerate(ordered_graphs(), 1)
    ]


def capture_exact_reads(app, seen):
    """Pass through each original version response, without a delivery barrier."""
    versions = {b"version=1": 1, b"version=2": 2}

    async def wrapped(scope, receive, send):
        version = versions.get(scope.get("query_string"))
        if (
            scope["type"] != "http"
            or (scope.get("method"), scope.get("path")) != ("GET", PATH)
            or version is None
        ):
            await app(scope, receive, send)
            return

        status, headers, parts = None, {}, []

        async def observe(message):
            nonlocal status, headers
            if message["type"] == "http.response.start":
                status, headers = message["status"], dict(message["headers"])
            elif message["type"] == "http.response.body":
                parts.append(message.get("body", b""))
                if not message.get("more_body"):
                    seen.append((version, status, headers, b"".join(parts)))
            await send(message)

        await app(scope, receive, observe)

    return wrapped


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_version_compare_shows_exact_saved_sequence_input_reordering(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app, mode = sequence_owner
    assert_disposable(app, mode)
    left, right = definitions()
    assert left.model_dump(mode="json", exclude={"workflow_version", "edges"}) == right.model_dump(
        mode="json", exclude={"workflow_version", "edges"}
    )
    assert left.edges == tuple(reversed(right.edges)) and left.edges[1] == right.edges[1]
    assert left.order() == right.order()
    assert left.approval_hash() != right.approval_hash()
    records = []
    for n, graph in enumerate((left, right), 1):
        record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
        response = owner.put(PATH, json={"expected_version": n - 1, "definition": record["data"]})
        assert (response.status_code, response.headers["cache-control"], response.json()) == (
            200,
            "no-store",
            record,
        )
        records.append(record)

    baseline = typed_roundtrip_rows(app, mode)
    control, dry = baseline
    assert {table for table, rows in control.items() if rows} == {"workflows", "workflow_versions"}
    assert not any(dry.values())
    [head] = control["workflows"]
    assert (head["workflow_id"], head["owner_ref"], head["latest_version"], head["retired_at"]) == (
        ID,
        OWNER,
        2,
        None,
    )
    assert {
        row["version"]: (row["workflow_id"], row["checksum"], row["definition"])
        for row in control["workflow_versions"]
    } == {n: (ID, record["approval_hash"], record["data"]) for n, record in enumerate(records, 1)}

    seen = []
    web = Path(__file__).resolve().parents[3] / "apps/web"
    try:
        with (
            monkeypatch.context() as tls_scope,
            fixture_https(
                tls_scope,
                tmp_path,
                web / "dist",
                wrap_app=lambda app: capture_exact_reads(app, seen),
            ) as (origin, spki),
        ):
            native = subprocess.run(
                ["node", "tests/strategy-sequence-compare-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        "origin": origin,
                        "spki": spki,
                        "sid": owner.cookies.get(SESSION_COOKIE),
                        "csrf": owner.cookies.get(CSRF_COOKIE),
                        "records": records,
                        "dirty": DIRTY,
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
        stages = [line for line in stderr.splitlines() if line.startswith("s286: ")]
        pytest.fail(f"Native timeout at {exc.timeout}s; stages={stages}")
    assert typed_roundtrip_rows(app, mode) == baseline
    assert native.returncode == 0, native.stderr[-4200:]
    observed = json.loads(native.stdout)
    assert json.loads(observed["clean"]) == records[1]["data"]
    assert json.loads(observed["dirty"]) == {**records[1]["data"], "name": DIRTY}
    assert observed["dirty"] == observed["retained"] == observed["redo"]
    assert observed["clean"] == observed["undo"]

    assert sorted(r[0] for r in seen) == [1, 2]
    request_ids = set()
    for n, status, headers, body in seen:
        wire = observed["wire"][str(n)]
        assert status == 200 and headers[b"cache-control"] == b"no-store"
        assert headers[b"x-request-id"].decode("ascii") == wire["id"]
        assert wire["body"] == body.decode("utf-8") and json.loads(body) == records[n - 1]
        request_ids.add(wire["id"])
        exact = owner.get(PATH, params={"version": n})
        assert (exact.status_code, exact.headers["cache-control"], exact.json()) == (
            200,
            "no-store",
            records[n - 1],
        )
    assert len(request_ids) == 2 and typed_roundtrip_rows(app, mode) == baseline
    # The only RED assertion is display, after the exact responses, generic diff and no writes.
    assert observed["configured"] == {
        "panels": 1,
        "before": ["a · result", "b · result"],
        "after": ["b · result", "a · result"],
        "explicitlyConfigured": True,
    }, "Stored comparison shows the generic edge-order change but not exact Sequence lists"

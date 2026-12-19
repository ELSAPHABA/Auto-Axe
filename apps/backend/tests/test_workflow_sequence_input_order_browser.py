"""Signed editors read the configured order from actual saved Sequence graphs."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_owner as sequence_owner
from test_workflow_sequence_edge_order_db import definitions as ordered_graphs

from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
@pytest.mark.parametrize("current_version", [1, 2], ids=["AB-v1", "BA-v2"])
def test_signed_sequence_input_order_shows_current_saved_configuration(
    sequence_owner, monkeypatch, tmp_path, current_version
):
    owner, app_dsn, dry_dsn = sequence_owner
    ab, ba = ordered_graphs()
    # Each isolated catalogue serves only the current version of this same nominal ID.
    layout = {
        **ab.model_dump(mode="json")["presentation"],
        "sequence": {"x": 360, "y": 324},
        "out": {"x": 610, "y": 329},
    }
    records = []
    endpoint = ROOT + "/workflows/" + ab.workflow_id
    for version, graph in enumerate((ab, ba)[:current_version], 1):
        stored = Graph.model_validate(
            {**graph.model_dump(mode="json"), "workflow_version": version, "presentation": layout}
        )
        record = {"data": stored.model_dump(mode="json"), "approval_hash": stored.approval_hash()}
        saved = owner.put(
            endpoint, json={"expected_version": version - 1, "definition": record["data"]}
        )
        assert (saved.status_code, saved.headers["cache-control"], saved.json()) == (
            200,
            "no-store",
            record,
        )
        records.append(record)
    if current_version == 2:
        assert records[0]["data"]["edges"] == list(reversed(records[1]["data"]["edges"]))
        assert {
            k: v for k, v in records[0]["data"].items() if k not in {"edges", "workflow_version"}
        } == {k: v for k, v in records[1]["data"].items() if k not in {"edges", "workflow_version"}}

    def rows():
        return typed_roundtrip_rows(app_dsn, dry_dsn)

    before = rows()
    app_rows, mode_rows = before
    assert {table for table, values in app_rows.items() if values} == {
        "workflow_versions",
        "workflows",
    }
    assert not any(mode_rows.values())
    [head] = app_rows["workflows"]
    assert head["created_at"] is not None
    assert head == {
        "workflow_id": ab.workflow_id,
        "latest_version": current_version,
        "owner_ref": OWNER,
        "retired_at": None,
        "created_at": head["created_at"],
    }
    assert {
        (row["workflow_id"], row["version"]): (row["definition"], row["checksum"])
        for row in app_rows["workflow_versions"]
    } == {
        (ab.workflow_id, v): (record["data"], record["approval_hash"])
        for v, record in enumerate(records, 1)
    }

    web = Path(__file__).resolve().parents[3] / "apps/web"
    try:
        with (
            monkeypatch.context() as native_scope,
            fixture_https(native_scope, tmp_path, web / "dist") as (origin, spki),
        ):
            result = subprocess.run(
                ["node", "tests/strategy-sequence-input-order-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        "origin": origin,
                        "spki": spki,
                        "sid": owner.cookies.get(SESSION_COOKIE),
                        "csrf": owner.cookies.get(CSRF_COOKIE),
                        "record": records[-1],
                        "expected": ["a", "b"] if current_version == 1 else ["b", "a"],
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
        stages = [line for line in stderr.splitlines() if line.startswith("s276: ")]
        pytest.fail(f"Native timeout at {exc.timeout}s; stages={stages}")
    assert rows() == before
    if result.returncode:
        excerpt = "\n".join(result.stderr.splitlines()[:36])
        pytest.fail(
            f"Native exit {result.returncode}; sampled DB unchanged\n{excerpt}", pytrace=False
        )

    observed = json.loads(result.stdout)
    assert observed["version"] == current_version and observed["visits"] == 2
    assert observed["order"] == (["a", "b"] if current_version == 1 else ["b", "a"])
    for version, record in enumerate(records, 1):
        pinned = owner.get(endpoint, params={"version": version})
        assert (pinned.status_code, pinned.headers["cache-control"], pinned.json()) == (
            200,
            "no-store",
            record,
        )
    assert rows() == before

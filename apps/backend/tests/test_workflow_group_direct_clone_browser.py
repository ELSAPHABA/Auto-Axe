"""A native Group toolbar clone preserves a saved Unicode name within its contract."""

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_workflow_browser import fixture_https, group_reweight_rows
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.stock_groups import GroupPolicy, StockGroup
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE

RETAINED = "S233-" + "가" * 119 + "🧪"
FULL_NAME = RETAINED + "한끝값"
CLONE_NAME = RETAINED + " 복제"


def versions():
    a = {"instrument_id": "fixture:S233-A:equity", "exchange": "XNYS", "weight": "1.125"}
    b = {
        "instrument_id": "fixture:S233-B:etf",
        "exchange": "ARCX",
        "instrument_type": "etf",
        "weight": "3.75",
    }
    c = {
        "instrument_id": "fixture:S233-C:equity",
        "exchange": "XNAS",
        "weight": "0.687500000000000013",
    }
    older = {
        "group_id": "s233-source-group",
        "version": 1,
        "name": "S233 역사적 그룹",
        "description": "Historical fixed-weight fixture",
        "tags": ["history", "fixture"],
        "weighting_method": "fixed",
        "members": [a, b],
    }
    source = {
        **older,
        "version": 2,
        "name": FULL_NAME,
        "description": "Latest fixed-weight fixture",
        "tags": ["clone-scope", "ordered-decimals"],
        "members": [b, c, {**a, "weight": "1.375"}],
    }
    short = {**older, "group_id": "s233-short-group", "name": "짧은 그룹"}
    return tuple(StockGroup.model_validate(g) for g in (older, source, short))


def seed_groups_and_pins(owner):
    older, source, short = versions()
    at = datetime(2026, 11, 27, 15, tzinfo=UTC)
    policy = GroupPolicy(as_of=at, reference_at=at - timedelta(minutes=1), session_id="2026-11-27")
    records = []
    for group in (older, source, short):
        wire = group.model_dump(mode="json")
        record = {"data": wire, "checksum": group.checksum()}
        saved = owner.put(
            ROOT + "/groups/" + group.group_id,
            json={"expected_version": group.version - 1, "definition": wire},
        )
        assert (saved.status_code, saved.json()) == (200, record)
        records.append(record)
        if group == short:
            continue
        graph = Graph.model_validate(
            {
                "workflow_id": "s233-source-roster-pin",
                "workflow_version": group.version,
                "name": f"S233 source roster reference v{group.version}",
                "reset_policy": {"calendar_version": XNYS_VERSION},
                "nodes": [
                    node(
                        "weighted",
                        "group_condition",
                        group_id=group.group_id,
                        group_version=group.version,
                        group_checksum=group.checksum(),
                        policy_checksum=policy.checksum(),
                        metric="GROUP_WEIGHTED_RETURN",
                        threshold="1",
                    ),
                    node("out", "condition_result"),
                ],
                "edges": [edge("weighted", "out")],
            }
        )
        graph_wire = graph.model_dump(mode="json")
        result = owner.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": graph.workflow_version - 1, "definition": graph_wire},
        )
        assert (result.status_code, result.json()) == (
            200,
            {"data": graph_wire, "approval_hash": graph.approval_hash()},
        )
    return records


def observe_clone(app, app_dsn, dry_dsn, observed):
    async def wrapped(scope, receive, send):
        label = None
        if scope["type"] == "http":
            path = scope["path"]
            if (
                scope["method"] == "GET"
                and path == ROOT + "/groups"
                and scope["query_string"] == b"limit=20"
            ):
                label = "local-check"
            elif scope["method"] == "PUT" and path.startswith(ROOT + "/groups/"):
                label = "save"
        if label is None:
            await app(scope, receive, send)
            return

        async def relay(message):
            if message["type"] == "http.response.start":
                observed.append(
                    (label, "reply", path, message["status"], group_reweight_rows(app_dsn, dry_dsn))
                )
            await send(message)

        observed.append((label, "entry", path, None, group_reweight_rows(app_dsn, dry_dsn)))
        await app(scope, receive, relay)

    return wrapped


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_direct_group_clone_keeps_full_unicode_suffix_and_saves_only_new_v1(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    assert len(FULL_NAME) == len(CLONE_NAME) == 128 and len(RETAINED) == 125
    assert FULL_NAME[124] == CLONE_NAME[124] == "🧪"
    assert (
        len(FULL_NAME.encode("utf-16-le")) // 2 == len(CLONE_NAME.encode("utf-16-le")) // 2 == 129
    )
    older, source, short = seed_groups_and_pins(owner)
    old_id, short_id = source["data"]["group_id"], short["data"]["group_id"]
    before = group_reweight_rows(app_dsn, dry_dsn)
    app_before, mode_before = before
    assert not any(mode_before.values())
    assert {row["group_id"] for row in app_before["stock_groups"]} == {old_id, short_id}
    assert len(app_before["stock_group_versions"]) == 3
    assert {
        (r["group_id"], r["group_version"], r["workflow_version"])
        for r in app_before["group_references"]
    } == {(old_id, i, i) for i in (1, 2)}
    observed = []

    def probe(app):
        return observe_clone(app, app_dsn, dry_dsn, observed)

    web = Path(__file__).resolve().parents[3] / "apps/web"
    with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
        finished = subprocess.run(
            ["node", "tests/strategy-group-direct-clone-real.mjs"],
            cwd=web,
            input=json.dumps(
                {
                    "origin": origin,
                    "spki": spki,
                    "sid": owner.cookies.get(SESSION_COOKIE),
                    "csrf": owner.cookies.get(CSRF_COOKIE),
                    "older": older,
                    "source": source,
                    "short": short,
                    "desiredName": CLONE_NAME,
                }
            ),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    assert finished.returncode == 0, (
        finished.stderr[-5800:],
        [row[:4] for row in observed],
        {"sampled_ledgers_unchanged": group_reweight_rows(app_dsn, dry_dsn) == before},
    )
    data = json.loads(finished.stdout)
    draft, short_clone = data["clone"], data["shortClone"]
    clone_id = draft["group_id"]
    assert len({old_id, short_id, short_clone["group_id"], clone_id}) == 4
    assert clone_id.startswith("group-") and short_clone["group_id"].startswith("group-")
    assert short_clone == {
        **short["data"],
        "group_id": short_clone["group_id"],
        "version": 1,
        "name": short["data"]["name"] + " 복제",
    }
    assert draft == {**source["data"], "group_id": clone_id, "version": 1, "name": CLONE_NAME}
    group = StockGroup.model_validate(draft)
    assert group.model_dump(mode="json") == draft
    clone_record = {"data": draft, "checksum": group.checksum()}
    assert data["request"] == {"expected_version": 0, "definition": draft}
    assert data["saved"] == data["reloaded"] == clone_record
    assert data["historical"] == [older, source, short]
    assert clone_record["checksum"] != source["checksum"]

    after = group_reweight_rows(app_dsn, dry_dsn)
    clone_path = ROOT + "/groups/" + clone_id
    assert observed == [
        ("local-check", "entry", ROOT + "/groups", None, before),
        ("local-check", "reply", ROOT + "/groups", 200, before),
        ("save", "entry", clone_path, None, before),
        ("save", "reply", clone_path, 200, after),
    ]
    app_after, mode_after = after
    assert mode_before == mode_after
    assert {k for k in app_before if app_before[k] != app_after[k]} == {
        "stock_groups",
        "stock_group_versions",
    }
    for table in ("stock_groups", "stock_group_versions"):
        assert [row for row in app_after[table] if row["group_id"] != clone_id] == app_before[table]
    [head] = [row for row in app_after["stock_groups"] if row["group_id"] == clone_id]
    assert (head["owner_ref"], head["latest_version"], head["retired_at"]) == (OWNER, 1, None)
    [version] = [row for row in app_after["stock_group_versions"] if row["group_id"] == clone_id]
    assert (version["version"], version["checksum"], version["definition"]) == (
        1,
        clone_record["checksum"],
        draft,
    )
    assert version["created_at"]

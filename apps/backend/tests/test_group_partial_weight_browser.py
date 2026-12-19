"""Ordinary signed Group preview checks its exact partial-weight coverage cutoff."""

import json
import os
import subprocess
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_core import BASE, NOW
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.stock_groups import METRICS, GroupPolicy, PriceSample, StockGroup
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE


def sampled_rows(app_dsn, dry_dsn):
    app, mode = typed_roundtrip_rows(app_dsn, dry_dsn)
    with psycopg.connect(app_dsn) as conn:
        for schema, table in (
            ("control", "stock_groups"),
            ("control", "stock_group_versions"),
            ("identity", "user_grants"),
        ):
            app[table] = [
                row[0]
                for row in conn.execute(
                    sql.SQL("SELECT to_jsonb(r) FROM {} AS r ORDER BY to_jsonb(r)").format(
                        sql.Identifier(schema, table)
                    )
                ).fetchall()
            ]
    return app, mode


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_group_preview_inclusive_partial_weight_cutoff(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    group = StockGroup.model_validate(
        {
            "group_id": "s252-partial-weight",
            "version": 1,
            "name": "S252 synthetic weighted group",
            "weighting_method": "fixed",
            "members": [
                {"instrument_id": f"fixture:s252-{symbol}:equity", "exchange": "XNYS", "weight": w}
                for symbol, w in zip("ABCD", ("40", "20.01", "19.99", "20"), strict=True)
            ],
        }
    )
    definition = group.model_dump(mode="json")
    record = {"data": definition, "checksum": group.checksum()}
    exact_url = ROOT + "/groups/" + group.group_id
    saved = owner.put(exact_url, json={"expected_version": 0, "definition": definition})
    assert (saved.status_code, saved.json()) == (200, record)

    policy = GroupPolicy(
        as_of=NOW,
        reference_at=BASE,
        session_id="s252-fixture-session",
        partial=True,
        min_count=3,
        min_coverage="75",
        min_weight_coverage="80",
    )
    samples = [
        PriceSample(
            instrument_id=member.instrument_id,
            observation_id=f"s252-current-{symbol}",
            baseline_id=f"s252-basis-{symbol}",
            price=price,
            baseline="100",
            source_event_at=NOW - timedelta(seconds=age),
            available_at=NOW - timedelta(seconds=age),
            baseline_at=BASE,
            baseline_available_at=BASE,
            session_id=policy.session_id,
            adjustment=policy.adjustment,
            quality="fixture",
        ).model_dump(mode="json")
        for member, symbol, price, age in zip(
            group.members, "ABCD", ("101", "102", "103", "102"), (2, 1, 0, 1), strict=True
        )
    ]
    a, b, c, d = samples
    assert {k: v for k, v in b.items() if not k.endswith("_id")} == {
        k: v for k, v in d.items() if not k.endswith("_id")
    }
    policy_body = policy.model_dump(mode="json")
    bodies = [
        {"version": 1, "policy": policy_body, "samples": frame} for frame in ([a, b, c], [a, d, c])
    ]

    before = sampled_rows(app_dsn, dry_dsn)
    app, mode = before
    assert {name for name, data in app.items() if data} == {
        "stock_groups",
        "stock_group_versions",
        "user_grants",
    }
    assert not any(mode.values())
    [header] = app["stock_groups"]
    assert (
        header["group_id"],
        header["owner_ref"],
        header["latest_version"],
        header["retired_at"],
    ) == (group.group_id, OWNER, 1, None)
    [version] = app["stock_group_versions"]
    assert (
        version["group_id"],
        version["version"],
        version["checksum"],
        version["definition"],
    ) == (
        group.group_id,
        1,
        record["checksum"],
        definition,
    )

    web = Path(__file__).resolve().parents[3] / "apps/web"
    with fixture_https(monkeypatch, tmp_path, web / "dist") as (origin, spki):
        result = subprocess.run(
            ["node", "tests/strategy-group-partial-weight-real.mjs"],
            cwd=web,
            input=json.dumps(
                {
                    "origin": origin,
                    "spki": spki,
                    "sid": owner.cookies.get(SESSION_COOKIE),
                    "csrf": owner.cookies.get(CSRF_COOKIE),
                    "record": record,
                    "bodies": bodies,
                    "policyChecksum": policy.checksum(),
                }
            ),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    assert result.returncode == 0, result.stderr[-4000:]
    accepted, refused = json.loads(result.stdout)
    for snapshot, body, omitted, weights, quality, reason in (
        (accepted, bodies[0], d, "80", "fixture", None),
        (refused, bodies[1], b, "79.99", "UNKNOWN", "insufficient_coverage"),
    ):
        assert (
            snapshot["group_id"],
            snapshot["version"],
            snapshot["group_checksum"],
            snapshot["policy_checksum"],
            snapshot["policy"],
        ) == (group.group_id, 1, record["checksum"], policy.checksum(), policy_body)
        assert (
            snapshot["quality"],
            snapshot["reason"],
            snapshot["valid_count"],
            snapshot["total_count"],
            snapshot["coverage"],
            snapshot["weight_coverage"],
        ) == (quality, reason, 3, 4, "75", weights)
        assert snapshot["excluded"] == {omitted["instrument_id"]: "missing"}
        assert snapshot["derived_inputs"] == {}
        assert snapshot["input_refs"] == {
            s["instrument_id"]: [s["observation_id"], s["baseline_id"]] for s in body["samples"]
        }
        assert snapshot["source_times"] == {
            s["instrument_id"]: s["source_event_at"] for s in body["samples"]
        }
        assert snapshot["returns"] == {
            s["instrument_id"]: value for s, value in zip(body["samples"], "123", strict=True)
        }
    assert {
        name: accepted["metrics"][name]
        for name in (
            "GROUP_COVERAGE",
            "GROUP_AVG_RETURN",
            "GROUP_WEIGHTED_RETURN",
            "GROUP_UP_PCT",
            "GROUP_DOWN_PCT",
            "GROUP_FLAT_PCT",
        )
    } == {
        "GROUP_COVERAGE": "75",
        "GROUP_AVG_RETURN": "2",
        "GROUP_WEIGHTED_RETURN": "1.749875",
        "GROUP_UP_PCT": "100",
        "GROUP_DOWN_PCT": "0",
        "GROUP_FLAT_PCT": "0",
    }
    assert refused["metrics"] == {**dict.fromkeys(METRICS), "GROUP_COVERAGE": "75"}
    assert sampled_rows(app_dsn, dry_dsn) == before

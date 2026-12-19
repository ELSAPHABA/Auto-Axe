"""A genuine Group aggregate preview cannot overwrite edited synthetic inputs."""

import asyncio
import json
import os
import subprocess
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_core import group_definition, group_inputs
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.stock_groups import StockGroup, aggregate
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE


def hold_first_aggregate(app, endpoint, rows, ready, release, entries, produced):
    async def wrapped(scope, receive, send):
        if scope["type"] != "http" or (scope["method"], scope["path"]) != ("POST", endpoint):
            await app(scope, receive, send)
            return

        attempt = len(entries) + 1
        entries.append(rows())
        submitted, body, original = [], [], []
        status, headers = None, {}

        async def tee_receive():
            message = await receive()
            if message["type"] == "http.request":
                submitted.append(message.get("body", b""))
            return message

        async def relay(message):
            nonlocal status, headers
            if attempt == 1:
                original.append(message)
            if message["type"] == "http.response.start":
                status, headers = message["status"], dict(message["headers"])
            if message["type"] == "http.response.body":
                body.append(message.get("body", b""))
                if not message.get("more_body"):
                    produced.append((status, headers, b"".join(submitted), b"".join(body), rows()))
                    if attempt == 1:
                        # Release the actual produced response, without changing its messages.
                        ready.touch(exist_ok=False)
                        while not release.exists():
                            await asyncio.sleep(0.01)
                        for chunk in original:
                            await send(chunk)
            if attempt != 1:
                await send(message)

        await app(scope, tee_receive, relay)

    return wrapped


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_late_group_aggregate_cannot_overwrite_edited_input(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    original = group_definition().model_dump(mode="json")
    group = StockGroup.model_validate(
        {
            **original,
            "group_id": "s244-preview-group",
            "name": "S244 synthetic group",
            "weighting_method": "fixed",
            "members": [
                {**member, "weight": weight}
                for member, weight in zip(
                    original["members"], ("2", "0", "1", "1", "1"), strict=True
                )
            ],
        }
    )
    exact_url = ROOT + "/groups/" + group.group_id
    endpoint = exact_url + "/aggregate"
    definition = group.model_dump(mode="json")
    record = {"data": definition, "checksum": group.checksum()}
    saved = owner.put(exact_url, json={"expected_version": 0, "definition": definition})
    assert (saved.status_code, saved.json()) == (200, record)

    policy, base = group_inputs(group)
    policy = policy.model_copy(update={"min_count": 5})
    times = (policy.as_of - timedelta(seconds=i) for i in range(4, -1, -1))
    samples = tuple(
        sample.model_copy(update={"source_event_at": stamp, "available_at": stamp})
        for sample, stamp in zip(base, times, strict=True)
    )
    bodies = [
        {
            "version": 1,
            "policy": policy.model_dump(mode="json"),
            "samples": [sample.model_dump(mode="json") for sample in frame],
        }
        for frame in (samples, samples[1:])
    ]

    def rows():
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

    before = rows()
    app, mode = before
    assert {table for table, data in app.items() if data} == {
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
    ) == (group.group_id, 1, record["checksum"], definition)

    ready, release = tmp_path / "aggregate-produced", tmp_path / "aggregate-release"
    entries, produced = [], []

    def probe(app):
        return hold_first_aggregate(app, endpoint, rows, ready, release, entries, produced)

    web = Path(__file__).resolve().parents[3] / "apps/web"
    with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
        try:
            result = subprocess.run(
                ["node", "tests/strategy-group-aggregate-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        "origin": origin,
                        "spki": spki,
                        "sid": owner.cookies.get(SESSION_COOKIE),
                        "csrf": owner.cookies.get(CSRF_COOKIE),
                        "ready": str(ready),
                        "release": str(release),
                        "endpoint": endpoint,
                        "record": record,
                        "body": bodies[0],
                        "policyChecksum": policy.checksum(),
                    }
                ),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
                check=False,
            )
        finally:
            release.touch(exist_ok=True)
    assert result.returncode == 0, (
        result.stderr[-4000:],
        [row[0] for row in produced],
        ready.exists(),
    )
    observed = json.loads(result.stdout)
    assert observed["readback"] == record
    assert entries == [before, before] and len(produced) == len(observed["wire"]) == 2
    ids = []
    for frame, submitted, produced_row, wire in zip(
        (samples, samples[1:]), bodies, produced, observed["wire"], strict=True
    ):
        status, headers, request_body, response_body, ledger = produced_row
        ids.append(wire["id"])
        assert (status, headers[b"cache-control"], headers[b"x-request-id"]) == (
            200,
            b"no-store",
            wire["id"].encode("ascii"),
        )
        assert json.loads(request_body) == submitted and request_body.decode() == wire["request"]
        assert json.loads(response_body) == aggregate(group, policy, frame).model_dump(mode="json")
        assert response_body.decode() == wire["body"]
        assert ledger == before
    assert ids[0] != ids[1]
    assert rows() == before

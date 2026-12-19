"""A genuine late continuation cannot replace a newer explicit first history page."""

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_db import ROOT
from test_workflow_ordinary_history_paging_browser import (
    HISTORY,
    RUN,
    RUN_PATH,
    definition,
    event_wires,
    verify_seed,
)
from test_workflow_retirement_release_browser import assert_disposable
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.workflow_core import RunState
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE

NEXT = b"after=20"


def hold_initial_next(app, ready, release, rows, entered, produced, delivery):
    """One bounded wait after the real response exists, without changing any message."""
    has_held = False

    async def wrapped(scope, receive, send):
        nonlocal has_held
        if (scope["type"], scope.get("method"), scope.get("path")) != ("http", "GET", HISTORY):
            await app(scope, receive, send)
            return
        query = scope["query_string"]
        hold = query == NEXT and not has_held
        has_held |= hold
        ordinal = len(entered) + 1
        entered.append((ordinal, query))
        before = await asyncio.to_thread(rows)
        original, parts = [], []
        status, headers = None, {}

        async def relay(message):
            nonlocal status, headers
            if message["type"] == "http.response.start":
                status, headers = message["status"], dict(message["headers"])
                await send(message)
                if hold:
                    delivery.append(("headers", ordinal))
                return
            if message["type"] == "http.response.body":
                if hold:
                    original.append(message)
                parts.append(message.get("body", b""))
                if not message.get("more_body"):
                    after = await asyncio.to_thread(rows)
                    produced.append(
                        (ordinal, query, status, headers, b"".join(parts), before, after)
                    )
                    if hold:
                        ready.touch(exist_ok=False)
                        async with asyncio.timeout(15):
                            while not release.exists():
                                await asyncio.sleep(0.01)
                        delivery.append(("release", ordinal))
                        for chunk in original:
                            await send(chunk)
                    else:
                        await send(message)
                    delivery.append(("sent", ordinal))
                    return
            if not hold or message["type"] != "http.response.body":
                await send(message)

        await app(scope, receive, relay)

    return wrapped


def seed_owner_history(owner):
    # The proven S280 21-frame scenario runs here in another disposable database.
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
    wires, results = tuple(event_wires()), []
    for seq, wire in enumerate(wires, 1):
        reply = owner.post(RUN_PATH + "/evaluate", json=wire)
        assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
        result = reply.json()
        state, out = result["state"], result["nodes"]["out"]
        assert (
            state["run_id"],
            state["evaluation_seq"],
            state["evaluation_at"],
            state["stopped"],
        ) == (RUN, seq, wire["evaluation_at"], False)
        assert result["source_quality_ok"] is True
        assert result["refresh_requests"] == result["new_intents"] == []
        assert out["raw"] == out["effective"] == ("TRUE" if seq % 2 else "FALSE")
        assert out["input_refs"] == [wire["observations"][0]["observation_id"]]
        results.append(result)
    first = {"data": results[:20], "next_cursor": 20}
    tail = {"data": results[20:], "next_cursor": None}
    for params, expected in (({}, first), ({"after": 20}, tail)):
        read = owner.get(HISTORY, params=params)
        assert (read.status_code, read.headers["cache-control"], read.json()) == (
            200,
            "no-store",
            expected,
        )
    latest = owner.get(RUN_PATH + "/detail")
    assert (latest.status_code, latest.headers["cache-control"]) == (200, "no-store")
    detail = latest.json()
    assert (detail["definition"], detail["state"], detail["latest"]) == (
        record,
        results[-1]["state"],
        results[-1],
    )
    return record, wires, results, detail, first, tail


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_same_run_late_next_cannot_replace_newer_first_history(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    assert_disposable(app_dsn, dry_dsn)
    record, wires, results, detail, first, tail = seed_owner_history(owner)

    def rows():
        return typed_roundtrip_rows(app_dsn, dry_dsn)

    before = rows()
    verify_seed(before, record, wires, results)
    ready, release = tmp_path / "s289-next-produced", tmp_path / "s289-next-release"
    entered, produced, delivery = [], [], []

    def wrap(app):
        return hold_initial_next(app, ready, release, rows, entered, produced, delivery)

    web = Path(__file__).resolve().parents[3] / "apps/web"
    try:
        with (
            monkeypatch.context() as native_scope,
            fixture_https(native_scope, tmp_path, web / "dist", wrap_app=wrap) as (origin, spki),
        ):
            try:
                process = subprocess.run(
                    ["node", "tests/strategy-ordinary-history-overlap-real.mjs"],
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
                            "ready": str(ready),
                            "release": str(release),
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
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr or ""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        stages = [line for line in stderr.splitlines() if line.startswith("s289: ")]
        pytest.fail(f"Native timeout {exc.timeout}s; stages={stages}; delivery={delivery}")
    assert rows() == before
    if process.returncode:
        excerpt = "\n".join(process.stderr.splitlines()[:34])
        brief = [receipt[:3] for receipt in produced]
        pytest.fail(
            f"Native exit {process.returncode}; produced={brief}; delivery={delivery}\n{excerpt}",
            pytrace=False,
        )
    native = json.loads(process.stdout)
    assert entered == [(1, b""), (2, NEXT), (3, b""), (4, NEXT)]
    assert delivery == [
        ("sent", 1),
        ("headers", 2),
        ("sent", 3),
        ("release", 2),
        ("sent", 2),
        ("sent", 4),
    ]
    assert [row[0] for row in produced] == [1, 2, 3, 4]
    assert native["finished"] == [1, 3, 2, 4]
    assert len({wire["id"] for wire in native["pages"]}) == 4
    for server, browser, expected in zip(
        produced, native["pages"], (first, tail, first, tail), strict=True
    ):
        ordinal, query, status, headers, body, received_rows, sent_rows = server
        assert (ordinal, query, status, headers[b"cache-control"], headers[b"x-request-id"]) == (
            browser["ordinal"],
            browser["query"].encode("ascii"),
            200,
            b"no-store",
            browser["id"].encode("ascii"),
        )
        assert received_rows == sent_rows == before
        assert body.decode("utf-8") == browser["body"] and json.loads(body) == expected
    assert native["pages"][0]["body"] == native["pages"][2]["body"]
    assert native["pages"][1]["body"] == native["pages"][3]["body"]
    assert owner.get(RUN_PATH + "/detail").json() == detail and rows() == before
    print(
        "S289 actual pages produced=[1,2,3,4] delivered=[1,3,2,4]; "
        "four Chromium bodies/IDs match exact ASGI originals. New first #1–20 retained "
        "after old #21 delivered; explicit fresh next displayed #21; latest remains #21."
    )

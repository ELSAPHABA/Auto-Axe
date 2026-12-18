"""Opt-in browser -> actual HTTPS BFF -> disposable PostgreSQL acceptance."""

import asyncio
import base64
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing, contextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from pathlib import Path

import psycopg
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import FileResponse
from starlette.staticfiles import StaticFiles
from test_workflow_core import (
    child_graph,
    edge,
    graph_data,
    group_definition,
    group_inputs,
    node,
)
from test_workflow_core import event as inbox_fixture_event
from test_workflow_db import IMAGE, ISSUER, OTHER, OWNER, ROOT, SCOPES
from test_workflow_group_sequence import pinned_graph
from test_workflow_intraday_market import NOW, REFERENCE, group, price
from test_workflow_market_ingress import market_graph
from test_workflow_mixed_preview import definitions as mixed_definitions
from test_workflow_mixed_preview import mixed_graph
from test_workflow_switch import definition as switch_definition
from test_workflow_switch import inputs as switch_inputs
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import workflow_stream
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.equity_price import SOURCE
from autoaxe.domain.market import Candidate
from autoaxe.domain.stock_groups import GroupPolicy, PriceSample, StockGroup, aggregate
from autoaxe.domain.types import utc_string
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, GroupFrame, RunState, Truth, evaluate
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE
from autoaxe.entrypoints.workflow_market_ingress_cli import run_once
from autoaxe.entrypoints.workflow_mixed_clock_cli import run_once as mixed_once
from autoaxe.infrastructure import workflow_drafts as drafts
from autoaxe.infrastructure import workflow_group_sequence as group_sequence
from autoaxe.infrastructure import workflow_intraday_market as intraday_market
from autoaxe.infrastructure import workflow_lifecycle as lifecycle
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_mixed_sequence as mixed_sequence
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session
from autoaxe.infrastructure.sessions import digest as session_digest
from autoaxe.infrastructure.workflow_mixed_preview import MixedPreviewInput, PinnedPolicy


@contextmanager
def fixture_https(monkeypatch, tmp_path, dist, *, wrap_app=None):
    assert (dist / "index.html").is_file(), "run pnpm build first"
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "disposable local fixture")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), False
        )
        .sign(key, hashes.SHA256())
    )
    certfile, keyfile = tmp_path / "cert.pem", tmp_path / "key.pem"
    certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    spki = base64.b64encode(
        hashlib.sha256(
            key.public_key().public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        ).digest()
    ).decode()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        origin = f"https://127.0.0.1:{port}"
        monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", origin)
        app = create_app()
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="fixture-assets")

        @app.get("/groups", include_in_schema=False)
        @app.get("/workflows", include_in_schema=False)
        def fixture_page():
            return FileResponse(dist / "index.html")

        server = uvicorn.Server(
            uvicorn.Config(
                wrap_app(app) if wrap_app is not None else app,
                host="127.0.0.1",
                port=port,
                ssl_certfile=str(certfile),
                ssl_keyfile=str(keyfile),
                log_level="warning",
                access_log=False,
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.1)
            else:
                pytest.fail("HTTPS fixture not ready")
            yield origin, spki
        finally:
            server.should_exit = True
            thread.join(timeout=10)


def assert_retained_mixed_browser(monkeypatch, tmp_path, *, app, dry, reader, expected):
    assert_retained_history_browser(
        monkeypatch, tmp_path, app=app, dry=dry, reader=reader, expected=expected, lane="mixed"
    )


def assert_retained_history_browser(monkeypatch, tmp_path, *, app, dry, reader, expected, lane):
    web = Path(__file__).resolve().parents[3] / "apps/web"
    records = [row if lane == "ingress" else row.model_dump(mode="json") for row in expected]
    mixed_counts = (
        {
            str(row["ordinal"]): [
                {
                    "path": invocation["path"],
                    "true": sum(n["effective"] == "TRUE" for n in invocation["nodes"].values()),
                    "total": len(invocation["nodes"]),
                }
                for invocation in row["paths"]
                if len(invocation["path"]) == 1 and invocation["nodes"] and row["reason"] == "ready"
            ]
            for row in records
        }
        if lane == "mixed"
        else {}
    )
    with psycopg.connect(app) as c:
        sid, csrf = create_session(c, OWNER, ISSUER, store.db_now(c) + timedelta(hours=1))
    with monkeypatch.context() as env:
        for name, value in (
            ("AUTOAXE_APP_RUNTIME_DSN", app),
            ("AUTOAXE_DRY_RUN_RUNTIME_DSN", dry),
            ("AUTOAXE_MARKET_READ_DSN", reader),
            ("AUTOAXE_BFF_POOL_ENABLED", "false"),
        ):
            env.setenv(name, value)
        with fixture_https(env, tmp_path, web / "dist") as (origin, spki):
            result = subprocess.run(
                ["node", "tests/strategy-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        "origin": origin,
                        "sid": sid,
                        "csrf": csrf,
                        "spki": spki,
                        f"archived{lane.title()}": records,
                        "mixedDirectAuditCounts": mixed_counts,
                    }
                ),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=45,
                check=False,
            )
            assert result.returncode == 0, (result.stderr or "")[:3000]
            assert f"Real browser archived {lane} monitor passed" in result.stdout
            if mixed_counts:
                print("Real Mixed direct audit counts:", json.dumps(mixed_counts, sort_keys=True))


def assert_structural_validation_access(monkeypatch, *, app, origin, graph, owner, other, limited):
    definition = graph.model_dump(mode="json")
    path = "/api/v1/strategy/workflows/validate"

    def session_times():
        with psycopg.connect(app) as c:
            return c.execute(
                "SELECT last_seen_at,idle_expires_at,revoked_at "
                "FROM identity.web_sessions ORDER BY session_hash"
            ).fetchall()

    old_times = session_times()
    with TestClient(create_app(), base_url=origin) as client:

        def post(who, raw, *, csrf_required=True):
            sid, csrf = who
            client.cookies.set(SESSION_COOKIE, sid)
            client.cookies.set(CSRF_COOKIE, csrf)
            headers = {"Origin": origin}
            if csrf_required:
                headers["X-CSRF-Token"] = csrf
            response = client.post(path, json={"definition": raw}, headers=headers)
            assert response.headers["Cache-Control"] == "no-store"
            return response

        result = post(owner, definition)
        assert result.status_code == 200 and result.json() == {"code": "valid"}
        incomplete = post(owner, {**definition, "edges": []})
        assert incomplete.status_code == 200 and incomplete.json() == {
            "code": "invalid_input_arity"
        }
        invalid = post(owner, {**definition, "name": ""})
        assert invalid.status_code == 200 and invalid.json() == {"code": "invalid_graph"}
        for response in (
            post(owner, definition, csrf_required=False),
            post(other, definition),
        ):
            assert response.status_code == 403 and "code" not in response.json()
        with monkeypatch.context() as missing_scope:
            missing_scope.setenv("AUTOAXE_OWNER_SUBJECT_REF", OTHER + "-write-only")
            denied = post(limited, definition)
            assert denied.status_code == 403 and "code" not in denied.json()
    # The isolated validation calls (unlike ordinary GET navigation) do not renew sessions.
    assert session_times() == old_times


@contextmanager
def child_browser_progress(enabled, *, fixture_events=None):
    """On timed-out local Chromium, record only safe stage labels."""
    try:
        yield
    except subprocess.TimeoutExpired as exc:
        if not enabled:
            raise
        stderr = exc.stderr or ""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        labels = [
            line
            for line in stderr.splitlines()
            if line.startswith(
                (
                    "child-preview: ",
                    "child-drag: ",
                    "child-card: ",
                    "child-name: ",
                    "branch-edges: ",
                    "nested-branch: ",
                    "mixed-ready-child: ",
                    "clipboard-shortcuts: ",
                    "retained-latch: ",
                    "active-overview: ",
                    "manual-evaluation-reply: ",
                    "inbox-reply: ",
                    "group-quantitative: ",
                    "group-reweight: ",
                    "committed-intraday-revision: ",
                    "committed-intraday-permission: ",
                    "run-session-expiry: ",
                    "run-reconnect: ",
                    "workflow-import: ",
                    "typed-workflow-roundtrip: ",
                    "manual-save-reply: ",
                    "manual-history-reply: ",
                    "workflow-cycle-repair: ",
                    "workflow-draft-conflict: ",
                )
            )
        ]
        fixture_stage = f"; target fixture: {fixture_events}" if fixture_events is not None else ""
        pytest.fail(f"Chromium timed out after {exc.timeout}s; progress: {labels}{fixture_stage}")


def expire_run_fixture_session(app, old_sid, new_sid):
    old, new = session_digest(old_sid), session_digest(new_sid)
    assert old != new
    with psycopg.connect(app, connect_timeout=3) as conn:

        def authority_metadata(key):
            return conn.execute(
                "SELECT s.subject_ref,s.auth_version,s.revoked_at,s.last_seen_at,"
                "s.absolute_expires_at,g.auth_version,g.revoked_at,"
                "s.idle_expires_at>clock_timestamp(),s.absolute_expires_at>clock_timestamp() "
                "FROM identity.web_sessions s JOIN identity.user_grants g USING(subject_ref) "
                "WHERE s.session_hash=%s AND s.subject_ref=%s FOR UPDATE OF s",
                (key, OWNER),
            ).fetchone()

        before = authority_metadata(old)
        fresh = authority_metadata(new)
        assert before is not None and fresh is not None
        assert before[0] == fresh[0] == OWNER
        assert before[1] == fresh[1] == before[5] == fresh[5]
        assert before[2] is before[6] is fresh[2] is fresh[6] is None
        assert before[-2:] == fresh[-2:] == (True, True)
        updated = conn.execute(
            "UPDATE identity.web_sessions "
            "SET idle_expires_at=clock_timestamp()-interval '1 second' "
            "WHERE session_hash=%s AND subject_ref=%s AND revoked_at IS NULL",
            (old, OWNER),
        )
        assert updated.rowcount == 1
        assert authority_metadata(old) == (*before[:-2], False, True)
        assert authority_metadata(new) == fresh


def run_session_expiry_browser(web, tmp_path, app, payload):
    """A safe stderr marker gates exactly one update in this disposable fixture."""
    stderr = tmp_path / "run-session-expiry.stderr"
    finished = threading.Event()
    progress = []

    def expire_on_ready():
        while not finished.is_set():
            seen = stderr.read_text(encoding="utf-8", errors="replace").splitlines()
            if "AUTOAXE_S169_INITIAL_VIEW_VERIFIED" in seen:
                progress.append("run-session-expiry: fixture received browser readiness")
                expire_run_fixture_session(
                    app, payload["sid"], payload["runSessionExpiryAcceptance"]["fresh"]["sid"]
                )
                progress.append("run-session-expiry: exact idle-only App row update committed")
                return True
            # Pace checking the explicit marker, without using elapsed time
            # as evidence of either browser readiness or session expiry.
            finished.wait(0.025)
        return False

    with ThreadPoolExecutor(max_workers=1) as worker, stderr.open("w", encoding="utf-8") as errors:
        expiry = worker.submit(expire_on_ready)
        try:
            child = subprocess.run(
                ["node", "tests/strategy-real.mjs"],
                cwd=web,
                input=json.dumps(payload),
                stdout=subprocess.PIPE,
                stderr=errors,
                encoding="utf-8",
                errors="replace",
                timeout=45,  # The existing signed local Workflow test budget.
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            finished.set()
            expiry.result()
            exc.stderr = stderr.read_text(encoding="utf-8", errors="replace") + "\n".join(progress)
            raise
        finally:
            finished.set()
        expired = expiry.result()
    assert child.returncode == 0, (
        stderr.read_text(encoding="utf-8", errors="replace") + "\n".join(progress)
    )[:4000]
    assert expired, "browser never proved the original authorized snapshot and heartbeat"
    return json.loads(child.stdout)


def cut_first_run_stream(monkeypatch, run_id, sid, seed_next=None):
    """End just the first targeted real response, leaving reads and payloads untouched."""
    open_stream = workflow_stream.open_stream
    events = []

    async def controlled(request, read):
        if request.url.path != f"/api/v1/strategy/dry-runs/{run_id}/stream":
            return await open_stream(request, read)
        if not secrets.compare_digest(request.cookies.get(SESSION_COOKIE, ""), sid):
            raise AssertionError("target run session changed")
        events.append("open")
        attempt = events.count("open")
        if attempt == 2 and seed_next is not None:
            # Only after the real REST fallback, before the new genuine initial PG read.
            await asyncio.to_thread(seed_next)
            events.append("evaluation_2_committed")
        response = await open_stream(request, read)
        if attempt == 1:
            frames = response.body_iterator

            async def end_after_heartbeats():
                count = 0
                async with aclosing(frames):
                    async for event in frames:
                        yield event
                        if event.splitlines()[0] == "event: heartbeat":
                            count += 1
                            if count == 2:
                                events.append("eof")
                                return

            response.body_iterator = end_after_heartbeats()
        return response

    monkeypatch.setattr(workflow_stream, "open_stream", controlled)
    return events


def close_first_run_fallback_connection(monkeypatch, run_id, sid, digest, events):
    """Fail just the original authenticated REST Mode read, not the database."""
    target = ContextVar("fixture_run_fallback_target", default=False)
    path = f"/api/v1/strategy/dry-runs/{run_id}/live-view"
    read = store._run

    def read_run(conn, owner, current_run, payload_hash):
        if not target.get():
            return read(conn, owner, current_run, payload_hash)
        # The real endpoint already resolved authority and the exact imported pin.
        assert (owner, current_run, payload_hash) == (OWNER, run_id, digest)
        assert conn.info.dbname == "autoaxe_dry_run" and not conn.closed
        conn.close()
        try:
            return read(conn, owner, current_run, payload_hash)
        except psycopg.OperationalError:
            events.append("rest_mode_read_failed")
            raise

    def wrap(app):
        armed = True

        async def serve(scope, receive, send):
            nonlocal armed
            if (
                not armed
                or scope["type"] != "http"
                or scope["method"] != "GET"
                or scope["path"] != path
            ):
                return await app(scope, receive, send)
            assert events == ["open", "eof"]
            assert secrets.compare_digest(Request(scope).cookies.get(SESSION_COOKIE, ""), sid)
            armed = False
            events.append("rest_received")
            body = bytearray()
            request_id = None

            async def audited_send(message):
                nonlocal request_id
                if message["type"] == "http.response.start":
                    events.append(f"rest_status_{message['status']}")
                    headers = dict(message["headers"])
                    assert headers[b"cache-control"] == b"no-store"
                    request_id = headers[b"x-request-id"].decode("ascii")
                await send(message)
                if message["type"] == "http.response.body":
                    body.extend(message.get("body", b""))
                    if not message.get("more_body", False):
                        # Browser fetch consumes only the status of a rejected response.
                        # Check the unchanged, actual response bytes here instead of asking
                        # Playwright for a redundant copy of an unread browser body.
                        assert request_id
                        assert json.loads(body) == {
                            "error": {
                                "code": "HTTP_503",
                                "message": "DRY_RUN store unavailable",
                                "reason": "DRY_RUN store unavailable",
                                "retryable": True,
                                "request_id": request_id,
                            }
                        }
                        events.append("rest_error_envelope_verified")

            token = target.set(True)
            try:
                return await app(scope, receive, audited_send)
            finally:
                target.reset(token)

        return serve

    monkeypatch.setattr(store, "_run", read_run)
    return wrap


def run_local_workflow_browser(
    monkeypatch,
    tmp_path,
    *,
    alignment=False,
    validation=False,
    workflow_import=False,
    workflow_cycle_repair=False,
    registered_draft_conflict=False,
    registered_draft_stale_close=False,
    comparison=False,
    retirement=False,
    child_preview=False,
    child_drag=False,
    child_card=False,
    child_name=False,
    branch_edges=False,
    nested_branch=False,
    clipboard_shortcuts=False,
    retained_latch=False,
    active_overview=False,
    session_expiry=False,
    run_reconnect=False,
    run_reconnect_mode_fault=False,
    run_switch=False,
):
    assert not (session_expiry or run_reconnect or run_switch) or branch_edges
    assert not run_reconnect_mode_fault or run_reconnect
    root = Path(__file__).resolve().parents[3]
    web = root / "apps/web"
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    monkeypatch.setenv("AUTOAXE_BFF_POOL_ENABLED", "false")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, root / "apps/backend/alembic.ini")

        def dsn(db, role="runtime"):
            user = db + "_" + role
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app = dsn("autoaxe_app")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_DRY_RUN_RUNTIME_DSN", dsn("autoaxe_dry_run"))
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", dsn("autoaxe_market", "read"))
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES.replace("]", ',"indicators:read"]')),
            )
        if validation or comparison or child_preview:
            with psycopg.connect(admin, dbname="autoaxe_app") as c:
                c.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'strategy_editor',%s::jsonb),"
                    "(%s,'strategy_editor','[\"workflows:write\"]'::jsonb)",
                    (OTHER, SCOPES, OTHER + "-write-only"),
                )
        if active_overview:
            with psycopg.connect(admin, dbname="autoaxe_app") as c:
                c.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'strategy_editor',%s::jsonb)",
                    (OTHER, '["workflows:read"]'),
                )
        child = child_graph()
        if nested_branch:
            nested_parent, child, latest_branch_child = nested_branch_definitions()
        if child_preview or child_drag or child_card or child_name:
            # Different retained v1/v2 body and execution hash, not just a new version number.
            raw_child = child.model_dump(mode="json")

            def preview_child(version, label):
                source = label + "-fixture-node"
                return Graph.model_validate(
                    {
                        **raw_child,
                        "workflow_version": version,
                        "name": "Saved " + label + " child fixture",
                        "nodes": [
                            node(
                                source,
                                "indicator",
                                series_id=label + "-private-fixture-signal",
                                unit="index",
                                threshold="17.125" if version == 1 else "87.5",
                            ),
                            node("out", "condition_result"),
                        ],
                        "edges": [edge(source, "out")],
                    }
                )

            child = preview_child(1, "original")
            later_child = preview_child(2, "latest")
            archived_child = child.model_copy(
                update={"workflow_id": "preview-archived-fixture", "name": "Archived child fixture"}
            )
            active_sibling = archived_child.model_copy(
                update={"workflow_version": 2, "name": "Stored post-archive child fixture"}
            )
            preview_defs = {
                key: {"data": g.model_dump(mode="json"), "approval_hash": g.approval_hash()}
                for key, g in {
                    "pinned": child,
                    "later": later_child,
                }.items()
            }
        else:
            preview_defs = None
        nested = node(
            "nested",
            "workflow_condition",
            workflow_id=child.workflow_id,
            workflow_version=child.workflow_version,
            approval_hash=child.approval_hash(),
        )
        raw = {
            **child.model_dump(mode="json"),
            "workflow_id": "existing-template-fixture",
            "name": "Existing saved fixture",
            "nodes": [nested, node("out", "condition_result")],
            "edges": [edge("nested", "out")],
        }
        if alignment or clipboard_shortcuts:
            latch_id = "unselected" if alignment else "hold"
            raw["nodes"].append(node(latch_id, "latch", hits=1, expires_seconds=60))
            raw["edges"] = [edge("nested", latch_id), edge(latch_id, "out")]
            raw["presentation"] = {
                "nested": {"x": 249, "y": 217},
                "out": {"x": 503, "y": 329},
                latch_id: {"x": 42, "y": 73},
            }
        if nested_branch:
            raw = nested_parent.model_dump(mode="json")
        if branch_edges:
            # Reuse the existing ordered CASE fixture: zero Intent nodes, no provider.
            raw = {
                **switch_definition(),
                "workflow_id": "existing-branch-board-fixture",
                "name": "Existing branch board fixture",
                "presentation": {
                    "a": {"x": 20, "y": 115},
                    "b": {"x": 20, "y": 295},
                    "switch": {"x": 310, "y": 205},
                    "one": {"x": 660, "y": 0},
                    "two": {"x": 660, "y": 140},
                    "default": {"x": 660, "y": 280},
                    "uncertain": {"x": 660, "y": 420},
                },
            }
        if retained_latch:
            raw = {
                **child.model_dump(mode="json"),
                "workflow_id": "existing-retained-latch-fixture",
                "name": "Existing retained latch fixture",
                "nodes": [
                    node("signal", "indicator", series_id="signal", unit="index", threshold="10"),
                    node("halt", "indicator", series_id="halt", unit="index", threshold="1"),
                    node("from-false", "latch", hits=1, expires_seconds=60),
                    node("from-unknown", "latch", hits=1, expires_seconds=60),
                    node("combined", "logic", operator="OR"),
                    node("out", "condition_result"),
                ],
                "edges": [
                    edge("signal", "from-false"),
                    edge("halt", "from-unknown"),
                    edge("from-false", "combined"),
                    edge("from-unknown", "combined"),
                    edge("combined", "out"),
                ],
            }
        if active_overview:
            raw = {
                **child.model_dump(mode="json"),
                "workflow_id": "active-overview-fixture",
                "name": "Active overview fixture",
                "reset_policy": {"calendar_version": XNYS_VERSION},
            }
        versions = [Graph.model_validate(raw)]
        if comparison:
            # v1 is archived. v2 and v3 differ on one node's setting and position.
            # Neither is the latest v4 or the registered draft v5.
            for version in (2, 3, 4):
                latch = node("hold", "latch", hits=version, expires_seconds=60)
                versions.append(
                    Graph.model_validate(
                        {
                            **raw,
                            "workflow_version": version,
                            "nodes": [nested, latch, node("out", "condition_result")],
                            "edges": [edge("nested", "hold"), edge("hold", "out")],
                            "presentation": {"hold": {"x": version * 100, "y": 90}},
                        }
                    )
                )
        if retirement:
            versions.append(versions[0].model_copy(update={"workflow_version": 2}))
        graph = versions[-1]
        base = 1 if retirement else graph.workflow_version
        retirement_pin = "existing-retirement-v1-reservation" if retirement else None
        unpinned = child.model_copy(
            update={
                "workflow_id": "retirement-clear-fixture",
                "name": "Unpinned retirement fixture",
            }
        )
        registered = graph.model_copy(
            update={"workflow_version": base + 1, "name": "Existing registered fixture"}
        )
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, child, 0)
            if nested_branch:
                store.save_definition(c, OWNER, latest_branch_child, 1)
            if child_preview or child_drag or child_card or child_name:
                store.save_definition(c, OWNER, later_child, 1)
            if child_preview or child_name:
                store.save_definition(c, OWNER, archived_child, 0)
                store.save_definition(c, OWNER, active_sibling, 1)
                # The retained original child stays pinned; only a separate, unused v1 is archived.
                store.archive_version(c, OWNER, archived_child.workflow_id, 1)
            for previous, definition in enumerate(versions):
                store.save_definition(c, OWNER, definition, previous)
            if comparison:
                store.archive_version(c, OWNER, graph.workflow_id, 1)
            if retirement:
                store.save_definition(c, OWNER, unpinned, 0)
                assert retirement_pin is not None
                old = versions[0]
                store.reserve_run(c, OWNER, retirement_pin, old.workflow_id, 1, old.approval_hash())
                # Same owner, different saved Workflow: this earlier run must not be listed.
                store.reserve_run(
                    c,
                    OWNER,
                    "a-retirement-other-workflow",
                    child.workflow_id,
                    1,
                    child.approval_hash(),
                )
            draft = drafts.save(c, OWNER, "existing-template-draft", 0, base, registered)
            assert draft.revision == 1 and not draft.execution_allowed
            expires = datetime.now(UTC) + timedelta(hours=1)
            sid, csrf = create_session(c, OWNER, ISSUER, expires)
            if session_expiry:
                fresh_sid, fresh_csrf = create_session(c, OWNER, ISSUER, expires)
            if active_overview:
                overview_other, _ = create_session(c, OTHER, ISSUER, expires)
            if validation or comparison or child_preview:
                other = create_session(c, OTHER, ISSUER, expires)
                limited = create_session(c, OTHER + "-write-only", ISSUER, expires)

        run_id = (
            "existing-nested-branch-run"
            if nested_branch
            else "existing-retained-latch-run"
            if retained_latch
            else "existing-branch-board-run"
            if branch_edges
            else "existing-alignment-run"
            if alignment
            else None
        )

        def import_fixture_run(id_):
            with psycopg.connect(app) as c:
                payload = store.reserve_run(
                    c, OWNER, id_, graph.workflow_id, 1, graph.approval_hash()
                )
            with psycopg.connect(dsn("autoaxe_dry_run")) as mode:
                store.import_run(mode, OWNER, id_, payload)
            with psycopg.connect(app) as c:
                store.acknowledge_run(c, OWNER, id_, payload)
                return store.check_import(c, OWNER, id_)

        wrap_app = None
        branch_proof = None
        next_proof = None
        nested_branch_proof = None
        latch_proof = None
        if run_id:
            # Seed immutable fixture data before the browser observes read-only state.
            digest = import_fixture_run(run_id)
            with psycopg.connect(dsn("autoaxe_dry_run")) as mode:
                if alignment:
                    assert store.stop_run(mode, OWNER, run_id, digest).stopped
                elif nested_branch:
                    imported, initial = store._run(mode, OWNER, run_id, digest)
                    assert imported.graph == graph and imported.children == (child,)
                    ordinary_events = nested_branch_inputs()
                    committed_branch = [
                        store.commit_evaluation(mode, OWNER, run_id, digest, event)
                        for event in ordinary_events
                    ]
                elif retained_latch:
                    attained = store.commit_evaluation(
                        mode, OWNER, run_id, digest, switch_inputs(0, Truth.TRUE, Truth.TRUE)
                    )
                    retained = store.commit_evaluation(
                        mode, OWNER, run_id, digest, switch_inputs(1, Truth.FALSE, Truth.UNKNOWN)
                    )
                    assert attained.state.evaluation_seq == 1
                    assert retained.state.evaluation_seq == 2 and not retained.state.stopped
                    evaluation_at = retained.state.evaluation_at
                    assert evaluation_at is not None
                    assert not attained.new_intents and not attained.refresh_requests
                    assert not retained.new_intents and not retained.refresh_requests
                    for id_, raw_truth in (
                        ("from-false", Truth.FALSE),
                        ("from-unknown", Truth.UNKNOWN),
                    ):
                        first = attained.nodes[id_]
                        later = retained.nodes[id_]
                        expiry = attained.state.memory[id_].expires
                        assert first.raw == first.effective == Truth.TRUE and first.hits == 1
                        assert (later.raw, later.effective, later.reason, later.hits) == (
                            raw_truth,
                            Truth.TRUE,
                            "latched",
                            1,
                        )
                        assert (
                            expiry is not None
                            and expiry == retained.state.memory[id_].expires
                            and evaluation_at < expiry
                        )
                    latch_proof = retained.model_dump(mode="json")
                else:
                    accepted = store.commit_evaluation(
                        mode, OWNER, run_id, digest, switch_inputs(0, Truth.FALSE, Truth.TRUE)
                    )
                    assert accepted.state.evaluation_seq == 1 and not accepted.state.stopped
                    assert accepted.nodes["switch"].selected_port == "case_2"
                    assert accepted.nodes["two"].effective == Truth.TRUE
                    assert all(
                        accepted.nodes[k].effective == Truth.SKIPPED
                        for k in ("one", "default", "uncertain")
                    )
                    assert not accepted.new_intents and not accepted.refresh_requests
                    branch_proof = accepted.model_dump(mode="json")
                    if run_reconnect:
                        next_input = switch_inputs(1, Truth.TRUE, Truth.FALSE)
                        next_eval = evaluate(graph, accepted.state, next_input)
                        assert next_eval.state.evaluation_seq == 2 and not next_eval.state.stopped
                        assert next_eval.nodes["switch"].selected_port == "case_1"
                        assert not next_eval.new_intents and not next_eval.refresh_requests
                        next_proof = next_eval.model_dump(mode="json")

                        def seed_next():
                            with psycopg.connect(dsn("autoaxe_dry_run")) as writer:
                                assert (
                                    store.commit_evaluation(
                                        writer, OWNER, run_id, digest, next_input
                                    )
                                    == next_eval
                                )

                        reconnect_events = cut_first_run_stream(monkeypatch, run_id, sid, seed_next)
                        if run_reconnect_mode_fault:
                            wrap_app = close_first_run_fallback_connection(
                                monkeypatch, run_id, sid, digest, reconnect_events
                            )
            if nested_branch:
                with psycopg.connect(app) as conn:
                    assert store.check_import(conn, OWNER, run_id) == digest
                    assert (
                        store.get_definition(conn, OWNER, "workflow", child.workflow_id)
                        == latest_branch_child
                    )
                    assert (
                        store.get_definition(conn, OWNER, "workflow", child.workflow_id, 1) == child
                    )
                with psycopg.connect(dsn("autoaxe_dry_run")) as conn:
                    verify_nested_branch_ordinary(
                        conn,
                        run_id,
                        digest,
                        initial,
                        graph,
                        child,
                        latest_branch_child,
                        ordinary_events,
                        committed_branch,
                    )
                nested_branch_proof = {
                    "parentHash": graph.approval_hash(),
                    "frames": [result.model_dump(mode="json") for result in committed_branch],
                }

        switched = None
        if run_switch:
            # Same owner and exact saved definition/hash; only the run and its history differ.
            peer_id = "other-branch-board-run"
            peer_digest = import_fixture_run(peer_id)
            with psycopg.connect(dsn("autoaxe_dry_run")) as mode:
                first, second = (
                    store.commit_evaluation(mode, OWNER, peer_id, peer_digest, inputs)
                    for inputs in (
                        switch_inputs(1, Truth.FALSE, Truth.FALSE),
                        switch_inputs(2, Truth.TRUE, Truth.FALSE),
                    )
                )
            assert first.state.evaluation_seq == 1 and second.state.evaluation_seq == 2
            assert second.nodes["switch"].selected_port == "case_1"
            assert not (first.new_intents or second.new_intents)
            assert not (first.refresh_requests or second.refresh_requests or second.state.stopped)
            switched = {"id": peer_id, "proof": second.model_dump(mode="json")}
            reconnect_events = cut_first_run_stream(monkeypatch, run_id, sid)

        overview_statuses = (
            {
                "a-filter-manual": "MANUAL",
                "b-filter-monitor": "MONITORING",
                "c-filter-stopped": "STOPPED",
                "d-filter-monitor": "MONITORING",
                "e-filter-pending": "CLOCK_PENDING",
            }
            if active_overview
            else {}
        )
        active_ids = [id_ for id_, status in overview_statuses.items() if status == "MONITORING"]
        if active_overview:
            # Two genuine Clock ticks on condition-only fixtures, then stop all
            # workers before browser reads. The pending run is enrolled last.
            digests = {id_: import_fixture_run(id_) for id_ in overview_statuses}
            with psycopg.connect(app) as c:
                grant_row = c.execute(
                    "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s", (OWNER,)
                ).fetchone()
                assert grant_row is not None
                auth_version = grant_row[0]
            mode_dsn = dsn("autoaxe_dry_run")
            for id_ in active_ids:
                with psycopg.connect(mode_dsn) as mode:
                    enrolled = store.enable_clock(mode, OWNER, id_, digests[id_], auth_version)
                    assert enrolled.status == "active" and enrolled.last_tick is None
                    lease = store.claim_clock(mode, "overview-fixture-clock")
                    assert lease is not None and lease.run_id == id_
                with psycopg.connect(app) as c:
                    assert store.check_clock_authority(c, lease)
                with psycopg.connect(mode_dsn) as mode:
                    ticked = store.consume_clock(mode, lease, authorized=True)
                    assert ticked.status == "active"
                    assert ticked.last_tick is not None and ticked.next_due is not None
            with psycopg.connect(mode_dsn) as mode:
                stopped_id, pending_id = "c-filter-stopped", "e-filter-pending"
                assert store.stop_run(mode, OWNER, stopped_id, digests[stopped_id]).stopped
                pending = store.enable_clock(
                    mode, OWNER, pending_id, digests[pending_id], auth_version
                )
                assert pending.status == "active" and pending.last_tick is None
                store.worker_pulse(mode, "clock", 60)

        def state():
            tables = {
                "autoaxe_app": (
                    "identity.user_grants",
                    "control.workflows",
                    "control.workflow_versions",
                    "control.workflow_references",
                    "control.group_references",
                    "control.workflow_drafts",
                    "control.workflow_draft_revisions",
                    "control.workflow_draft_child_refs",
                    "control.workflow_draft_group_refs",
                    "control.workflow_version_archives",
                    "control.run_imports",
                    "control.run_reference_releases",
                ),
                "autoaxe_dry_run": (
                    "workflow.runs",
                    "workflow.stop_audit",
                    "workflow.evaluations",
                    "workflow.event_inbox",
                    "workflow.clock_schedules",
                    "workflow.intents",
                    "workflow.market_ingress_runs",
                    "workflow.market_captures",
                    "workflow.committed_group_history",
                    "workflow.committed_mixed_history",
                ),
                "autoaxe_market": (
                    "catalog.source_registry",
                    "market.series_versions",
                    "market.observations",
                    "ops.jobs",
                    "ops.outbox",
                    "ops.workflow_refresh_admissions",
                ),
            }
            if active_overview:
                tables["autoaxe_dry_run"] += ("workflow.worker_pool",)
            if nested_branch or run_reconnect or run_switch:
                tables["autoaxe_dry_run"] += ("workflow.observation_refs",)
            # A signed GET can refresh its session timestamps. The protected
            # grant and every inspected application record must remain unchanged.
            snapshot = {}
            for db, names in tables.items():
                with psycopg.connect(admin, dbname=db) as c:
                    for relation in names:
                        snapshot[relation] = c.execute(
                            sql.SQL(
                                "SELECT to_jsonb(rec) FROM {} AS rec ORDER BY to_jsonb(rec)::text"
                            ).format(sql.Identifier(*relation.split(".")))
                        ).fetchall()
            return snapshot

        before = state()
        if registered_draft_stale_close:
            with psycopg.connect(app) as conn:
                assert_fixture_draft_reference_view(conn, draft, graph, child)
        unpinned_fixture = branch_edges or retained_latch or active_overview
        assert len(before["control.workflow_references"]) == (
            0 if unpinned_fixture else len(versions)
        )
        assert len(before["control.workflow_version_archives"]) == int(comparison) + int(
            child_preview or child_name
        )
        assert len(before["control.workflow_draft_child_refs"]) == int(not unpinned_fixture)
        assert len(before["workflow.runs"]) == (
            len(overview_statuses)
            if active_overview
            else int(alignment or branch_edges or retained_latch or nested_branch) + int(run_switch)
        )
        assert len(before["workflow.stop_audit"]) == int(alignment or active_overview)
        if branch_edges or retained_latch or active_overview or nested_branch:
            assert len(before["workflow.evaluations"]) == (
                3 if run_switch else 1 if branch_edges else 2
            )
        if nested_branch:
            assert len(before) == 29 and len(before["workflow.observation_refs"]) == 1
        assert not before["workflow.intents"] and not before["ops.jobs"]
        acceptance = (
            "runReconnectAcceptance"
            if run_reconnect or run_switch
            else "activeOverviewAcceptance"
            if active_overview
            else "retainedLatchAcceptance"
            if retained_latch
            else "clipboardShortcutAcceptance"
            if clipboard_shortcuts
            else "nestedBranchAcceptance"
            if nested_branch
            else "branchEdgeAcceptance"
            if branch_edges
            else "childNameAcceptance"
            if child_name
            else "childCardAcceptance"
            if child_card
            else "childDragAcceptance"
            if child_drag
            else "childPreviewAcceptance"
            if child_preview
            else "retirementAcceptance"
            if retirement
            else "comparisonAcceptance"
            if comparison
            else "workflowDraftConflictAcceptance"
            if registered_draft_conflict or registered_draft_stale_close
            else "workflowCycleRepairAcceptance"
            if workflow_cycle_repair
            else "workflowImportAcceptance"
            if workflow_import
            else "validationAcceptance"
            if validation
            else "alignmentAcceptance"
            if alignment
            else "templateAcceptance"
        )
        with (
            fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=wrap_app) as (
                origin,
                spki,
            ),
            child_browser_progress(
                child_preview
                or child_drag
                or child_card
                or child_name
                or branch_edges
                or nested_branch
                or clipboard_shortcuts
                or retained_latch
                or active_overview
                or workflow_import
                or workflow_cycle_repair
                or registered_draft_conflict
                or registered_draft_stale_close,
                fixture_events=reconnect_events if run_reconnect_mode_fault else None,
            ),
        ):
            if session_expiry:
                assert run_id is not None and branch_proof is not None
                result = run_session_expiry_browser(
                    web,
                    tmp_path,
                    app,
                    {
                        "origin": origin,
                        "spki": spki,
                        "sid": sid,
                        "csrf": csrf,
                        "runSessionExpiryAcceptance": {
                            "saved": {
                                "data": graph.model_dump(mode="json"),
                                "approval_hash": graph.approval_hash(),
                            },
                            "runId": run_id,
                            "proof": branch_proof,
                            "fresh": {"sid": fresh_sid, "csrf": fresh_csrf},
                        },
                    },
                )
                assert state() == before
                return result, graph, registered, child
            if active_overview:
                path = "/api/v1/strategy/dry-runs"
                with TestClient(create_app(), base_url=origin) as client:
                    assert client.get(path, params={"active_only": "true"}).status_code == 401
                    client.cookies.set(SESSION_COOKIE, sid)
                    assert (
                        client.get(path, params={"active_only": "not-a-boolean"}).status_code == 422
                    )

                    def page(**params):
                        response = client.get(path, params=params)
                        assert response.status_code == 200
                        result = response.json()
                        assert (result["active_definitions"], result["active_runs"]) == (1, 2)
                        return result

                    all_rows = page()["data"]
                    assert {r["run_id"]: r["status"] for r in all_rows} == overview_statuses
                    assert page(active_only="false")["data"] == all_rows
                    unfiltered_first = page(limit=1)
                    assert [r["run_id"] for r in unfiltered_first["data"]] == ["a-filter-manual"]
                    assert unfiltered_first["next_cursor"] == "a-filter-manual"
                    first = page(limit=1, active_only="true")
                    assert [r["run_id"] for r in first["data"]] == active_ids[:1]
                    assert first["next_cursor"] == active_ids[0]
                    second = page(limit=1, after=first["next_cursor"], active_only="true")
                    assert [r["run_id"] for r in second["data"]] == active_ids[1:]
                    assert second["next_cursor"] is None
                    empty = page(limit=1, after=active_ids[-1], active_only="true")
                    assert not empty["data"] and empty["next_cursor"] is None
                    client.cookies.set(SESSION_COOKIE, overview_other)
                    other_page = client.get(path, params={"active_only": "true", "limit": 1})
                    assert other_page.status_code == 200
                    other_data = other_page.json()
                    assert other_data["active_definitions"] == other_data["active_runs"] == 0
                    assert not other_data["data"] and other_data["next_cursor"] is None
            result = subprocess.run(
                ["node", "tests/strategy-real.mjs"],
                cwd=web,
                # Node-side route.fetch verifies HTTPS with only this disposable
                # certificate added; the native browser still checks its exact SPKI.
                env=(
                    {**os.environ, "NODE_EXTRA_CA_CERTS": str(tmp_path / "cert.pem")}
                    if active_overview
                    else None
                ),
                input=json.dumps(
                    {
                        "origin": origin,
                        "sid": sid,
                        "csrf": csrf,
                        "spki": spki,
                        acceptance: {
                            "registered": draft.model_dump(mode="json"),
                            "saved": (
                                {
                                    "data": graph.model_dump(mode="json"),
                                    "approval_hash": graph.approval_hash(),
                                }
                                if workflow_import
                                or workflow_cycle_repair
                                or run_reconnect
                                or run_switch
                                else graph.model_dump(mode="json")
                            ),
                            "pair": [
                                {
                                    "data": g.model_dump(mode="json"),
                                    "approval_hash": g.approval_hash(),
                                }
                                for g in versions[1:3]
                            ],
                            "runId": run_id,
                            "branchProof": branch_proof,
                            **(
                                {
                                    "proof": branch_proof,
                                    "second": next_proof,
                                    "switched": switched,
                                    "modeReadFault": run_reconnect_mode_fault,
                                }
                                if run_reconnect or run_switch
                                else {}
                            ),
                            **({"proof": nested_branch_proof} if nested_branch else {}),
                            "latchProof": latch_proof,
                            "overviewStatuses": overview_statuses,
                            "activeIds": active_ids,
                            "unpinned": unpinned.model_dump(mode="json") if retirement else None,
                            "retirementPin": retirement_pin,
                            "childDefinitions": preview_defs,
                            **(
                                {"cycleInput": workflow_cycle_input()}
                                if workflow_cycle_repair
                                else {}
                            ),
                            **({"staleClose": True} if registered_draft_stale_close else {}),
                        },
                    }
                ),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=45,
                check=False,
            )
            assert result.returncode == 0, (result.stderr or "")[:3000]
            data = json.loads(result.stdout)
            if comparison:
                # Separate API checks, not part of the browser's two definition reads.
                path = "/api/v1/strategy/workflows/" + graph.workflow_id
                with TestClient(create_app(), base_url=origin) as client:
                    for session, version, expected in (
                        (sid, 1, 404),  # archived
                        (other[0], 2, 404),  # not the owner
                        (limited[0], 3, 401),  # missing read scope
                    ):
                        client.cookies.set(SESSION_COOKIE, session)
                        response = client.get(path, params={"version": version})
                        assert response.status_code == expected
                        assert "data" not in response.json()
            if child_preview or child_name:
                # Verify the archive refusal separately against the same disposable PG,
                # without spending the browser's existing budget on another editor branch.
                with TestClient(create_app(), base_url=origin) as client:
                    path = "/api/v1/strategy/workflows/"
                    cases = [(sid, archived_child.workflow_id, 404)]
                    if child_preview:
                        cases += [
                            (other[0], child.workflow_id, 404),
                            (limited[0], child.workflow_id, 401),
                        ]
                    for session, workflow_id, status in cases:
                        client.cookies.set(SESSION_COOKIE, session)
                        denied = client.get(path + workflow_id, params={"version": 1})
                        assert denied.status_code == status and "data" not in denied.json()
                    client.cookies.set(SESSION_COOKIE, sid)
                    still_active = client.get(
                        path + archived_child.workflow_id, params={"version": 2}
                    )
                    assert still_active.status_code == 200
                    assert still_active.json()["approval_hash"] == active_sibling.approval_hash()
            if validation:
                assert_structural_validation_access(
                    monkeypatch,
                    app=app,
                    origin=origin,
                    graph=registered,
                    owner=(sid, csrf),
                    other=other,
                    limited=limited,
                )
        after = state()
        if run_reconnect:
            assert reconnect_events == [
                "open",
                "eof",
                *(
                    [
                        "rest_received",
                        "rest_mode_read_failed",
                        "rest_status_503",
                        "rest_error_envelope_verified",
                    ]
                    if run_reconnect_mode_fault
                    else []
                ),
                "open",
                "evaluation_2_committed",
            ]
            assert next_proof is not None and len(before) == 29
            ((prior_run,),) = before["workflow.runs"]
            assert after["workflow.runs"] == [
                ({**prior_run, "evaluation_seq": 2, "state": next_proof["state"]},)
            ]
            old = before["workflow.evaluations"]
            new = [row for row in after["workflow.evaluations"] if row not in old]
            assert len(old) == len(new) == 1 and len(after["workflow.evaluations"]) == 2
            assert old[0] in after["workflow.evaluations"]
            evaluation = new[0][0]
            raw = next_input.model_dump(mode="json")
            assert (evaluation["run_id"], evaluation["evaluation_seq"]) == (run_id, 2)
            assert evaluation["event_id"] == next_input.event_id
            assert evaluation["input_hash"] == canonical_sha256(raw)
            assert evaluation["input"] == raw and evaluation["result"] == next_proof
            refs = "workflow.observation_refs"
            delta = [
                (
                    {
                        "run_id": run_id,
                        "observation_id": item.observation_id,
                        "content_hash": canonical_sha256(item.model_dump(mode="json")),
                    },
                )
                for item in next_input.observations
            ]
            assert len(before[refs]) == len(delta) == 3
            assert sorted(before[refs] + delta, key=lambda row: row[0]["observation_id"]) == sorted(
                after[refs], key=lambda row: row[0]["observation_id"]
            )
            for table in before.keys() - {"workflow.runs", "workflow.evaluations", refs}:
                assert before[table] == after[table], table
        elif run_switch:
            assert reconnect_events == ["open", "eof"]
            assert len(before) == 29 and before == after
        elif registered_draft_conflict or registered_draft_stale_close:
            assert_draft_conflict_ledger(
                app,
                draft,
                child,
                before,
                after,
                data,
                stale_close_base=graph if registered_draft_stale_close else None,
            )
        else:
            assert after == before
    return data, graph, registered, child


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_workflow_clipboard_shortcuts_remain_local_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(monkeypatch, tmp_path, clipboard_shortcuts=True)
    assert data == {"result": "Real browser workflow clipboard shortcuts remained local"}


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_active_overview_filters_owner_rows_before_pagination(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(monkeypatch, tmp_path, active_overview=True)
    assert data == {"result": "Real browser active owner overview remained read-only"}


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_retained_latch_monitor_remains_read_only_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(monkeypatch, tmp_path, retained_latch=True)
    assert data == {"result": "Real browser retained latch evidence remained read-only"}


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_run_live_view_purges_expired_owner_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(
        monkeypatch, tmp_path, branch_edges=True, session_expiry=True
    )
    assert data["result"] == "Exact run monitor expired and fresh owner reopened the immutable run"
    assert data["oldConnection"] in {"finished", "canceled"}


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_healthy_run_reconnect_opens_fresh_snapshot_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(
        monkeypatch, tmp_path, branch_edges=True, run_reconnect=True
    )
    assert data == {"result": "Same-session run reconnected to a new authoritative snapshot"}


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_run_recovers_after_one_unavailable_mode_read(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(
        monkeypatch, tmp_path, branch_edges=True, run_reconnect=True, run_reconnect_mode_fault=True
    )
    assert data == {"result": "Transient REST failure cleared the monitor before native recovery"}


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_old_run_fallback_arriving_after_switch_cannot_replace_monitor(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(
        monkeypatch, tmp_path, branch_edges=True, run_switch=True
    )
    assert data == {"result": "Late original run fallback did not replace the selected run"}


def nested_branch_definitions():
    template = child_graph().model_dump(mode="json")
    child = Graph.model_validate({**template, "name": "Saved child branch input", "risk": {}})
    latest = Graph.model_validate(
        {
            **child.model_dump(mode="json"),
            "name": "Different latest child branch input",
            "workflow_version": 2,
            "nodes": [
                node("c", "indicator", series_id="signal", unit="index", threshold="-1"),
                node("out", "condition_result"),
            ],
        }
    )
    parent = Graph.model_validate(
        {
            **child.model_dump(mode="json"),
            "workflow_id": "nested-branch-proof-fixture",
            "name": "Pinned child branch fixture",
            "nodes": [
                node(
                    "nested",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                ),
                node("choose", "branch"),
                node("on-true", "condition_result"),
                node("on-false", "condition_result"),
                node("on-unknown", "condition_result"),
            ],
            "edges": [
                edge("nested", "choose"),
                edge("choose", "on-true", "true"),
                edge("choose", "on-false", "false"),
                edge("choose", "on-unknown", "unknown"),
            ],
            "presentation": {
                "nested": {"x": 20, "y": 140},
                "choose": {"x": 270, "y": 140},
                "on-true": {"x": 595, "y": 20},
                "on-false": {"x": 595, "y": 155},
                "on-unknown": {"x": 595, "y": 290},
            },
        }
    )
    return parent, child, latest


def nested_branch_inputs():
    events = []
    for index, value in enumerate((Truth.FALSE, Truth.UNKNOWN)):
        canonical = switch_inputs(index, value, Truth.UNKNOWN)
        events.append(
            canonical.model_copy(
                update={
                    "event_id": "s176-child-" + value.value.lower(),
                    "observations": tuple(
                        o for o in canonical.observations if o.series_id == "signal"
                    ),
                }
            )
        )
    return events


def verify_nested_branch_ordinary(
    conn, run_id, digest, initial, parent, child, latest, events, results
):
    imported, current = store._run(conn, OWNER, run_id, digest)
    assert imported.graph == parent and imported.children == (child,) and not imported.groups
    assert current == results[-1].state
    rows = conn.execute(
        "SELECT event_id,evaluation_seq,input_hash,input,result FROM workflow.evaluations "
        "WHERE run_id=%s ORDER BY evaluation_seq",
        (run_id,),
    ).fetchall()
    assert len(rows) == len(events) == len(results) == 2
    original = events[0].observations[0]
    assert original.value == "0" and not events[1].observations
    assert conn.execute(
        "SELECT observation_id,content_hash FROM workflow.observation_refs WHERE run_id=%s",
        (run_id,),
    ).fetchall() == [(original.observation_id, canonical_sha256(original.model_dump(mode="json")))]
    # The counterfactual uses the genuinely saved latest child, not an
    # alternative persisted run. Import must remain pinned to v1.
    assert (
        evaluate(latest, RunState(run_id="s176-latest-control"), events[0]).nodes["out"].effective
        == Truth.TRUE
    )
    prior = initial
    for index, (row, event, accepted, expected) in enumerate(
        zip(rows, events, results, (Truth.FALSE, Truth.UNKNOWN), strict=True), 1
    ):
        raw = event.model_dump(mode="json")
        assert row == (
            event.event_id,
            index,
            canonical_sha256(raw),
            raw,
            accepted.model_dump(mode="json"),
        )
        trace = {}
        replay = evaluate(
            imported.graph,
            prior,
            Evaluation.model_validate(row[3]),
            workflows={(child.workflow_id, 1): imported.children[0]},
            invocation_trace=trace,
        )
        # Ordinary evaluations persist the root result plus child state;
        # this exact-input replay separately checks the child's node results.
        assert replay == accepted
        invocation = trace[("nested",)]
        condition = invocation.nodes["out"]
        assert condition.raw == condition.effective == expected
        assert condition.reason == "condition_result"
        assert invocation.state == accepted.state.children["nested"]
        assert invocation.state.evaluation_seq == index
        assert invocation.state.evaluation_at == accepted.state.evaluation_at == event.evaluation_at
        assert accepted.nodes["nested"] == condition.model_copy(
            update={"reason": "child:condition_result"}
        )
        assert accepted.nodes["choose"].raw == accepted.nodes["choose"].effective == expected
        assert accepted.nodes["choose"].reason == "branch"
        assert accepted.nodes["choose"].selected_port is None
        for port in ("true", "false", "unknown"):
            assert accepted.nodes["on-" + port].effective == (
                Truth.TRUE if expected.value.lower() == port else Truth.SKIPPED
            )
        assert accepted.source_quality_ok is invocation.source_quality_ok is (index == 1)
        assert not accepted.new_intents and not accepted.refresh_requests
        assert (
            not accepted.state.stopped and not accepted.state.pending and not accepted.state.emitted
        )
        if expected == Truth.UNKNOWN:
            assert invocation.nodes["c"].reason == "invalid_input"
            assert not condition.input_refs
        else:
            assert condition.input_refs == (original.observation_id,)
        prior = accepted.state


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_pinned_child_branch_distinguishes_unknown_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(monkeypatch, tmp_path, nested_branch=True)
    assert data == {"result": "Real pinned child ordinary branch distinguished UNKNOWN from FALSE"}


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_branch_edge_proof_is_read_only_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(monkeypatch, tmp_path, branch_edges=True)
    assert data == {"result": "Real browser branch edge status matched fixture proof"}


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_verified_child_name_is_transient_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(monkeypatch, tmp_path, child_name=True)
    assert data == {"result": "Real browser verified child name remained transient"}


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_saved_child_card_remains_read_only_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(monkeypatch, tmp_path, child_card=True)
    assert data == {"result": "Real browser fixed child card remained read-only"}


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_saved_child_drag_remains_local_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(monkeypatch, tmp_path, child_drag=True)
    assert data == {"result": "Real browser saved child drag remained local"}


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_pinned_child_preview_is_read_only_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(monkeypatch, tmp_path, child_preview=True)
    assert data == {"result": "Real browser pinned child preview remained read-only"}


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_workflow_retirement_advisory_is_read_only_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(monkeypatch, tmp_path, retirement=True)
    assert data == {"result": "Real browser retirement advisory remained read-only"}


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_workflow_comparison_is_read_only_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(monkeypatch, tmp_path, comparison=True)
    assert data == {"result": "Real browser retained workflow comparison remained read-only"}


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_workflow_templates_remain_local_over_https(monkeypatch, tmp_path):
    data, graph, _, child = run_local_workflow_browser(monkeypatch, tmp_path, alignment=False)
    assert data["result"] == "Real browser local workflow templates passed"
    graphs = [Graph.model_validate(item) for item in data["templates"]]
    assert len(graphs) == len({g.workflow_id for g in graphs}) == 3
    assert all(g.workflow_id not in {graph.workflow_id, child.workflow_id} for g in graphs)
    assert all(g.workflow_version == 1 and g.mode == "DRY_RUN" and g.fixture_only for g in graphs)
    assert all(not any(n.node_type == "intent" for n in g.nodes) for g in graphs)


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_workflow_alignment_remains_local_over_https(monkeypatch, tmp_path):
    data, saved, registered, _ = run_local_workflow_browser(monkeypatch, tmp_path, alignment=True)
    assert data["result"] == "Real browser local workflow alignment passed"
    graphs = [Graph.model_validate(item) for item in data["graphs"]]
    for graph, original, axis in zip(graphs, (saved, registered), ("x", "y"), strict=True):
        assert graph.approval_hash() == original.approval_hash()
        assert graph.model_dump(mode="json", exclude={"presentation"}) == original.model_dump(
            mode="json", exclude={"presentation"}
        )
        expected = original.model_dump(mode="json")["presentation"]
        expected["out"][axis] = expected["nested"][axis]
        assert graph.presentation != original.presentation
        assert graph.model_dump(mode="json")["presentation"] == expected


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_workflow_validation_is_read_only_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(monkeypatch, tmp_path, validation=True)
    assert data == {
        "result": "Real browser structural validation remained read-only",
        "codes": ["valid", "invalid_input_arity", "valid"],
    }


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_workflow_import_validation_over_https(monkeypatch, tmp_path):
    data, original, registered, child = run_local_workflow_browser(
        monkeypatch, tmp_path, workflow_import=True
    )
    assert data["result"] == "Real browser workflow import rejected invalid structures"
    assert data["codes"] == ["invalid_graph", "valid"]
    invalid, corrected = data["invalid"], data["corrected"]
    with pytest.raises(ValidationError, match="unsupported activation port"):
        Graph.model_validate(invalid)
    repaired = Graph.model_validate(corrected)
    assert repaired.workflow_version == 1
    assert len({original.workflow_id, invalid["workflow_id"], repaired.workflow_id}) == 3
    assert repaired.workflow_id not in {registered.workflow_id, child.workflow_id}
    assert corrected == {
        **original.model_dump(mode="json"),
        "workflow_id": repaired.workflow_id,
        "name": "Session172 local import fixture",
    }
    assert invalid == {
        **corrected,
        "workflow_id": invalid["workflow_id"],
        "edges": [{**corrected["edges"][0], "target_port": "activation"}],
    }


def workflow_cycle_input():
    # Start with a valid condition-only path. The added activation edge
    # has an allowed typed port and leaves every node's arity valid.
    graph = Graph.model_validate(
        {
            **child_graph().model_dump(mode="json"),
            "workflow_id": "cycle-fixture-import-source",
            "name": "S173 local cycle repair",
            "nodes": [
                node(
                    "signal",
                    "indicator",
                    series_id="fixture-repair-signal",
                    unit="index",
                    threshold="10",
                ),
                node("fork-a", "fork"),
                node("fork-b", "fork"),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "fork-a"), edge("fork-a", "fork-b"), edge("fork-b", "out")],
            "presentation": {
                node_id: {"x": 40 + index * 200, "y": 110}
                for index, node_id in enumerate(("signal", "fork-a", "fork-b", "out"))
            },
        }
    ).model_dump(mode="json")
    return {
        **graph,
        "edges": [
            *graph["edges"],
            {**edge("fork-b", "signal", target_port="activation"), "edge_id": "back-cycle"},
        ],
    }


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_workflow_cycle_repair_is_local_over_https(monkeypatch, tmp_path):
    data, original, _, child = run_local_workflow_browser(
        monkeypatch, tmp_path, workflow_cycle_repair=True
    )
    assert data["result"] == "Real browser repaired a cycle in the same local draft"
    assert data["codes"] == ["invalid_graph", "valid"]
    cyclic, repaired = data["cyclic"], data["repaired"]
    with pytest.raises(ValidationError) as invalid:
        Graph.model_validate(cyclic)
    [cause] = invalid.value.errors(include_input=False, include_url=False)
    assert cause["loc"] == () and cause["ctx"]["error"].args == ("graph cycle",)
    definition = Graph.model_validate(repaired)
    assert definition.order() == ("signal", "fork-a", "fork-b", "out")
    assert definition.workflow_version == 1
    assert definition.workflow_id not in {original.workflow_id, child.workflow_id}
    assert cyclic == {**workflow_cycle_input(), "workflow_id": definition.workflow_id}
    assert repaired == {**cyclic, "edges": cyclic["edges"][:-1]}


def assert_fixture_draft_reference_view(conn, draft, deployed, child):
    for target, node_id in ((deployed, None), (child, "nested")):
        view = lifecycle.reference_view(conn, OWNER, target.workflow_id)
        assert not view.truncated and view.retirement_blocked
        [version] = view.versions
        assert (version.version, version.approval_hash) == (1, target.approval_hash())
        assert version.latest and not version.archived and version.blocked
        assert view.draft_incoming == [
            lifecycle.DraftReference(
                draft_id=draft.draft_id,
                revision=draft.revision,
                workflow_id=draft.definition.workflow_id,
                workflow_name=draft.definition.name,
                node_id=node_id,
                target_version=1,
            )
        ]


def assert_draft_conflict_ledger(
    app, original, child, before, after, data, *, stale_close_base=None
):
    session = "S175" if stale_close_base is not None else "S174"
    winner = drafts.DraftRecord.model_validate(data["winner"])
    stale = Graph.model_validate(data["stale"])
    assert (winner.draft_id, winner.revision, winner.base_version) == (original.draft_id, 2, 1)
    assert winner.status == "draft" and not winner.execution_allowed
    assert winner.definition == original.definition.model_copy(
        update={"name": session + " first editor draft"}
    )
    assert stale == original.definition.model_copy(
        update={"name": session + " second editor unsaved draft"}
    )
    assert winner.content_hash == canonical_sha256(winner.definition.model_dump(mode="json"))
    assert winner.approval_hash == winner.definition.approval_hash()
    assert canonical_sha256(stale.model_dump(mode="json")) != winner.content_hash
    # Fresh real App runtime reader agrees with the browser's accepted r2.
    with psycopg.connect(app) as conn:
        assert drafts.get(conn, OWNER, original.draft_id) == winner
        if stale_close_base is not None:
            assert_fixture_draft_reference_view(conn, winner, stale_close_base, child)

    head = "control.workflow_drafts"
    revisions = "control.workflow_draft_revisions"
    pins = "control.workflow_draft_child_refs"
    changed = {key for key in before if before[key] != after[key]}
    assert before.keys() == after.keys() and len(before) == 28
    assert changed == {head, revisions, pins}
    [(r1_head,)] = before[head]
    assert r1_head == {
        "owner_ref": OWNER,
        "draft_id": original.draft_id,
        "latest_revision": 1,
        "closed_at": None,
    }
    assert after[head] == [({**r1_head, "latest_revision": 2},)]
    [(r1,)] = before[revisions]
    [(retained_r1,), (r2,)] = sorted(after[revisions], key=lambda row: row[0]["revision"])
    assert retained_r1 == r1
    assert r1["definition"] == original.definition.model_dump(mode="json")
    assert (r1["content_hash"], r1["approval_hash"]) == (
        original.content_hash,
        original.approval_hash,
    )
    assert r2 == {
        **r1,
        "revision": 2,
        "definition": winner.definition.model_dump(mode="json"),
        "approval_hash": winner.approval_hash,
        "content_hash": winner.content_hash,
        "created_at": r2["created_at"],
    }
    assert datetime.fromisoformat(r2["created_at"]) == winner.created_at
    [(original_pin,)] = before[pins]
    assert original_pin == {
        "owner_ref": OWNER,
        "draft_id": original.draft_id,
        "revision": 1,
        "node_id": "nested",
        "child_id": child.workflow_id,
        "child_version": 1,
    }
    assert sorted(after[pins], key=lambda row: row[0]["revision"]) == [
        (original_pin,),
        ({**original_pin, "revision": 2},),
    ]


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_registered_draft_two_tab_conflict_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(
        monkeypatch, tmp_path, registered_draft_conflict=True
    )
    assert data["result"] == "Real two-tab draft CAS preserved both editor states"


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_real_registered_draft_stale_close_preserves_active_pins_over_https(monkeypatch, tmp_path):
    data, _, _, _ = run_local_workflow_browser(
        monkeypatch, tmp_path, registered_draft_stale_close=True
    )
    assert data["result"] == "Real stale draft close left the current draft and local edits intact"


def assert_absolute_expiry_browser_ledger(app_dsn, dry_dsn, data):
    assert data["result"] == "Real browser absolute expiry editor HTTPS/PG roundtrip passed"
    saved = data["savedGraph"]
    graph = Graph.model_validate(saved["data"])
    run_id = data["runId"]
    assert (graph.mode, graph.fixture_only, graph.workflow_version) == ("DRY_RUN", True, 1)
    assert graph.reset_policy.calendar_version == XNYS_VERSION
    assert graph.reset_policy.business_days == 1
    assert [n.node_type for n in graph.nodes] == [
        "indicator",
        "latch",
        "condition_result",
        "condition_result",
    ]
    assert graph.approval_hash() == saved["approval_hash"]
    with psycopg.connect(app_dsn) as conn:
        assert conn.execute(
            "SELECT w.workflow_id,w.owner_ref,w.latest_version,v.version,v.definition,v.checksum "
            "FROM control.workflows w JOIN control.workflow_versions v USING(workflow_id)"
        ).fetchall() == [(graph.workflow_id, OWNER, 1, 1, saved["data"], saved["approval_hash"])]
        imports = conn.execute(
            "SELECT run_id,owner_ref,workflow_id,workflow_version,status,payload,payload_hash "
            "FROM control.run_imports"
        ).fetchall()
    [(saved_run_id, owner, workflow_id, version, status, payload, digest)] = imports
    assert (saved_run_id, owner, workflow_id, version, status) == (
        run_id,
        OWNER,
        graph.workflow_id,
        1,
        "imported",
    )
    assert payload == {"graph": saved["data"], "groups": [], "children": []}
    assert digest == canonical_sha256(payload)
    originals = data["evaluations"]
    assert len(originals) == 4
    with psycopg.connect(dry_dsn) as conn:
        assert conn.execute(
            "SELECT run_id,owner_ref,workflow_id,workflow_version,payload_hash,definition,"
            "state,evaluation_seq,stopped FROM workflow.runs"
        ).fetchall() == [
            (run_id, OWNER, graph.workflow_id, 1, digest, payload, originals[-1]["state"], 4, False)
        ]
        records = conn.execute(
            "SELECT run_id,event_id,evaluation_seq,input_hash,input,result "
            "FROM workflow.evaluations ORDER BY evaluation_seq"
        ).fetchall()
        # Friday originals are the complete previously acknowledged wire results,
        # reread from durable rows after the actual Monday reset evaluation.
        for seq, (record, original) in enumerate(zip(records, originals, strict=True), start=1):
            persisted_run, event_id, ordinal, input_hash, raw, result = record
            assert (persisted_run, event_id, ordinal) == (run_id, f"editor-event-{seq}", seq)
            assert raw["event_id"] == event_id and input_hash == canonical_sha256(raw)
            assert raw["evaluation_at"] == result["state"]["evaluation_at"]
            assert result == original
        for table in (
            "intents",
            "refresh_generations",
            "event_inbox",
            "clock_schedules",
            "market_captures",
            "stop_audit",
        ):
            assert conn.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("workflow", table))
            ).fetchone() == (0,)


def assert_manual_evaluation_reply_ledger(app_dsn, dry_dsn, graphs, data):
    pinned, other = graphs
    run_id = data["runId"]
    first, second = data["snapshots"]
    with psycopg.connect(app_dsn) as conn:
        assert conn.execute(
            "SELECT w.workflow_id,w.owner_ref,w.latest_version,v.version,v.definition,v.checksum "
            "FROM control.workflows w JOIN control.workflow_versions v USING(workflow_id) "
            "ORDER BY w.workflow_id"
        ).fetchall() == [
            (g.workflow_id, OWNER, 1, 1, g.model_dump(mode="json"), g.approval_hash())
            for g in (pinned, other)
        ]
        [saved] = conn.execute(
            "SELECT run_id,owner_ref,workflow_id,workflow_version,status,payload,payload_hash "
            "FROM control.run_imports"
        ).fetchall()
    payload = {"graph": pinned.model_dump(mode="json"), "groups": [], "children": []}
    digest = canonical_sha256(payload)
    assert saved == (run_id, OWNER, pinned.workflow_id, 1, "imported", payload, digest)
    with psycopg.connect(dry_dsn) as conn:
        assert conn.execute(
            "SELECT run_id,owner_ref,workflow_id,workflow_version,payload_hash,definition,"
            "state,evaluation_seq,stopped FROM workflow.runs"
        ).fetchall() == [
            (run_id, OWNER, pinned.workflow_id, 1, digest, payload, second["state"], 2, False)
        ]
        records = conn.execute(
            "SELECT run_id,event_id,evaluation_seq,input_hash,input,result "
            "FROM workflow.evaluations ORDER BY evaluation_seq"
        ).fetchall()
        refs = []
        for seq, (record, original) in enumerate(
            zip(records, (first, second), strict=True), start=1
        ):
            row_run, event_id, ordinal, input_hash, body, result = record
            assert (row_run, event_id, ordinal) == (run_id, f"s165-evaluation-{seq}", seq)
            assert input_hash == canonical_sha256(body) and body["event_id"] == event_id
            assert body["evaluation_at"] == result["state"]["evaluation_at"]
            assert result == original and result["state"]["evaluation_seq"] == seq
            [observation] = body["observations"]
            assert observation["observation_id"] == f"s165-observation-{seq}"
            refs.append((run_id, observation["observation_id"], canonical_sha256(observation)))
        assert (
            conn.execute(
                "SELECT run_id,observation_id,content_hash FROM workflow.observation_refs "
                "ORDER BY observation_id"
            ).fetchall()
            == refs
        )
        for table in (
            "intents",
            "refresh_generations",
            "event_inbox",
            "clock_schedules",
            "market_captures",
            "stop_audit",
        ):
            assert conn.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("workflow", table))
            ).fetchone() == (0,)
    # Check the browser projection last so an authentic predecessor RED still
    # verifies exact committed rows and the explicit A recovery/control.
    assert data["staleUi"] == {
        "run": False,
        "result": False,
        "monitor": False,
        "history": False,
        "clockReads": 0,
    }


def typed_roundtrip_graphs():
    child = Graph.model_validate(
        {
            **child_graph().model_dump(mode="json"),
            "workflow_id": "s209-typed-child",
            "name": "S209 typed child",
        }
    )
    latest_child = child.model_dump(mode="json")
    latest_child["workflow_version"] = 2
    latest_child["nodes"][0]["config"]["threshold"] = "25"
    child_v2 = Graph.model_validate(latest_child)
    common = {
        "workflow_id": "s209-typed-parent",
        "name": "S209 typed parent",
        "reset_policy": {"calendar_version": XNYS_VERSION, "business_days": 3},
    }
    a = node("case-a", "indicator", series_id="s209-a", unit="index", threshold="10")
    b = node("case-b", "indicator", series_id="s209-b", unit="index", threshold="20")
    parent_v1 = Graph.model_validate(
        {
            **common,
            "workflow_version": 1,
            "nodes": [a, node("first-out", "condition_result")],
            "edges": [edge("case-a", "first-out")],
        }
    )
    parent_v2 = Graph.model_validate(
        {
            **common,
            "workflow_version": 2,
            "priority": 73,
            "execution_policy": "repeat_per_cycle",
            "nodes": [
                a,
                b,
                node("switch", "switch", case_count=2),
                node(
                    "pinned-call",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                ),
                node("first-out", "condition_result"),
                node("child-out", "condition_result"),
                node("default-out", "condition_result"),
                node("unknown-out", "condition_result"),
            ],
            "edges": [
                edge("case-b", "switch", target_port="case_2"),
                edge("case-a", "switch", target_port="case_1"),
                edge("switch", "pinned-call", "case_2", "activation"),
                edge("pinned-call", "child-out"),
                edge("switch", "first-out", "case_1"),
                edge("switch", "default-out", "default"),
                edge("switch", "unknown-out", "unknown"),
            ],
            "presentation": {
                "case-a": {"x": 43, "y": 61},
                "case-b": {"x": 77, "y": 247},
                "switch": {"x": 302, "y": 143},
                "pinned-call": {"x": 566, "y": 163},
                "first-out": {"x": 609, "y": 27},
                "child-out": {"x": 843, "y": 167},
                "default-out": {"x": 590, "y": 280},
                "unknown-out": {"x": 571, "y": 396},
            },
        }
    )
    return child, child_v2, parent_v1, parent_v2


def typed_roundtrip_rows(app_dsn, dry_dsn):
    with psycopg.connect(app_dsn) as conn:
        app = {
            table: [
                row[0]
                for row in conn.execute(
                    sql.SQL("SELECT to_jsonb(r) FROM {} AS r ORDER BY to_jsonb(r)").format(
                        sql.Identifier("control", table)
                    )
                ).fetchall()
            ]
            for table in (
                "workflows",
                "workflow_versions",
                "workflow_references",
                "group_references",
                "workflow_drafts",
                "workflow_draft_revisions",
                "workflow_draft_child_refs",
                "workflow_draft_group_refs",
                "workflow_version_archives",
                "run_imports",
                "run_reference_releases",
            )
        }
    return app, manual_refresh_reply_rows(dry_dsn)


def probe_typed_roundtrip_save(app, app_dsn, dry_dsn, observed):
    """Sample the real ledgers at actual write entry and after successful COMMIT."""

    async def wrapped(scope, receive, send):
        prefix = "/api/v1/strategy/workflows/"
        path = scope.get("path", "")
        target = path.removeprefix(prefix)

        async def capture(message):
            if message["type"] == "http.response.start" and message["status"] == 200:
                observed.append(("saved", typed_roundtrip_rows(app_dsn, dry_dsn)))
            await send(message)

        if (
            scope["type"] == "http"
            and scope["method"] == "PUT"
            and path.startswith(prefix)
            and target.startswith("workflow-")
            and "/" not in target
        ):
            observed.append(("save-entry", typed_roundtrip_rows(app_dsn, dry_dsn)))
            await app(scope, receive, capture)
        else:
            await app(scope, receive, send)

    return wrapped


def assert_typed_roundtrip_ledger(app_dsn, dry_dsn, graphs, before, data, observed):
    child, latest_child, old_parent, source = graphs
    assert child.approval_hash() != latest_child.approval_hash()
    assert data["exported"] == source.model_dump(mode="json")
    clone = Graph.model_validate(data["imported"])
    clone_id = clone.workflow_id
    assert clone_id not in {source.workflow_id, child.workflow_id}
    clone_graph = {
        **source.model_dump(mode="json"),
        "workflow_id": clone_id,
        "workflow_version": 1,
    }
    assert data["imported"] == clone_graph
    assert data["reloaded"] == clone_graph
    assert clone.approval_hash() != source.approval_hash()
    assert data["saved"] == {"data": clone_graph, "approval_hash": clone.approval_hash()}

    after = typed_roundtrip_rows(app_dsn, dry_dsn)
    assert observed == [("save-entry", before), ("saved", after)]
    old_app, old_mode = before
    app, mode = after
    assert mode == old_mode and not any(mode.values())
    mutable = {"workflows", "workflow_versions", "workflow_references"}
    assert all(app[k] == old_app[k] for k in app.keys() - mutable)
    assert not any(app[k] for k in app.keys() - mutable)
    for table in mutable:
        assert len(app[table]) == len(old_app[table]) + 1
        assert [r for r in app[table] if r["workflow_id"] != clone_id] == old_app[table]

    assert {
        (r["workflow_id"], r["owner_ref"], r["latest_version"]) for r in old_app["workflows"]
    } == {(g.workflow_id, OWNER, 2) for g in (latest_child, source)}
    assert {
        (r["workflow_id"], r["version"]): (r["definition"], r["checksum"])
        for r in old_app["workflow_versions"]
    } == {
        (g.workflow_id, g.workflow_version): (g.model_dump(mode="json"), g.approval_hash())
        for g in (child, latest_child, old_parent, source)
    }
    [registry] = [r for r in app["workflows"] if r["workflow_id"] == clone_id]
    assert registry == {
        "workflow_id": clone_id,
        "owner_ref": OWNER,
        "latest_version": 1,
        "retired_at": None,
        "created_at": registry["created_at"],
    }
    [version] = [r for r in app["workflow_versions"] if r["workflow_id"] == clone_id]
    assert version == {
        "workflow_id": clone_id,
        "version": 1,
        "definition": clone_graph,
        "checksum": clone.approval_hash(),
        "created_at": version["created_at"],
    }
    assert registry["created_at"] is not None and version["created_at"] is not None
    assert old_app["workflow_references"] == [
        {
            "workflow_id": source.workflow_id,
            "workflow_version": 2,
            "child_id": child.workflow_id,
            "child_version": 1,
        }
    ]
    assert [r for r in app["workflow_references"] if r["workflow_id"] == clone_id] == [
        {
            "workflow_id": clone_id,
            "workflow_version": 1,
            "child_id": child.workflow_id,
            "child_version": 1,
        }
    ]


def seed_manual_history(client, graphs, run_id):
    pinned, _ = graphs
    for graph in graphs:
        record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
        saved = client.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": 0, "definition": record["data"]},
        )
        assert saved.status_code == 200 and saved.json() == record
    started = client.post(
        ROOT + "/dry-runs",
        json={
            "run_id": run_id,
            "workflow_id": pinned.workflow_id,
            "workflow_version": 1,
            "approval_hash": pinned.approval_hash(),
        },
    )
    initial = RunState(run_id=run_id)
    assert started.status_code == 200 and started.json() == initial.model_dump(mode="json")
    events, originals = [], []
    for seq, value in enumerate(("11", "9"), 1):
        original = inbox_fixture_event(seq - 1, signal=value)
        event = original.model_copy(
            update={
                "event_id": f"s213-history-{seq}",
                "observations": tuple(o for o in original.observations if o.series_id == "signal"),
            }
        )
        assert len(event.observations) == 1
        events.append(event)
        reply = client.post(
            ROOT + f"/dry-runs/{run_id}/evaluate", json=event.model_dump(mode="json")
        )
        assert reply.status_code == 200
        originals.append(reply.json())
    return events, originals


def probe_manual_history_reply(app, app_dsn, dry_dsn, observed):
    """Read exact durable originals at the actual response boundary of the bare GET."""

    async def wrapped(scope, receive, send):
        async def capture(message):
            if message["type"] == "http.response.start" and message["status"] == 200:
                observed.append(typed_roundtrip_rows(app_dsn, dry_dsn))
            await send(message)

        if (
            scope["type"] == "http"
            and scope["method"] == "GET"
            and scope["path"] == "/api/v1/strategy/dry-runs/s213-ordinary-history/evaluations"
            and not scope["query_string"]
        ):
            await app(scope, receive, capture)
        else:
            await app(scope, receive, send)

    return wrapped


def assert_manual_history_reply_ledger(
    app_dsn, dry_dsn, graphs, run_id, events, originals, before, data, observed, *, switch
):
    a, b = graphs
    assert data["history"] == {"data": originals, "next_cursor": None}
    assert observed == [before]
    assert typed_roundtrip_rows(app_dsn, dry_dsn) == before
    app, mode = before
    assert {(r["workflow_id"], r["owner_ref"], r["latest_version"]) for r in app["workflows"]} == {
        (graph.workflow_id, OWNER, 1) for graph in (a, b)
    }
    assert {
        (r["workflow_id"], r["version"]): (r["definition"], r["checksum"])
        for r in app["workflow_versions"]
    } == {(g.workflow_id, 1): (g.model_dump(mode="json"), g.approval_hash()) for g in (a, b)}
    payload = {"graph": a.model_dump(mode="json"), "groups": [], "children": []}
    digest = canonical_sha256(payload)
    [pin] = app["run_imports"]
    assert pin == {
        "run_id": run_id,
        "owner_ref": OWNER,
        "workflow_id": a.workflow_id,
        "workflow_version": 1,
        "status": "imported",
        "payload": payload,
        "payload_hash": digest,
        "created_at": pin["created_at"],
        "imported_at": pin["imported_at"],
    }
    assert pin["created_at"] is not None and pin["imported_at"] is not None
    assert not any(app[k] for k in app.keys() - {"workflows", "workflow_versions", "run_imports"})
    [run] = mode["runs"]
    assert run == {
        "run_id": run_id,
        "owner_ref": OWNER,
        "workflow_id": a.workflow_id,
        "workflow_version": 1,
        "definition": payload,
        "payload_hash": digest,
        "state": originals[-1]["state"],
        "evaluation_seq": 2,
        "stopped": False,
        "created_at": run["created_at"],
    }
    assert run["created_at"] is not None
    records = sorted(mode["evaluations"], key=lambda r: r["evaluation_seq"])
    observed_refs = []
    prior = RunState(run_id=run_id)
    for seq, (event, result, row, truth) in enumerate(
        zip(events, originals, records, (Truth.TRUE, Truth.FALSE), strict=True), 1
    ):
        raw = event.model_dump(mode="json")
        assert (row["run_id"], row["event_id"], row["evaluation_seq"]) == (
            run_id,
            event.event_id,
            seq,
        )
        assert row["input"] == raw and row["input_hash"] == canonical_sha256(raw)
        assert row["result"] == result and row["committed_at"] is not None
        assert result["source_quality_ok"] and not result["state"]["stopped"]
        assert not result["new_intents"] and not result["refresh_requests"]
        [source] = raw["observations"]
        assert result["nodes"]["out"]["effective"] == truth
        assert result["nodes"]["out"]["input_refs"] == [source["observation_id"]]
        restored = evaluate(a, prior, event)
        assert restored.model_dump(mode="json") == result
        prior = RunState.model_validate(result["state"])
        observed_refs.append((run_id, source["observation_id"], canonical_sha256(source)))
    assert sorted(
        (r["run_id"], r["observation_id"], r["content_hash"]) for r in mode["observation_refs"]
    ) == sorted(observed_refs)
    assert not any(mode[k] for k in mode.keys() - {"runs", "evaluations", "observation_refs"})

    if switch:
        # Do not let the target predecessor RED obscure the exact durable originals.
        assert data["projection"] == {
            "panes": 0,
            "rows": [],
        }, "Delayed ordinary history appeared in another editor"
    else:
        assert data["projection"] == {"panes": 1, "rows": originals}


def manual_save_graphs():
    graphs = []
    for key, threshold in (("a", "10"), ("b", "25")):
        data = child_graph().model_dump(mode="json")
        data.update(workflow_id=f"s211-save-{key}", name=f"S211 canonical {key.upper()}")
        data["nodes"][0]["config"]["threshold"] = threshold
        graphs.append(Graph.model_validate(data))
    return tuple(graphs)


def probe_manual_save_reply(app, app_dsn, dry_dsn, observed):
    """Sample the actual PUT before any write and after commit, without altering the response."""

    async def wrapped(scope, receive, send):
        async def capture(message):
            if message["type"] == "http.response.start" and message["status"] == 200:
                observed.append(("saved", typed_roundtrip_rows(app_dsn, dry_dsn)))
            await send(message)

        if (
            scope["type"] == "http"
            and scope["method"] == "PUT"
            and scope["path"] == "/api/v1/strategy/workflows/s211-save-a"
        ):
            observed.append(("save-entry", typed_roundtrip_rows(app_dsn, dry_dsn)))
            await app(scope, receive, capture)
        else:
            await app(scope, receive, send)

    return wrapped


def assert_manual_save_reply_ledger(app_dsn, dry_dsn, graphs, before, data, observed, *, switch):
    a, b = graphs
    revised = Graph.model_validate(
        {
            **a.model_dump(mode="json"),
            "name": "S211 canonical A saved",
            "workflow_version": 2,
            "reset_policy": {**a.reset_policy.model_dump(mode="json"), "business_days": 3},
        }
    )
    expected = {"data": revised.model_dump(mode="json"), "approval_hash": revised.approval_hash()}
    assert data["saved"] == expected
    assert revised.approval_hash() != a.approval_hash()
    after = typed_roundtrip_rows(app_dsn, dry_dsn)
    assert observed == [("save-entry", before), ("saved", after)]
    old_app, old_mode = before
    app, mode = after
    assert mode == old_mode and not any(mode.values())
    changed = {"workflows", "workflow_versions"}
    assert all(app[k] == old_app[k] for k in app.keys() - changed)
    assert not any(app[k] for k in app.keys() - changed)
    original_registry = {r["workflow_id"]: r for r in old_app["workflows"]}
    assert {
        (r["workflow_id"], r["owner_ref"], r["latest_version"]) for r in original_registry.values()
    } == {(g.workflow_id, OWNER, 1) for g in graphs}
    assert {r["workflow_id"]: r for r in app["workflows"]} == {
        **original_registry,
        a.workflow_id: {**original_registry[a.workflow_id], "latest_version": 2},
    }
    assert {
        (r["workflow_id"], r["version"]): (r["definition"], r["checksum"])
        for r in old_app["workflow_versions"]
    } == {(g.workflow_id, 1): (g.model_dump(mode="json"), g.approval_hash()) for g in graphs}
    rows = {(r["workflow_id"], r["version"]): r for r in app["workflow_versions"]}
    assert len(rows) == 3
    added = rows.pop((a.workflow_id, 2))
    assert added == {
        "workflow_id": a.workflow_id,
        "version": 2,
        "definition": expected["data"],
        "checksum": expected["approval_hash"],
        "created_at": added["created_at"],
    }
    assert added["created_at"] is not None
    assert rows == {(r["workflow_id"], r["version"]): r for r in old_app["workflow_versions"]}

    if switch:
        named = {**b.model_dump(mode="json"), "name": "S211 unsaved B edit"}
        dirty = data["dirty"]
        [new] = dirty["nodes"][len(named["nodes"]) :]
        assert new["node_type"] == "indicator"
        assert new["node_id"] not in {n["node_id"] for n in named["nodes"]}
        assert dirty == {
            **named,
            "nodes": [*named["nodes"], new],
            "presentation": {
                **named["presentation"],
                new["node_id"]: dirty["presentation"][new["node_id"]],
            },
        }
        # Keep the target predecessor failure after exact App/Mode and owner readback.
        assert data["projection"] == {
            "graph": dirty,
            "pinKept": True,
            "undoAvailable": True,
            "steps": [named, dirty],
        }, "Delayed canonical Save replaced the selected editor"
    else:
        assert data["projection"] == {
            "graph": expected["data"],
            "pinAccepted": True,
            "undoCleared": True,
            "redoCleared": True,
        }


def manual_start_reply_app_rows(app_dsn):
    with psycopg.connect(app_dsn) as conn:
        return {
            table: [
                row[0]
                for row in conn.execute(
                    sql.SQL("SELECT to_jsonb(r) FROM {} AS r ORDER BY to_jsonb(r)").format(
                        sql.Identifier("control", table)
                    )
                ).fetchall()
            ]
            for table in (
                "workflows",
                "workflow_versions",
                "workflow_drafts",
                "workflow_draft_revisions",
                "run_imports",
                "run_reference_releases",
            )
        }


def probe_manual_start_reply(app, app_dsn, dry_dsn, observed):
    """Read both committed ledgers independently before delivering the real 200."""

    async def wrapped(scope, receive, send):
        async def capture(message):
            if message["type"] == "http.response.start" and message["status"] == 200:
                observed.append(
                    (manual_start_reply_app_rows(app_dsn), manual_refresh_reply_rows(dry_dsn))
                )
            await send(message)

        if (
            scope["type"] == "http"
            and scope["method"] == "POST"
            and scope["path"] == "/api/v1/strategy/dry-runs"
        ):
            await app(scope, receive, capture)
        else:
            await app(scope, receive, send)

    return wrapped


def assert_manual_start_reply_ledger(
    app_dsn, dry_dsn, graphs, before_app, before_mode, data, observed
):
    a, b = graphs
    initial = data["initial"]
    run_id = initial["run_id"]
    assert initial == RunState(run_id=run_id).model_dump(mode="json")
    payload = {"graph": a.model_dump(mode="json"), "groups": [], "children": []}
    digest = canonical_sha256(payload)
    app_rows = manual_start_reply_app_rows(app_dsn)
    mode_rows = manual_refresh_reply_rows(dry_dsn)
    assert observed == [(app_rows, mode_rows)]
    assert {
        (r["workflow_id"], r["owner_ref"], r["latest_version"]) for r in app_rows["workflows"]
    } == {(a.workflow_id, OWNER, 1), (b.workflow_id, OWNER, 1)}
    assert {
        r["workflow_id"]: (r["version"], r["definition"], r["checksum"])
        for r in app_rows["workflow_versions"]
    } == {g.workflow_id: (1, g.model_dump(mode="json"), g.approval_hash()) for g in graphs}
    assert not before_app["run_imports"] and not any(before_mode.values())
    assert all(before_app[k] == app_rows[k] for k in app_rows if k != "run_imports")
    assert not any(
        app_rows[k]
        for k in ("workflow_drafts", "workflow_draft_revisions", "run_reference_releases")
    )
    [reservation] = app_rows["run_imports"]
    assert reservation == {
        "run_id": run_id,
        "owner_ref": OWNER,
        "workflow_id": a.workflow_id,
        "workflow_version": 1,
        "payload": payload,
        "payload_hash": digest,
        "status": "imported",
        "created_at": reservation["created_at"],
        "imported_at": reservation["imported_at"],
    }
    assert datetime.fromisoformat(reservation["created_at"]) <= datetime.fromisoformat(
        reservation["imported_at"]
    )
    [run] = mode_rows["runs"]
    assert run == {
        "run_id": run_id,
        "owner_ref": OWNER,
        "workflow_id": a.workflow_id,
        "workflow_version": 1,
        "payload_hash": digest,
        "definition": payload,
        "state": initial,
        "evaluation_seq": 0,
        "stopped": False,
        "created_at": run["created_at"],
    }
    assert run["created_at"] is not None
    assert not any(mode_rows[k] for k in mode_rows.keys() - {"runs"})
    # RED should diagnose only the late projection, after proving both durable ledgers.
    assert data["staleUi"] == {
        "run": False,
        "monitor": False,
        "capture": False,
        "extraReads": [],
    }, "Delayed Start reply projected outside originating editor"


def probe_manual_clock_enrollment(app, dry_dsn, observed):
    """Observe actual committed rows and DB time without changing either response."""

    async def wrapped(scope, receive, send):
        prefix = "/api/v1/strategy/dry-runs"
        path = scope.get("path", "")
        phase = (
            "start"
            if path == prefix
            else "clock"
            if path.startswith(prefix + "/")
            and path.removeprefix(prefix + "/").partition("/")[2] == "clock"
            else None
        )

        async def capture(message):
            if message["type"] == "http.response.start" and message["status"] == 200:
                with psycopg.connect(dry_dsn) as conn:
                    sampled_at = store.db_now(conn)
                observed.append((phase, sampled_at, manual_refresh_reply_rows(dry_dsn)))
            await send(message)

        if scope["type"] == "http" and scope["method"] == "POST" and phase:
            await app(scope, receive, capture)
        else:
            await app(scope, receive, send)

    return wrapped


def assert_manual_clock_enrollment_ledger(app_dsn, dry_dsn, graphs, data, observed, *, switch):
    a, b = graphs
    initial, clock = (data[key] for key in ("initial", "clock"))
    run_id = initial["run_id"]
    assert initial == RunState(run_id=run_id).model_dump(mode="json")
    payload = {"graph": a.model_dump(mode="json"), "groups": [], "children": []}
    digest = canonical_sha256(payload)
    with psycopg.connect(app_dsn) as conn:
        assert conn.execute(
            "SELECT w.workflow_id,w.owner_ref,w.latest_version,v.version,v.definition,v.checksum "
            "FROM control.workflows w JOIN control.workflow_versions v USING(workflow_id) "
            "ORDER BY w.workflow_id"
        ).fetchall() == [
            (g.workflow_id, OWNER, 1, 1, g.model_dump(mode="json"), g.approval_hash())
            for g in (a, b)
        ]
        assert conn.execute(
            "SELECT run_id,owner_ref,workflow_id,workflow_version,status,payload,payload_hash "
            "FROM control.run_imports"
        ).fetchall() == [(run_id, OWNER, a.workflow_id, 1, "imported", payload, digest)]
        (auth_version,) = conn.execute(
            "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s",
            (OWNER,),
        ).fetchone()
    (start_phase, before_at, before), (clock_phase, after_at, after) = observed
    assert (start_phase, clock_phase) == ("start", "clock")
    assert after == manual_refresh_reply_rows(dry_dsn)
    [row] = before["runs"]
    assert (row["run_id"], row["owner_ref"], row["workflow_id"], row["workflow_version"]) == (
        run_id,
        OWNER,
        a.workflow_id,
        1,
    )
    assert row["definition"] == payload and row["payload_hash"] == digest
    assert row["state"] == initial and row["evaluation_seq"] == 0 and not row["stopped"]
    assert not before["clock_schedules"]
    assert all(before[k] == after[k] for k in after if k != "clock_schedules")
    [schedule] = after["clock_schedules"]
    due = datetime.fromisoformat(schedule["next_due"])
    assert before_at <= due <= after_at
    assert schedule == {
        "run_id": run_id,
        "auth_version": auth_version,
        "status": "active",
        "next_due": schedule["next_due"],
        "fence": 0,
        "lease_owner": None,
        "lease_until": None,
        "last_tick": None,
        "reason": None,
    }
    assert clock == store.ClockStatus(status="active", next_due=due, due_now=True).model_dump(
        mode="json"
    )
    assert not any(after[k] for k in after.keys() - {"runs", "clock_schedules"})
    # Keep the expected old-build failure after every real schedule/control assertion.
    if switch:
        assert data["projection"] == {
            "inputRetained": True,
            "oldClockVisible": False,
            "oldRunVisible": False,
            "extraReads": [],
        }, "Delayed Clock enrollment cleared another editor's evaluation input"
    else:
        assert data["projection"] == {"inputCleared": True, "activeVisible": True}


def probe_manual_stop_reply(app, dry_dsn, observed):
    """Sample the committed Mode rows at each actual response, without changing it."""

    async def wrapped(scope, receive, send):
        path = scope.get("path", "")
        prefix = "/api/v1/strategy/dry-runs/"
        _, _, action = path.removeprefix(prefix).partition("/")

        async def capture(message):
            if message["type"] == "http.response.start" and message["status"] == 200:
                observed.append((action, manual_refresh_reply_rows(dry_dsn)))
            await send(message)

        if (
            scope["type"] == "http"
            and scope["method"] == "POST"
            and path.startswith(prefix)
            and action in {"evaluate", "stop"}
        ):
            await app(scope, receive, capture)
        else:
            await app(scope, receive, send)

    return wrapped


def assert_manual_stop_reply_ledger(app_dsn, dry_dsn, graphs, seed, data, observed):
    a, b = graphs
    initial, first, stopped = (data[key] for key in ("initial", "first", "stopped"))
    run_id = initial["run_id"]
    raw = seed.model_dump(mode="json")
    payload = {"graph": a.model_dump(mode="json"), "groups": [], "children": []}
    digest = canonical_sha256(payload)
    expected = evaluate(a, RunState.model_validate(initial), seed)
    assert first == expected.model_dump(mode="json")
    assert not first["new_intents"] and not first["refresh_requests"]
    assert not first["state"]["stopped"] and not first["state"]["pending"]
    assert stopped == {**first["state"], "stopped": True, "stop_reason": "operator"}

    with psycopg.connect(app_dsn) as conn:
        assert conn.execute(
            "SELECT w.workflow_id,w.owner_ref,w.latest_version,v.version,v.definition,v.checksum "
            "FROM control.workflows w JOIN control.workflow_versions v USING(workflow_id) "
            "ORDER BY w.workflow_id"
        ).fetchall() == [
            (g.workflow_id, OWNER, 1, 1, g.model_dump(mode="json"), g.approval_hash())
            for g in (a, b)
        ]
        assert conn.execute(
            "SELECT run_id,owner_ref,workflow_id,workflow_version,status,payload,payload_hash "
            "FROM control.run_imports"
        ).fetchall() == [(run_id, OWNER, a.workflow_id, 1, "imported", payload, digest)]
    (seed_route, before), (stop_route, after) = observed
    assert (seed_route, stop_route) == ("evaluate", "stop")
    assert after == manual_refresh_reply_rows(dry_dsn)
    [old] = before["runs"]
    [new] = after["runs"]
    assert old["run_id"] == run_id and old["owner_ref"] == OWNER
    assert old["payload_hash"] == digest and old["definition"] == payload
    assert old["state"] == first["state"] and not old["stopped"] and old["evaluation_seq"] == 1
    assert new == {**old, "state": stopped, "stopped": True}
    [audit] = after["stop_audit"]
    assert not before["stop_audit"]
    assert (audit["run_id"], audit["reason"]) == (run_id, "operator")
    assert audit["created_at"] is not None
    assert all(before[key] == after[key] for key in after if key not in {"runs", "stop_audit"})
    [record] = after["evaluations"]
    assert (record["run_id"], record["event_id"], record["evaluation_seq"]) == (
        run_id,
        raw["event_id"],
        1,
    )
    assert record["input"] == raw and record["input_hash"] == canonical_sha256(raw)
    assert record["result"] == first
    [source] = raw["observations"]
    assert after["observation_refs"] == [
        {
            "run_id": run_id,
            "observation_id": source["observation_id"],
            "content_hash": canonical_sha256(source),
        }
    ]
    assert not any(
        after[table]
        for table in after.keys() - {"runs", "stop_audit", "evaluations", "observation_refs"}
    )
    # A predecessor RED still proves actual terminal state and exact readback first.
    assert data["staleUi"] == {
        "run": False,
        "monitor": False,
        "clock": False,
        "clockReads": 0,
        "historyReads": 0,
    }, "Delayed Stop reply projected outside originating editor"


def manual_refresh_reply_rows(dry_dsn):
    tables = (
        "runs",
        "evaluations",
        "observation_refs",
        "refresh_generations",
        "refresh_snapshots",
        "intents",
        "event_inbox",
        "stop_audit",
        "clock_schedules",
        "worker_pool",
        "market_captures",
    )
    with psycopg.connect(dry_dsn) as conn:
        return {
            table: [
                row[0]
                for row in conn.execute(
                    sql.SQL("SELECT to_jsonb(r) FROM {} AS r ORDER BY to_jsonb(r)").format(
                        sql.Identifier("workflow", table)
                    )
                ).fetchall()
            ]
            for table in tables
        }


def probe_manual_refresh_reply(app, dry_dsn, observed):
    """Capture exact durable state before forwarding the actual completion response."""

    async def wrapped(scope, receive, send):
        prefix = "/api/v1/strategy/dry-runs/"
        path = scope.get("path", "")

        async def capture(message):
            if message["type"] == "http.response.start" and message["status"] == 200:
                observed.append(manual_refresh_reply_rows(dry_dsn))
            await send(message)

        if (
            scope["type"] == "http"
            and scope["method"] == "POST"
            and path.startswith(prefix)
            and path.removeprefix(prefix).partition("/")[2].startswith("refresh/")
        ):
            await app(scope, receive, capture)
        else:
            await app(scope, receive, send)

    return wrapped


def assert_manual_refresh_reply_ledger(app_dsn, dry_dsn, graphs, seed, low, data, observed):
    a, b = graphs
    initial = data["initial"]
    first, second = data["history"]
    run_id = initial["run_id"]
    [request] = first["refresh_requests"]
    generation = request["generation"]
    raw = seed.model_dump(mode="json")
    acknowledged = {
        **low.model_dump(mode="json"),
        "refresh": {"generation": generation, "status": "completed"},
    }
    payload = {"graph": a.model_dump(mode="json"), "groups": [], "children": []}
    digest = canonical_sha256(payload)
    first_expected = evaluate(a, RunState.model_validate(initial), seed)
    assert first == first_expected.model_dump(mode="json")
    assert second == evaluate(
        a, first_expected.state, Evaluation.model_validate(acknowledged)
    ).model_dump(mode="json")
    assert first["state"]["pending"] == {"intent": request}
    assert low.evaluation_at < datetime.fromisoformat(request["deadline_at"])
    assert not second["state"]["pending"] and not second["state"]["emitted"]
    assert (
        second["source_quality_ok"] and not second["new_intents"] and not second["refresh_requests"]
    )
    assert all(second["nodes"][node]["effective"] == "FALSE" for node in ("c", "stop", "intent"))

    with psycopg.connect(app_dsn) as conn:
        assert conn.execute(
            "SELECT w.workflow_id,w.owner_ref,w.latest_version,v.version,v.definition,v.checksum "
            "FROM control.workflows w JOIN control.workflow_versions v USING(workflow_id) "
            "ORDER BY w.workflow_id"
        ).fetchall() == [
            (g.workflow_id, OWNER, 1, 1, g.model_dump(mode="json"), g.approval_hash())
            for g in (a, b)
        ]
        assert conn.execute(
            "SELECT run_id,owner_ref,workflow_id,workflow_version,status,payload,payload_hash "
            "FROM control.run_imports"
        ).fetchall() == [(run_id, OWNER, a.workflow_id, 1, "imported", payload, digest)]
    saved = manual_refresh_reply_rows(dry_dsn)
    assert observed == [saved]  # Once, before the genuine 200 left the backend.
    [run] = saved["runs"]
    assert run["run_id"] == run_id and run["owner_ref"] == OWNER
    assert run["payload_hash"] == digest and run["definition"] == payload
    assert run["state"] == second["state"] and run["evaluation_seq"] == 2 and not run["stopped"]
    by_seq = {r["evaluation_seq"]: r for r in saved["evaluations"]}
    assert set(by_seq) == {1, 2} and len(saved["evaluations"]) == 2
    for seq, (body, result) in enumerate(((raw, first), (acknowledged, second)), 1):
        record = by_seq[seq]
        assert (record["run_id"], record["event_id"]) == (run_id, body["event_id"])
        assert record["input"] == body and record["input_hash"] == canonical_sha256(body)
        assert record["result"] == result and result["state"]["evaluation_seq"] == seq
    assert saved["refresh_generations"] == [
        {
            "run_id": run_id,
            "generation": generation,
            "node_id": "intent",
            "request": request,
            "created_seq": 1,
            "status": "canceled",
            "finished_seq": 2,
            "reason": "intent",
        }
    ]
    [snapshot] = saved["refresh_snapshots"]
    assert (snapshot["run_id"], snapshot["generation"], snapshot["event_id"]) == (
        run_id,
        generation,
        acknowledged["event_id"],
    )
    assert snapshot["input"] == acknowledged and snapshot["input_hash"] == canonical_sha256(
        acknowledged
    )
    assert snapshot["recorded_at"] is not None
    assert {
        (ref["run_id"], ref["observation_id"], ref["content_hash"])
        for ref in saved["observation_refs"]
    } == {
        (run_id, item["observation_id"], canonical_sha256(item))
        for body in (raw, acknowledged)
        for item in body["observations"]
    }
    assert all(
        not saved[t]
        for t in (
            "intents",
            "event_inbox",
            "stop_audit",
            "clock_schedules",
            "worker_pool",
            "market_captures",
        )
    )
    # Keep projection last: baseline RED must still prove the actual commit and A readback.
    assert data["staleUi"] == {
        "run": False,
        "result": False,
        "monitor": False,
        "history": False,
        "clockReads": 0,
    }, "A's manual Refresh result attached to the dirty B editor"


def inbox_reply_rows(dry_dsn, *, refresh=False):
    with psycopg.connect(dry_dsn) as conn:
        rows = conn.execute(
            "SELECT run_id,event_id,ordinal,status,input_hash,input,queued_at,evaluation_at,"
            "finished_at,evaluation_seq,reason,fence,lease_owner,lease_until "
            "FROM workflow.event_inbox"
        ).fetchall()
        if refresh:
            return rows, conn.execute(
                "SELECT run_id,generation,event_id,input_hash,input,recorded_at "
                "FROM workflow.refresh_snapshots"
            ).fetchall()
        return rows


def probe_inbox_post_commit(app, dry_dsn, observed, *, refresh=False):
    """Read with an independent Mode connection before forwarding real POST headers."""

    async def wrapped(scope, receive, send):
        prefix = "/api/v1/strategy/dry-runs/"
        path = scope.get("path", "")
        route = path.removeprefix(prefix).partition("/")[2]
        selected = route.startswith("inbox-refresh/") if refresh else route == "inbox"

        async def capture(message):
            if message["type"] == "http.response.start" and message["status"] == 200:
                observed.append(inbox_reply_rows(dry_dsn, refresh=refresh))
            await send(message)

        if (
            scope["type"] == "http"
            and scope["method"] == "POST"
            and path.startswith(prefix)
            and selected
        ):
            await app(scope, receive, capture)
        else:
            await app(scope, receive, send)

    return wrapped


def assert_inbox_reply_ledger(app_dsn, dry_dsn, graphs, data, observed, *, refresh=None):
    pinned, other = graphs
    initial, receipt = data["initial"], data["queued"]
    run_id = initial["run_id"]
    body = Evaluation.model_validate(data["original"]).model_dump(mode="json")
    state = initial
    generations, expected_evals, expected_refs = [], [], []
    captured = inbox_reply_rows(dry_dsn, refresh=refresh is not None)
    assert observed == [captured, captured]
    if refresh is None:
        rows = captured
        assert body["event_id"] == receipt["event_id"] == "s196-queued-original"
    else:
        seed = Evaluation.model_validate(refresh["seed"])
        seeded = data["seeded"]
        assert seeded == evaluate(pinned, RunState.model_validate(initial), seed).model_dump(
            mode="json"
        )
        [request] = seeded["refresh_requests"]
        generation = request["generation"]
        state = seeded["state"]
        assert state["evaluation_seq"] == 1 and not state["stopped"] and not state["emitted"]
        assert state["pending"] == {"intent": request} and not seeded["new_intents"]
        assert seeded["source_quality_ok"] and seeded["nodes"]["stop"]["effective"] == "FALSE"
        assert body == refresh["completion"] and body["event_id"] == receipt["event_id"] == "e1"
        assert seed.evaluation_at < datetime.fromisoformat(body["evaluation_at"])
        assert datetime.fromisoformat(body["evaluation_at"]) < datetime.fromisoformat(
            request["deadline_at"]
        )
        body = {**body, "refresh": {"generation": generation, "status": "completed"}}
        rows, snapshots = captured
        [snapshot] = snapshots
        assert snapshot[:5] == (run_id, generation, body["event_id"], canonical_sha256(body), body)
        assert snapshot[5] is not None
        generations = [(run_id, generation, "intent", request, 1, "pending", None, None)]
        seed_body = seed.model_dump(mode="json")
        expected_evals = [
            (run_id, seed.event_id, 1, canonical_sha256(seed_body), seed_body, seeded)
        ]
        expected_refs = sorted(
            (run_id, item["observation_id"], canonical_sha256(item))
            for item in seed_body["observations"]
        )
    payload = {"graph": pinned.model_dump(mode="json"), "groups": [], "children": []}
    digest = canonical_sha256(payload)
    with psycopg.connect(app_dsn) as conn:
        assert conn.execute(
            "SELECT w.workflow_id,w.owner_ref,w.latest_version,v.version,v.definition,v.checksum "
            "FROM control.workflows w JOIN control.workflow_versions v USING(workflow_id) "
            "ORDER BY w.workflow_id"
        ).fetchall() == [
            (g.workflow_id, OWNER, 1, 1, g.model_dump(mode="json"), g.approval_hash())
            for g in (pinned, other)
        ]
        assert conn.execute(
            "SELECT run_id,owner_ref,workflow_id,workflow_version,status,payload,payload_hash "
            "FROM control.run_imports"
        ).fetchall() == [(run_id, OWNER, pinned.workflow_id, 1, "imported", payload, digest)]
    assert rows == [
        (
            run_id,
            receipt["event_id"],
            1,
            "queued",
            canonical_sha256(body),
            body,
            datetime.fromisoformat(receipt["queued_at"]),
            datetime.fromisoformat(receipt["evaluation_at"]),
            None,
            None,
            None,
            0,
            None,
            None,
        )
    ]
    with psycopg.connect(dry_dsn) as conn:
        assert conn.execute(
            "SELECT run_id,owner_ref,workflow_id,workflow_version,payload_hash,definition,"
            "state,evaluation_seq,stopped FROM workflow.runs"
        ).fetchall() == [
            (
                run_id,
                OWNER,
                pinned.workflow_id,
                1,
                digest,
                payload,
                state,
                state["evaluation_seq"],
                False,
            )
        ]
        assert (
            conn.execute(
                "SELECT run_id,generation,node_id,request,created_seq,status,finished_seq,reason "
                "FROM workflow.refresh_generations"
            ).fetchall()
            == generations
        )
        assert (
            conn.execute(
                "SELECT run_id,event_id,evaluation_seq,input_hash,input,result "
                "FROM workflow.evaluations"
            ).fetchall()
            == expected_evals
        )
        assert (
            sorted(
                conn.execute(
                    "SELECT run_id,observation_id,content_hash FROM workflow.observation_refs"
                ).fetchall()
            )
            == expected_refs
        )
        if refresh is None:
            assert conn.execute("SELECT count(*) FROM workflow.refresh_snapshots").fetchone() == (
                0,
            )
        for table in (
            "intents",
            "clock_schedules",
            "market_captures",
            "stop_audit",
            "worker_pool",
        ):
            assert conn.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("workflow", table))
            ).fetchone() == (0,)
    # RED must fail only the UI projection assertion, after durable/read/control proof.
    kind = "Refresh " if refresh is not None else ""
    assert data["staleReceipt"] is False, f"A's queued {kind}receipt appeared in the dirty B editor"


def run_intraday_permission_browser(web, tmp_path, payload, revoke_and_check):
    """One native observation marker, one committed disposable cut, one private ack."""
    acknowledgment = tmp_path / "intraday-source-permission-committed"
    assert not acknowledgment.exists()
    key = "AUTOAXE_GROUP_REVOCATION_ACK"
    env = {**os.environ, key: str(acknowledgment)}
    if env.get("WSL_INTEROP") or env.get("WSL_DISTRO_NAME"):
        values = env.get("WSLENV", "").split(":")
        env["WSLENV"] = ":".join(
            [value for value in values if value and value.split("/")[0] != key] + [key + "/p"]
        )
    with (
        ThreadPoolExecutor(max_workers=2) as worker,
        subprocess.Popen(
            ["node", "tests/strategy-real.mjs"],
            cwd=web,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
        ) as child,
    ):
        assert child.stdin is not None and child.stdout is not None and child.stderr is not None

        def receive_marker():
            denied = None
            trace = []
            for line in child.stderr:
                trace.append(line)
                if line.rstrip("\r\n") == "AUTOAXE_S171_INTRADAY_APPROVED_VISIBLE":
                    assert denied is None
                    denied = revoke_and_check()
                    trace.append("committed-intraday-permission: signed marker, DB cut committed\n")
                    temporary = acknowledgment.with_suffix(".tmp")
                    temporary.write_text("revoked\n", encoding="utf-8")
                    temporary.replace(acknowledgment)
            return denied, "".join(trace)

        marker = worker.submit(receive_marker)
        output = worker.submit(child.stdout.read)
        try:
            child.stdin.write(json.dumps(payload))
            child.stdin.close()
            child.wait(timeout=90)  # Same budget as the existing signed roundtrip.
        except BaseException as exc:
            if child.poll() is None:
                child.kill()
                child.wait()
            if isinstance(exc, subprocess.TimeoutExpired):
                _, exc.stderr = marker.result()
            raise
        denied, diagnostics = marker.result()
        assert child.returncode == 0, diagnostics[:4000]
        assert denied is not None and acknowledgment.is_file()
        return json.loads(output.result()), denied


def assert_only_fixture_source_revoked(before, after):
    allowed = {"catalog.source_registry", "catalog.permission_versions"}
    assert before.keys() == after.keys()
    assert {k: v for k, v in before.items() if k not in allowed} == {
        k: v for k, v in after.items() if k not in allowed
    }

    def sources(snapshot):
        return {r["source_id"]: r for (r,) in snapshot["catalog.source_registry"]}

    def versions(snapshot):
        return {
            (r["source_id"], r["permission_version"]): r["definition"]
            for (r,) in snapshot["catalog.permission_versions"]
        }

    previous, current = sources(before), sources(after)
    old, new = previous.pop(SOURCE), current.pop(SOURCE)
    assert previous == current
    assert (old["permission_status"], old["enabled"], old["allow_fetch"], old["allow_storage"]) == (
        "approved",
        True,
        True,
        True,
    )
    assert not old["allow_trading"] and not old["allow_redistribution"]
    version = old["permission_version"] + 1
    assert new["verified_at"] is not None
    assert new == {
        **old,
        "permission_status": "blocked",
        "enabled": False,
        "allow_fetch": False,
        "allow_storage": False,
        "evidence_ref": "disposable-fixture-s171-revoked",
        "permission_version": version,
        "verified_at": new["verified_at"],
    }
    prior_history, current_history = versions(before), versions(after)
    assert (SOURCE, version) not in prior_history
    assert current_history.pop((SOURCE, version)) == new
    assert current_history == prior_history


def assert_intraday_revision_group_browser(
    monkeypatch, tmp_path, web, app, dry, admin, writer, reader, signed, *, revoke_permission=False
):
    definition = group()
    record = {"data": definition.model_dump(mode="json"), "checksum": definition.checksum()}
    later = REFERENCE + timedelta(seconds=2)
    original = price("NVDA", "99", REFERENCE - timedelta(seconds=2))
    updated_at = REFERENCE + timedelta(seconds=1)
    revised = replace(original, value="100", received_at=updated_at, available_at=updated_at)

    with psycopg.connect(app) as conn:
        store.save_definition(conn, OWNER, definition, 0)
    with psycopg.connect(admin, dbname="autoaxe_market") as conn:
        set_permission(
            conn,
            SOURCE,
            approved=True,
            evidence="disposable-fixture-s170",
            fetch=True,
            storage=True,
        )
        assert conn.execute(
            "SELECT permission_status,enabled,allow_fetch,allow_storage,allow_trading,"
            "allow_redistribution FROM catalog.source_registry WHERE source_id=%s",
            (SOURCE,),
        ).fetchone() == ("approved", True, True, True, False, False)

    def seed(candidate):
        with psycopg.connect(writer) as conn:
            id_, revision, created = ingest(conn, candidate)
            assert created
        # Same isolated time model as the committed intraday backend fixture.
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            assert (
                conn.execute(
                    "UPDATE market.observations SET ingested_at=%s WHERE observation_id=%s",
                    (candidate.available_at + timedelta(milliseconds=1), id_),
                ).rowcount
                == 1
            )
        return id_, revision

    old_id, old_revision = seed(original)
    fixed_id, fixed_revision = seed(revised)
    assert (old_revision, fixed_revision) == (1, 2) and old_id != fixed_id
    qld_baseline_id, qld_base_revision = seed(price("QLD", "50", REFERENCE - timedelta(seconds=3)))
    nvda_current_id, nvda_current_revision = seed(price("NVDA", "104", NOW - timedelta(seconds=2)))
    qld_current_id, qld_current_revision = seed(price("QLD", "49", NOW - timedelta(seconds=1)))
    assert qld_base_revision == nvda_current_revision == qld_current_revision == 1
    with psycopg.connect(writer) as conn:
        for key in ("NVDA_REGULAR_PRICE", "QLD_REGULAR_PRICE"):
            conn.execute(
                "INSERT INTO ops.collector_health(series_id,status,reason,checked_at) "
                "VALUES (%s,'healthy','fixture',%s)",
                (key, NOW - timedelta(seconds=1)),
            )
    with psycopg.connect(reader) as conn:
        anchors = conn.execute(
            "SELECT o.observation_id::text,o.revision,o.value::text,o.source_event_at,"
            "o.available_at,o.ingested_at,o.mapping_version,e.payload_hash "
            "FROM market.observations o JOIN market.source_events e "
            "ON o.observation_id=e.observation_id AND o.partition_at=e.partition_at "
            "WHERE o.series_id=%s AND o.source_event_key=%s ORDER BY o.revision",
            (original.series_id, original.key),
        ).fetchall()
    for row, candidate, id_, revision in zip(
        anchors, (original, revised), (old_id, fixed_id), (1, 2), strict=True
    ):
        mapping, checksum = row[-2:]
        assert row[:-2] == (
            id_,
            revision,
            candidate.value,
            candidate.source_event_at,
            candidate.available_at,
            candidate.available_at + timedelta(milliseconds=1),
        )
        assert checksum == canonical_sha256(
            {
                "value": candidate.value,
                "source_event_at": utc_string(candidate.source_event_at),
                "quality": "valid",
                "metadata": candidate.metadata,
                "mapping_version": mapping,
            }
        )
    assert anchors[0][5] < REFERENCE < anchors[1][5] < later < NOW

    def protected_state():
        snapshot = {}
        for dsn, tables in (
            (
                app,
                (
                    "identity.user_grants",
                    "control.stock_groups",
                    "control.stock_group_versions",
                    "control.group_references",
                    "control.run_imports",
                ),
            ),
            (
                psycopg.conninfo.make_conninfo(admin, dbname="autoaxe_market"),
                (
                    "catalog.source_registry",
                    "catalog.permission_versions",
                    "market.source_events",
                    "market.observations",
                    "market.latest_observations",
                    "market.series_versions",
                    "ops.collector_health",
                    "ops.jobs",
                    "ops.outbox",
                ),
            ),
            (
                dry,
                (
                    "workflow.runs",
                    "workflow.evaluations",
                    "workflow.intents",
                    "workflow.refresh_generations",
                ),
            ),
        ):
            with psycopg.connect(dsn) as conn:
                for table in tables:
                    snapshot[table] = conn.execute(
                        sql.SQL(
                            "SELECT to_jsonb(rec) FROM {} AS rec ORDER BY to_jsonb(rec)::text"
                        ).format(sql.Identifier(*table.split(".")))
                    ).fetchall()
        return snapshot

    before = protected_state()
    [(group_row,)] = before["control.stock_groups"]
    [(version_row,)] = before["control.stock_group_versions"]
    assert (group_row["owner_ref"], group_row["latest_version"], group_row["retired_at"]) == (
        OWNER,
        1,
        None,
    )
    assert (version_row["definition"], version_row["checksum"]) == (
        record["data"],
        record["checksum"],
    )
    with monkeypatch.context() as fixture:
        fixture.setattr(intraday_market, "snapshot_now", lambda _conn: NOW)

        def verified_preview(reference):
            with psycopg.connect(reader) as conn:
                result = intraday_market.preview(conn, definition, reference).model_dump(
                    mode="json"
                )
            assert result["snapshot_hash"] == canonical_sha256(
                {k: v for k, v in result.items() if k != "snapshot_hash"}
            )
            assert result["execution_allowed"] is False
            return result

        full = verified_preview(later)
        nvda, qld = "XNAS:NVDA:equity", "ARCX:QLD:etf"
        assert (full["quality"], full["valid_count"], full["weight_coverage"]) == (
            "committed_regular_prices",
            2,
            "100",
        )
        assert (full["metrics"]["GROUP_AVG_RETURN"], full["metrics"]["GROUP_WEIGHTED_RETURN"]) == (
            "1",
            "2.5",
        )
        committed = {row["observation_id"]: row for (row,) in before["market.observations"]}
        assert len(committed) == 5
        for member, leg, id_ in (
            (nvda, "baseline", fixed_id),
            (nvda, "current", nvda_current_id),
            (qld, "baseline", qld_baseline_id),
            (qld, "current", qld_current_id),
        ):
            row = committed[id_]
            expected_ref = {
                key: row[key]
                for key in (
                    "series_id",
                    "observation_id",
                    "revision",
                    "series_version",
                    "permission_version",
                    "mapping_version",
                )
            }
            expected_ref.update(
                {
                    key: utc_string(datetime.fromisoformat(row[key]))
                    for key in ("source_event_at", "available_at", "ingested_at")
                }
            )
            expected_ref["calendar_version"] = row["metadata"]["calendar_version"]
            assert full["pairs"][member][leg] == expected_ref
            assert full["pairs"][member][leg + "_price"] == str(row["value"])
        payload = {
            **signed,
            "intradayRevisionAcceptance": {
                "record": record,
                "later": utc_string(later),
                "earlier": utc_string(REFERENCE),
                "revised": fixed_id,
                "original": old_id,
            },
        }
        if revoke_permission:
            payload["intradayRevisionAcceptance"]["revokePermission"] = True

            def revoke_and_check():
                with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                    set_permission(
                        conn,
                        SOURCE,
                        approved=False,
                        evidence="disposable-fixture-s171-revoked",
                        fetch=False,
                        storage=False,
                    )
                denied = verified_preview(later)
                assert (denied["quality"], denied["valid_count"], denied["total_count"]) == (
                    "UNKNOWN",
                    0,
                    2,
                )
                assert denied["weight_coverage"] == "0" and not denied["pairs"]
                assert denied["excluded"] == {i: "source_permission_denied" for i in (nvda, qld)}
                assert denied["metrics"] == {
                    key: "0" if key == "GROUP_COVERAGE" else None for key in full["metrics"]
                }
                assert denied["snapshot_hash"] != full["snapshot_hash"]
                for field in ("reference_at", "as_of", "group_id", "version", "group_checksum"):
                    assert denied[field] == full[field]
                return denied

            with child_browser_progress(True):
                actual, denied = run_intraday_permission_browser(
                    web, tmp_path, payload, revoke_and_check
                )
            shaped = actual.pop("memberTables")
            assert actual == {"full": full, "denied": denied}
            assert_only_fixture_source_revoked(before, protected_state())
            assert shaped == [True, True], "Missing ordered intraday member quality table"
            return
        restricted = verified_preview(REFERENCE)
        assert (
            restricted["quality"],
            restricted["valid_count"],
            restricted["weight_coverage"],
        ) == ("UNKNOWN", 1, "25")
        assert restricted["excluded"] == {nvda: "missing_or_unverified_price_pair"}
        assert restricted["pairs"] == {qld: full["pairs"][qld]}
        assert restricted["metrics"] == {
            key: "50" if key == "GROUP_COVERAGE" else None for key in full["metrics"]
        }
        with child_browser_progress(True):
            run = subprocess.run(
                ["node", "tests/strategy-real.mjs"],
                cwd=web,
                input=json.dumps(payload),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
                check=False,
            )
        assert run.returncode == 0, (run.stderr or "")[:3000]
        actual = json.loads(run.stdout)
        shaped = actual.pop("memberTables")
        assert actual == {"full": full, "restricted": restricted}
    assert protected_state() == before
    assert shaped == [True, True], "Missing ordered intraday member quality table"


def assert_quantitative_group_browser(web, app_dsn, dry_dsn, signed):
    original = group_definition()
    group = StockGroup.model_validate(
        {
            **original.model_dump(mode="json"),
            "weighting_method": "fixed",
            "members": [
                {**member.model_dump(mode="json"), "weight": weight}
                for member, weight in zip(original.members, ("2", "0", "1", "1", "1"), strict=True)
            ],
        }
    )
    policy, base = group_inputs(group)
    policy = policy.model_copy(update={"min_count": 5})
    samples = tuple(
        sample.model_copy(
            update={
                "source_event_at": policy.as_of - timedelta(seconds=4 - i),
                "available_at": policy.as_of - timedelta(seconds=4 - i),
            }
        )
        for i, sample in enumerate(base)
    )
    definition = group.model_dump(mode="json")
    checksum = canonical_sha256(definition)
    policy_body = policy.model_dump(mode="json")
    policy_checksum = canonical_sha256({k: v for k, v in policy_body.items() if k != "as_of"})
    assert checksum == group.checksum() and policy_checksum == policy.checksum()
    with psycopg.connect(app_dsn) as conn:
        store.save_definition(conn, OWNER, group, 0)

    def protected_state():
        # The authorized POST and catalogue GET may renew session metadata;
        # only group/registry, grant and ledger business records are frozen.
        snapshot = {}
        for dsn, tables in (
            (
                app_dsn,
                (
                    "identity.user_grants",
                    "control.stock_groups",
                    "control.stock_group_versions",
                    "control.group_references",
                    "control.workflows",
                    "control.run_imports",
                ),
            ),
            (
                dry_dsn,
                (
                    "workflow.runs",
                    "workflow.evaluations",
                    "workflow.observation_refs",
                    "workflow.intents",
                    "workflow.refresh_generations",
                    "workflow.clock_schedules",
                    "workflow.event_inbox",
                    "workflow.market_captures",
                ),
            ),
        ):
            with psycopg.connect(dsn) as conn:
                for table in tables:
                    snapshot[table] = conn.execute(
                        sql.SQL(
                            "SELECT to_jsonb(rec) FROM {} AS rec ORDER BY to_jsonb(rec)::text"
                        ).format(sql.Identifier(*table.split(".")))
                    ).fetchall()
        return snapshot

    baseline = protected_state()
    [(header,)] = baseline["control.stock_groups"]
    assert (header["group_id"], header["owner_ref"], header["latest_version"]) == (
        group.group_id,
        OWNER,
        1,
    )
    assert header["retired_at"] is None
    [(v1,)] = baseline["control.stock_group_versions"]
    assert (v1["group_id"], v1["version"], v1["definition"], v1["checksum"]) == (
        group.group_id,
        1,
        definition,
        checksum,
    )
    assert not any(
        rows
        for table, rows in baseline.items()
        if table.startswith("workflow.")
        or table in {"control.group_references", "control.run_imports"}
    )

    with child_browser_progress(True):
        result = subprocess.run(
            ["node", "tests/strategy-real.mjs"],
            cwd=web,
            input=json.dumps(
                {
                    **signed,
                    "groupQuantitativeAcceptance": {
                        "record": {"data": definition, "checksum": checksum},
                        "body": {
                            "version": 1,
                            "policy": policy_body,
                            "samples": [s.model_dump(mode="json") for s in samples],
                        },
                        "policyChecksum": policy_checksum,
                    },
                }
            ),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    assert result.returncode == 0, (result.stderr or "")[:3000]
    browser = json.loads(result.stdout)
    assert browser == {
        "full": aggregate(group, policy, samples).model_dump(mode="json"),
        "strict": aggregate(group, policy, samples[1:]).model_dump(mode="json"),
    }
    assert protected_state() == baseline


def group_reweight_fixture():
    old = StockGroup.model_validate(
        {
            "group_id": "s217-fixed-weight",
            "version": 1,
            "name": "S217 fixed weights",
            "weighting_method": "fixed",
            "members": [
                {"instrument_id": "fixture:S217-A:equity", "exchange": "XNYS", "weight": "3"},
                {"instrument_id": "fixture:S217-B:equity", "exchange": "XNYS", "weight": "1"},
            ],
        }
    )
    a, b = old.members
    revised = old.model_copy(
        update={
            "version": 2,
            "members": (b.model_copy(update={"weight": "3"}), a.model_copy(update={"weight": "1"})),
        }
    )
    start = datetime(2026, 11, 27, 15, tzinfo=UTC)
    reference = start - timedelta(minutes=2)
    policy = GroupPolicy(
        as_of=start,
        reference_at=reference,
        session_id="2026-11-27",
        min_count=2,
        max_age_seconds=20,
    )
    graph = Graph.model_validate(
        {
            "workflow_id": "s217-original-group-pin",
            "workflow_version": 1,
            "name": "Original weighted Group v1",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "weighted",
                    "group_condition",
                    group_id=old.group_id,
                    group_version=1,
                    group_checksum=old.checksum(),
                    policy_checksum=policy.checksum(),
                    metric="GROUP_WEIGHTED_RETURN",
                    threshold="0",
                    freshness_seconds=20,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("weighted", "out")],
        }
    )
    # Prices follow instrument identity, not either editorial member order.
    prices = {a.instrument_id: "102", b.instrument_id: "98"}
    events = []
    for seq in (1, 2):
        at = start + timedelta(seconds=3 * (seq - 1))
        samples = []
        for key, member, age in (("a", a, 2), ("b", b, 1)):
            source = at - timedelta(seconds=age)
            assert in_regular_session(source, XNYS_VERSION)
            samples.append(
                PriceSample(
                    instrument_id=member.instrument_id,
                    observation_id=f"s217-{key}-current-{seq}",
                    baseline_id=f"s217-{key}-baseline",
                    price=prices[member.instrument_id],
                    baseline="100",
                    source_event_at=source,
                    available_at=source + timedelta(milliseconds=250),
                    baseline_at=reference,
                    baseline_available_at=reference + timedelta(milliseconds=200),
                    session_id=policy.session_id,
                    adjustment=policy.adjustment,
                    quality="fixture",
                )
            )
        assert all(in_regular_session(t, XNYS_VERSION) for t in (at, reference))
        frame = GroupFrame(
            group_id=old.group_id,
            version=1,
            policy=policy.model_copy(update={"as_of": at}),
            samples=samples,
        )
        events.append(Evaluation(event_id=f"s217-frame-{seq}", evaluation_at=at, groups=(frame,)))
    return old, revised, graph, events


def group_reweight_rows(app_dsn, dry_dsn):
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


def probe_group_reweight(app, app_dsn, dry_dsn, observed):
    target = ROOT + "/groups/s217-fixed-weight"
    routes = {("PUT", target): "save", ("POST", target + "/aggregate"): "preview"}

    async def wrapped(scope, receive, send):
        label = routes.get((scope.get("method"), scope.get("path")))
        if scope["type"] != "http" or not label:
            await app(scope, receive, send)
            return

        async def capture(message):
            if message["type"] == "http.response.start" and message["status"] == 200:
                observed.append((label + "-reply", group_reweight_rows(app_dsn, dry_dsn)))
            await send(message)

        observed.append((label + "-entry", group_reweight_rows(app_dsn, dry_dsn)))
        await app(scope, receive, capture)

    return wrapped


def assert_group_reweight_browser(web, app_dsn, dry_dsn, signed, observed):
    old, revised, graph, events = group_reweight_fixture()
    old_record = {"data": old.model_dump(mode="json"), "checksum": old.checksum()}
    new_record = {"data": revised.model_dump(mode="json"), "checksum": revised.checksum()}
    assert old_record["checksum"] != new_record["checksum"]
    graph_record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
    payload = {"graph": graph_record["data"], "groups": [old_record["data"]], "children": []}
    digest = canonical_sha256(payload)
    run_id = "s217-pinned-old-group"
    path = ROOT + "/dry-runs/" + run_id
    source = events[0].groups[0]
    body = {k: v for k, v in source.model_dump(mode="json").items() if k != "group_id"}

    def evaluate_old(owner, seq):
        reply = owner.post(path + "/evaluate", json=events[seq - 1].model_dump(mode="json"))
        assert reply.status_code == 200, reply.json()
        result = reply.json()
        samples = sorted(events[seq - 1].groups[0].samples, key=lambda s: s.instrument_id)
        refs = [id_ for sample in samples for id_ in (sample.observation_id, sample.baseline_id)]
        assert result["state"]["run_id"] == run_id and result["state"]["evaluation_seq"] == seq
        weighted = result["nodes"]["weighted"]
        assert (
            weighted["raw"],
            weighted["effective"],
            weighted["value"],
            weighted["input_refs"],
        ) == ("TRUE", "TRUE", "1", refs)
        assert result["nodes"]["out"]["effective"] == "TRUE"
        assert result["source_quality_ok"] and not result["state"]["stopped"]
        assert result["new_intents"] == result["refresh_requests"] == []
        return result

    with TestClient(create_app(), base_url=signed["origin"]) as owner:
        owner.cookies.set(SESSION_COOKIE, signed["sid"])
        owner.cookies.set(CSRF_COOKIE, signed["csrf"])
        owner.headers.update({"Origin": signed["origin"], "X-CSRF-Token": signed["csrf"]})
        seeded = owner.put(
            ROOT + "/groups/" + old.group_id,
            json={"expected_version": 0, "definition": old_record["data"]},
        )
        assert (seeded.status_code, seeded.json()) == (200, old_record)
        seeded = owner.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": 0, "definition": graph_record["data"]},
        )
        assert (seeded.status_code, seeded.json()) == (200, graph_record)
        started = owner.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "approval_hash": graph.approval_hash(),
            },
        )
        assert (started.status_code, started.json()) == (
            200,
            RunState(run_id=run_id).model_dump(mode="json"),
        )
        first = evaluate_old(owner, 1)
        before = group_reweight_rows(app_dsn, dry_dsn)
        with child_browser_progress(True):
            result = subprocess.run(
                ["node", "tests/strategy-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        **signed,
                        "groupReweightAcceptance": {
                            "oldRecord": old_record,
                            "newRecord": new_record,
                            "body": body,
                            "policyChecksum": source.policy.checksum(),
                        },
                    }
                ),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
                check=False,
            )
        assert result.returncode == 0, (result.stderr or "")[:3000]
        data = json.loads(result.stdout)
        assert data == {
            "historical": old_record,
            "saved": new_record,
            "first": aggregate(old, source.policy, source.samples).model_dump(mode="json"),
            "second": aggregate(revised, source.policy, source.samples).model_dump(mode="json"),
        }
        saved = group_reweight_rows(app_dsn, dry_dsn)
        assert observed == [
            ("preview-entry", before),
            ("preview-reply", before),
            ("save-entry", before),
            ("save-reply", saved),
            ("preview-entry", saved),
            ("preview-reply", saved),
        ]
        old_app, old_mode = before
        app, mode = saved
        assert mode == old_mode
        assert {k for k in app if app[k] != old_app[k]} == {"stock_groups", "stock_group_versions"}
        [head] = old_app["stock_groups"]
        assert (
            head["group_id"],
            head["latest_version"],
            head["owner_ref"],
            head["retired_at"],
        ) == (old.group_id, 1, OWNER, None)
        assert app["stock_groups"] == [{**head, "latest_version": 2}]
        v1, v2 = sorted(app["stock_group_versions"], key=lambda row: row["version"])
        assert old_app["stock_group_versions"] == [v1]
        for row, expected in ((v1, old_record), (v2, new_record)):
            assert row["created_at"]
            assert (row["group_id"], row["version"], row["checksum"], row["definition"]) == (
                old.group_id,
                expected["data"]["version"],
                expected["checksum"],
                expected["data"],
            )
        assert app["group_references"] == [
            {
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "group_id": old.group_id,
                "group_version": 1,
            }
        ]
        [pin] = app["run_imports"]
        assert (pin["run_id"], pin["status"], pin["payload_hash"], pin["payload"]) == (
            run_id,
            "imported",
            digest,
            payload,
        )
        [existing] = mode["runs"]
        assert (existing["evaluation_seq"], existing["state"], existing["definition"]) == (
            1,
            first["state"],
            payload,
        )
        assert len(mode["evaluations"]) == 1 and len(mode["observation_refs"]) == 4
        assert not any(mode[k] for k in mode.keys() - {"runs", "evaluations", "observation_refs"})

        # A new original on the earlier run is a separate authorized public operation.
        second = evaluate_old(owner, 2)
        final_app, final_mode = group_reweight_rows(app_dsn, dry_dsn)
        assert final_app == app
        assert {k for k in mode if final_mode[k] != mode[k]} == {
            "runs",
            "evaluations",
            "observation_refs",
        }
        assert final_mode["runs"] == [{**existing, "evaluation_seq": 2, "state": second["state"]}]
        first_row, second_row = sorted(
            final_mode["evaluations"], key=lambda row: row["evaluation_seq"]
        )
        assert mode["evaluations"] == [first_row]
        expected_refs = {}
        baseline_fields = {"baseline", "baseline_id", "baseline_at", "baseline_available_at"}
        prior = RunState(run_id=run_id)
        for ordinal, (event, original, row) in enumerate(
            zip(events, (first, second), (first_row, second_row), strict=True), 1
        ):
            raw = event.model_dump(mode="json")
            assert (row["run_id"], row["event_id"], row["evaluation_seq"], row["input_hash"]) == (
                run_id,
                event.event_id,
                ordinal,
                canonical_sha256(raw),
            )
            assert row["input"] == raw and row["result"] == original and row["committed_at"]
            rebuilt = evaluate(graph, prior, event, {(old.group_id, 1): old})
            assert rebuilt.model_dump(mode="json") == original
            prior = RunState.model_validate(original["state"])
            for sample in raw["groups"][0]["samples"]:
                current = {k: v for k, v in sample.items() if k not in baseline_fields}
                basis = {
                    k: v
                    for k, v in sample.items()
                    if k in baseline_fields | {"instrument_id", "adjustment"}
                }
                expected_refs[sample["observation_id"]] = canonical_sha256(current)
                expected_refs[sample["baseline_id"]] = canonical_sha256(basis)
        assert len(expected_refs) == 6
        assert {
            (r["run_id"], r["observation_id"]): r["content_hash"]
            for r in final_mode["observation_refs"]
        } == {(run_id, id_): hash_ for id_, hash_ in expected_refs.items()}
        assert all(row in final_mode["observation_refs"] for row in mode["observation_refs"])
        replay = owner.post(path + "/evaluate", json=events[0].model_dump(mode="json"))
        assert (replay.status_code, replay.json()) == (200, first)
        latest = owner.get(path + "/detail")
        assert latest.status_code == 200
        assert latest.json()["definition"] == graph_record and latest.json()["latest"] == second
        assert latest.json()["clock"]["status"] == "manual"
        history = owner.get(path + "/evaluations")
        assert (history.status_code, history.json()) == (
            200,
            {"data": [first, second], "next_cursor": None},
        )
        assert group_reweight_rows(app_dsn, dry_dsn) == (final_app, final_mode)


def mixed_ready_child_definitions():
    definition = mixed_definitions()[0]
    policy = GroupPolicy(
        as_of=NOW,
        reference_at=REFERENCE,
        session_id="2026-11-25",
        max_age_seconds=10,
        max_skew_seconds=5,
    )
    template = {
        **child_graph().model_dump(mode="json"),
        "risk": {},
        "reset_policy": {"calendar_version": XNYS_VERSION},
    }
    child = Graph.model_validate(
        {
            **template,
            "workflow_id": "s177-committed-scalar-child",
            "name": "Committed crossing child",
            "nodes": [
                node(
                    "cross-source",
                    "indicator",
                    series_id="UST_10Y",
                    unit="percent",
                    threshold="4",
                    trigger="cross_up",
                ),
                node("child-out", "condition_result"),
            ],
            "edges": [edge("cross-source", "child-out")],
        }
    )
    parent = Graph.model_validate(
        {
            **template,
            "workflow_id": "s177-committed-ready-parent",
            "name": "Committed healthy child comparison",
            "nodes": [
                node(
                    "group",
                    "group_condition",
                    group_id=definition.group_id,
                    group_version=1,
                    group_checksum=definition.checksum(),
                    policy_checksum=policy.checksum(),
                    metric="GROUP_AVG_RETURN",
                    threshold="1",
                ),
                node(
                    "nested",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                ),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("group", "both"), edge("nested", "both"), edge("both", "out")],
        }
    )
    return parent, child, definition, policy


def assert_mixed_ready_child_browser(monkeypatch, web, app, dry, admin, writer, reader, signed):
    parent, child, definition, policy = mixed_ready_child_definitions()
    member = definition.members[0].instrument_id
    body = MixedPreviewInput(
        policies=(PinnedPolicy(group_id=definition.group_id, version=1, policy=policy),)
    )
    run_id = "s177-committed-ready-child"
    with psycopg.connect(app) as conn:
        auth = conn.execute(
            "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s", (OWNER,)
        ).fetchone()[0]
        for item in (definition, child, parent):
            store.save_definition(conn, OWNER, item, 0)
        payload = store.reserve_run(
            conn, OWNER, run_id, parent.workflow_id, 1, parent.approval_hash()
        )
    with psycopg.connect(dry) as conn:
        store.import_run(conn, OWNER, run_id, payload)
    with psycopg.connect(app) as conn:
        store.acknowledge_run(conn, OWNER, run_id, payload)
        digest = store.check_import(conn, OWNER, run_id)
    with psycopg.connect(admin, dbname="autoaxe_market") as conn:
        for source in (SOURCE, "yfinance"):
            # The existing internal scalar-use gate is on this disposable DB only.
            set_permission(
                conn,
                source,
                approved=True,
                evidence="disposable-mixed-ready-child",
                fetch=True,
                storage=True,
                trading=source == "yfinance",
            )

    simulated = NOW
    actual_snapshot = ingress.market_snapshot

    def fixture_snapshot(conn):
        actual_snapshot(conn)  # Preserve the real read role, isolation and deadlines.
        return simulated

    def write(item):
        with psycopg.connect(writer) as conn:
            obs, revision, added = ingest(conn, item)
            assert added
            saved = conn.execute(
                "SELECT series_version,revision FROM market.observations WHERE observation_id=%s",
                (obs,),
            ).fetchone()
            assert saved is not None and saved[1] == revision == 1
            version = saved[0]
            conn.execute(
                "INSERT INTO ops.collector_health(series_id,status,reason,checked_at) "
                "VALUES (%s,'healthy','fixture',%s) ON CONFLICT(series_id) "
                "DO UPDATE SET status='healthy',checked_at=excluded.checked_at",
                (item.series_id, simulated),
            )
        committed_at = item.available_at + timedelta(milliseconds=1)
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            assert (
                conn.execute(
                    "UPDATE market.observations SET ingested_at=%s WHERE observation_id=%s",
                    (committed_at, obs),
                ).rowcount
                == 1
            )
            if item.series_id == "UST_10Y":
                assert (
                    conn.execute(
                        "UPDATE ops.outbox SET envelope=jsonb_set("
                        "envelope,'{committed_at}',to_jsonb(%s::text)) "
                        "WHERE aggregate_id=%s AND envelope->'payload'->>'observation_id'=%s",
                        (committed_at.isoformat(), item.series_id, obs),
                    ).rowcount
                    == 1
                )
        return item, obs, version, revision, committed_at

    def frames():
        with psycopg.connect(dry) as conn:
            return conn.execute(
                "SELECT ordinal,request_id,auth_version,as_of,frame,frame_hash,result_hash "
                "FROM workflow.committed_mixed_history WHERE run_id=%s ORDER BY ordinal",
                (run_id,),
            ).fetchall()

    relations = {
        "autoaxe_app": (
            "identity.user_grants",
            "control.workflows",
            "control.workflow_versions",
            "control.workflow_references",
            "control.group_references",
            "control.stock_groups",
            "control.stock_group_versions",
            "control.run_imports",
        ),
        "autoaxe_dry_run": (
            "workflow.runs",
            "workflow.committed_mixed_history",
            "workflow.committed_mixed_anchors",
            "workflow.committed_mixed_workers",
            "workflow.committed_mixed_polls",
            "workflow.committed_mixed_refresh",
            "workflow.committed_mixed_action_attempts",
            "workflow.evaluations",
            "workflow.intents",
            "workflow.stop_audit",
        ),
        "autoaxe_market": (
            "catalog.source_registry",
            "catalog.permission_versions",
            "market.series_versions",
            "market.source_events",
            "market.observations",
            "market.latest_observations",
            "ops.collector_health",
            "ops.outbox",
            "ops.jobs",
            "ops.workflow_refresh_admissions",
        ),
    }

    def protected_state():
        result = {}
        for database, names in relations.items():
            with psycopg.connect(admin, dbname=database) as conn:
                for name in names:
                    result[name] = conn.execute(
                        sql.SQL(
                            "SELECT to_jsonb(r) FROM {} AS r ORDER BY to_jsonb(r)::text"
                        ).format(sql.Identifier(*name.split(".")))
                    ).fetchall()
        return result

    def exact_ref(ref, saved):
        candidate, oid, version, revision, ingested_at = saved
        assert (ref.observation_id, ref.series_id, ref.series_version, ref.revision) == (
            oid,
            candidate.series_id,
            version,
            revision,
        )
        assert (ref.source_event_at, ref.available_at, ref.ingested_at) == (
            candidate.source_event_at,
            candidate.available_at,
            ingested_at,
        )
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            assert conn.execute(
                "SELECT value::text,quality,permission_version,mapping_version "
                "FROM market.observations "
                "WHERE observation_id=%s",
                (oid,),
            ).fetchone() == (candidate.value, "valid", ref.permission_version, ref.mapping_version)
            if candidate.series_id == "UST_10Y":
                [event] = conn.execute(
                    "SELECT event_id::text,envelope FROM market.workflow_observation_events "
                    "WHERE series_id=%s AND series_version=%s",
                    (candidate.series_id, version),
                ).fetchall()
                assert (ref.event_id, ref.envelope_hash) == (
                    event[0],
                    canonical_sha256(
                        ingress.ObservationEvent.model_validate(event[1]).model_dump(mode="json")
                    ),
                )
                assert conn.execute(
                    "SELECT payload_hash FROM market.source_events WHERE observation_id=%s",
                    (oid,),
                ).fetchone() == (ref.payload_hash,)

    baseline = write(price("NVDA", "100", REFERENCE - timedelta(seconds=2)))
    evidence = []
    audits = []
    receipts = []
    with monkeypatch.context() as clock:
        clock.setattr(ingress, "market_snapshot", fixture_snapshot)
        for index, (scalar_value, market_price) in enumerate((("4.2", "102"), ("3.8", "103")), 1):
            simulated = NOW + timedelta(seconds=index - 1)
            at = simulated - timedelta(milliseconds=100)
            scalar = write(Candidate("UST_10Y", f"s177-original-{index}", scalar_value, at, at, at))
            current = write(price("NVDA", market_price, at))
            request_id = f"s177-mixed-ready-{index}"
            with psycopg.connect(dry) as mode, psycopg.connect(reader) as market:
                appended = mixed_sequence.replay(
                    mode, market, OWNER, run_id, digest, auth, request_id, body=body
                )
                assert appended and appended.ordinal == index and appended.reason == "ready"
                assert appended.source_quality_ok and not appended.action_decisions
            history = frames()
            assert len(history) == index and history[:-1] == receipts
            receipts = history
            evidence.append((scalar, current))

        for index, (row, originals, truth) in enumerate(
            zip(receipts, evidence, (Truth.UNKNOWN, Truth.FALSE), strict=True), 1
        ):
            scalar, current = originals
            ordinal, request_id, authority_version, as_of, raw, frame_hash, result_hash = row
            frame = mixed_sequence.Frame.model_validate(raw)
            assert (frame.run_id, frame.request_id, frame.ordinal, frame.approval_hash) == (
                run_id,
                request_id,
                index,
                parent.approval_hash(),
            )
            assert (ordinal, authority_version, as_of) == (
                index,
                auth,
                NOW + timedelta(seconds=index - 1),
            )
            assert as_of == frame.as_of and frame_hash == canonical_sha256(
                frame.model_dump(mode="json")
            )
            assert frame.reason == "ready" and not frame.discontinuity
            assert set(frame.scalars) == {"UST_10Y"} and len(frame.groups) == 1
            exact_ref(frame.scalars["UST_10Y"], scalar)
            [group_frame] = frame.groups
            assert group_frame.group_checksum == definition.checksum()
            assert group_frame.policy.checksum() == policy.checksum()
            assert set(group_frame.pairs) == {member}
            pair = group_frame.pairs[member]
            exact_ref(pair.baseline, baseline)
            exact_ref(pair.current, current)
            with psycopg.connect(dry) as mode, psycopg.connect(reader) as market:
                imported, fixture = store._run(mode, OWNER, run_id, digest)
                assert imported == payload and imported.children == (child,)
                assert fixture.evaluation_seq == 0 and not fixture.stopped
                audit = mixed_sequence.replay(
                    mode,
                    market,
                    OWNER,
                    run_id,
                    digest,
                    auth,
                    request_id,
                    include_condition_counts=True,
                )
                assert audit is not None
            assert (audit.frame_hash, audit.result_hash, audit.as_of) == (
                frame_hash,
                result_hash,
                as_of,
            )
            assert (
                audit.source_quality_ok
                and not audit.execution_allowed
                and not audit.action_decisions
            )
            root, invocation = audit.paths
            assert (root.path, root.approval_hash) == ((), parent.approval_hash())
            assert (
                invocation.path,
                invocation.workflow_id,
                invocation.workflow_version,
                invocation.approval_hash,
            ) == (
                ("nested",),
                child.workflow_id,
                1,
                child.approval_hash(),
            )
            source = invocation.nodes["cross-source"]
            terminal = invocation.nodes["child-out"]
            caller = audit.nodes["nested"]
            assert source.reason == "evaluated" and terminal.reason == "condition_result"
            assert caller.reason == "child:condition_result"
            for result in (source, terminal, caller, audit.nodes["out"]):
                assert result.raw == result.effective == truth and result.value is None
            assert all(result.input_refs == (scalar[1],) for result in (source, terminal, caller))
            assert set(audit.nodes["out"].input_refs) == {scalar[1], baseline[1], current[1]}
            assert audit.nodes["group"].effective == Truth.TRUE
            assert set(audit.nodes["group"].input_refs) == {baseline[1], current[1]}
            assert len(invocation.edges) == 1 and invocation.edges[0].status == "evaluated"
            audits.append(audit.model_dump(mode="json"))

        assert evidence[1][0][2] == evidence[0][0][2] + 1
        assert evidence[1][0][1] != evidence[0][0][1]
        before = protected_state()
        assert len(before) == 28
        assert not any(
            rows
            for name, rows in before.items()
            if name.startswith("workflow.")
            and name not in {"workflow.runs", "workflow.committed_mixed_history"}
        )
        with child_browser_progress(True):
            result = subprocess.run(
                ["node", "tests/strategy-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        **signed,
                        "mixedReadyChildAcceptance": {
                            "parent": {
                                "data": parent.model_dump(mode="json"),
                                "approval_hash": parent.approval_hash(),
                            },
                            "child": {
                                "workflow_id": child.workflow_id,
                                "approval_hash": child.approval_hash(),
                            },
                            "proofs": audits,
                        },
                    }
                ),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=45,
                check=False,
            )
        assert result.returncode == 0, (result.stderr or "")[:3000]
        assert json.loads(result.stdout) == {
            "result": "Real committed Mixed history distinguishes healthy child UNKNOWN and FALSE"
        }
        assert protected_state() == before and frames() == receipts


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
@pytest.mark.parametrize(
    "scenario",
    [
        "existing",
        "stateful-editor",
        "absolute-expiry-editor",
        "delayed-manual-evaluation",
        "delayed-manual-refresh-reply",
        "delayed-manual-stop-reply",
        "delayed-manual-start-reply",
        "typed-workflow-roundtrip",
        "delayed-canonical-save",
        "current-canonical-save",
        "delayed-manual-history",
        "current-manual-history",
        "delayed-clock-enrollment",
        "current-clock-enrollment",
        "delayed-inbox-reply",
        "delayed-inbox-refresh-reply",
        "group-quantitative",
        "group-reweight",
        "committed-intraday-revision",
        "committed-intraday-permission",
        "committed-mixed-ready-child",
    ],
)
def test_real_browser_https_roundtrip(monkeypatch, tmp_path, scenario):
    root = Path(__file__).resolve().parents[3]
    web = root / "apps/web"
    dist = web / "dist"
    assert (dist / "index.html").is_file(), "run pnpm build first"
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, root / "apps/backend/alembic.ini")

        def dsn(db, role="runtime"):
            user = db + "_" + role
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app_dsn = dsn("autoaxe_app")
        dry_dsn = dsn("autoaxe_dry_run")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app_dsn)
        monkeypatch.setenv("AUTOAXE_DRY_RUN_RUNTIME_DSN", dry_dsn)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", dsn("autoaxe_market", "read"))
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES.replace("]", ',"indicators:read"]')),
            )
        with psycopg.connect(app_dsn) as conn:
            sid, csrf = create_session(conn, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
        observed_inbox = []
        observed_manual_refresh = []
        observed_manual_stop = []
        observed_manual_clock = []
        observed_manual_start = []
        observed_typed_roundtrip = []
        observed_manual_save = []
        observed_manual_history = []
        observed_group_reweight = []
        manual_history = scenario in {"delayed-manual-history", "current-manual-history"}
        manual_save = scenario in {"delayed-canonical-save", "current-canonical-save"}
        typed_roundtrip = scenario == "typed-workflow-roundtrip"
        manual_start = scenario == "delayed-manual-start-reply"
        manual_clock = scenario in {"delayed-clock-enrollment", "current-clock-enrollment"}
        manual_stop = scenario == "delayed-manual-stop-reply"
        manual_refresh = scenario == "delayed-manual-refresh-reply"
        refresh_reply = scenario == "delayed-inbox-refresh-reply"
        inbox_reply = refresh_reply or scenario == "delayed-inbox-reply"
        wrap_app = (
            (
                lambda app: probe_inbox_post_commit(
                    app, dry_dsn, observed_inbox, refresh=refresh_reply
                )
            )
            if inbox_reply
            else None
        )
        if manual_refresh:

            def wrap_app(app):
                return probe_manual_refresh_reply(app, dry_dsn, observed_manual_refresh)

        if manual_stop:

            def wrap_app(app):
                return probe_manual_stop_reply(app, dry_dsn, observed_manual_stop)

        if manual_clock:

            def wrap_app(app):
                return probe_manual_clock_enrollment(app, dry_dsn, observed_manual_clock)

        if manual_start:

            def wrap_app(app):
                return probe_manual_start_reply(app, app_dsn, dry_dsn, observed_manual_start)

        if typed_roundtrip:

            def wrap_app(app):
                return probe_typed_roundtrip_save(app, app_dsn, dry_dsn, observed_typed_roundtrip)

        if manual_save:

            def wrap_app(app):
                return probe_manual_save_reply(app, app_dsn, dry_dsn, observed_manual_save)

        if manual_history:

            def wrap_app(app):
                return probe_manual_history_reply(app, app_dsn, dry_dsn, observed_manual_history)

        if scenario == "group-reweight":

            def wrap_app(app):
                return probe_group_reweight(app, app_dsn, dry_dsn, observed_group_reweight)

        with fixture_https(monkeypatch, tmp_path, dist, wrap_app=wrap_app) as (origin, spki):
            worker = None
            capture_worker = None
            try:
                if scenario in {"committed-intraday-revision", "committed-intraday-permission"}:
                    assert_intraday_revision_group_browser(
                        monkeypatch,
                        tmp_path,
                        web,
                        app_dsn,
                        dry_dsn,
                        admin,
                        dsn("autoaxe_market"),
                        dsn("autoaxe_market", "read"),
                        {"origin": origin, "spki": spki, "sid": sid, "csrf": csrf},
                        revoke_permission=scenario == "committed-intraday-permission",
                    )
                    return
                if scenario == "committed-mixed-ready-child":
                    assert_mixed_ready_child_browser(
                        monkeypatch,
                        web,
                        app_dsn,
                        dry_dsn,
                        admin,
                        dsn("autoaxe_market"),
                        dsn("autoaxe_market", "read"),
                        {"origin": origin, "spki": spki, "sid": sid, "csrf": csrf},
                    )
                    return
                if scenario == "group-reweight":
                    assert_group_reweight_browser(
                        web,
                        app_dsn,
                        dry_dsn,
                        {"origin": origin, "spki": spki, "sid": sid, "csrf": csrf},
                        observed_group_reweight,
                    )
                    return
                if scenario == "group-quantitative":
                    assert_quantitative_group_browser(
                        web,
                        app_dsn,
                        dry_dsn,
                        {"origin": origin, "spki": spki, "sid": sid, "csrf": csrf},
                    )
                    return

                if manual_history:
                    graphs = tuple(
                        Graph.model_validate(
                            {
                                **child_graph().model_dump(mode="json"),
                                "workflow_id": f"s213-history-{key}",
                                "name": f"S213 ordinary history {key.upper()}",
                                "reset_policy": {"calendar_version": XNYS_VERSION},
                            }
                        )
                        for key in ("a", "b")
                    )
                    run_id = "s213-ordinary-history"
                    with TestClient(create_app(), base_url=origin) as seed:
                        seed.cookies.set(SESSION_COOKIE, sid)
                        seed.cookies.set(CSRF_COOKIE, csrf)
                        seed.headers.update({"Origin": origin, "X-CSRF-Token": csrf})
                        events, originals = seed_manual_history(seed, graphs, run_id)
                    before = typed_roundtrip_rows(app_dsn, dry_dsn)
                    switch = scenario == "delayed-manual-history"
                    payload = {
                        key: {"data": g.model_dump(mode="json"), "approval_hash": g.approval_hash()}
                        for key, g in zip(("pinned", "other"), graphs, strict=True)
                    }
                    with child_browser_progress(True):
                        result = subprocess.run(
                            ["node", "tests/strategy-real.mjs"],
                            cwd=web,
                            input=json.dumps(
                                {
                                    "origin": origin,
                                    "sid": sid,
                                    "csrf": csrf,
                                    "spki": spki,
                                    "manualHistoryReplyAcceptance": {
                                        **payload,
                                        "runId": run_id,
                                        "originals": originals,
                                        "switchEditor": switch,
                                    },
                                }
                            ),
                            capture_output=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=90,
                            check=False,
                        )
                    assert result.returncode == 0, (result.stderr or "")[:3000]
                    assert_manual_history_reply_ledger(
                        app_dsn,
                        dry_dsn,
                        graphs,
                        run_id,
                        events,
                        originals,
                        before,
                        json.loads(result.stdout),
                        observed_manual_history,
                        switch=switch,
                    )
                    return

                if manual_save:
                    graphs = manual_save_graphs()
                    with psycopg.connect(app_dsn) as conn:
                        for graph in graphs:
                            assert {n.node_type for n in graph.nodes} == {
                                "indicator",
                                "condition_result",
                            }
                            store.save_definition(conn, OWNER, graph, 0)
                    before = typed_roundtrip_rows(app_dsn, dry_dsn)
                    switch = scenario == "delayed-canonical-save"
                    payload = {
                        key: {"data": g.model_dump(mode="json"), "approval_hash": g.approval_hash()}
                        for key, g in zip(("pinned", "other"), graphs, strict=True)
                    }
                    with child_browser_progress(True):
                        result = subprocess.run(
                            ["node", "tests/strategy-real.mjs"],
                            cwd=web,
                            input=json.dumps(
                                {
                                    "origin": origin,
                                    "sid": sid,
                                    "csrf": csrf,
                                    "spki": spki,
                                    "manualSaveReplyAcceptance": {
                                        **payload,
                                        "switchEditor": switch,
                                    },
                                }
                            ),
                            capture_output=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=90,
                            check=False,
                        )
                    assert result.returncode == 0, (result.stderr or "")[:3000]
                    assert_manual_save_reply_ledger(
                        app_dsn,
                        dry_dsn,
                        graphs,
                        before,
                        json.loads(result.stdout),
                        observed_manual_save,
                        switch=switch,
                    )
                    return

                if typed_roundtrip:
                    graphs = typed_roundtrip_graphs()
                    with psycopg.connect(app_dsn) as conn:
                        for graph in graphs:
                            store.save_definition(conn, OWNER, graph, graph.workflow_version - 1)
                    before = typed_roundtrip_rows(app_dsn, dry_dsn)
                    payload = {
                        key: {"data": g.model_dump(mode="json"), "approval_hash": g.approval_hash()}
                        for key, g in zip(
                            ("child", "latestChild", "oldParent", "source"), graphs, strict=True
                        )
                    }
                    with child_browser_progress(True):
                        result = subprocess.run(
                            ["node", "tests/strategy-real.mjs"],
                            cwd=web,
                            input=json.dumps(
                                {
                                    "origin": origin,
                                    "sid": sid,
                                    "csrf": csrf,
                                    "spki": spki,
                                    "typedWorkflowRoundtripAcceptance": payload,
                                }
                            ),
                            capture_output=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=90,
                            check=False,
                        )
                    assert result.returncode == 0, (result.stderr or "")[:3000]
                    assert_typed_roundtrip_ledger(
                        app_dsn,
                        dry_dsn,
                        graphs,
                        before,
                        json.loads(result.stdout),
                        observed_typed_roundtrip,
                    )
                    return

                if manual_start:
                    graphs = tuple(
                        child_graph().model_copy(
                            update={
                                "workflow_id": f"s208-start-{key}",
                                "name": f"Manual Start {key.upper()}",
                            }
                        )
                        for key in ("a", "b")
                    )
                    with psycopg.connect(app_dsn) as conn:
                        for graph in graphs:
                            assert {n.node_type for n in graph.nodes} == {
                                "indicator",
                                "condition_result",
                            }
                            store.save_definition(conn, OWNER, graph, 0)
                    before_app = manual_start_reply_app_rows(app_dsn)
                    before_mode = manual_refresh_reply_rows(dry_dsn)
                    payload = {
                        key: {"data": g.model_dump(mode="json"), "approval_hash": g.approval_hash()}
                        for key, g in zip(("pinned", "other"), graphs, strict=True)
                    }
                    with child_browser_progress(True):
                        result = subprocess.run(
                            ["node", "tests/strategy-real.mjs"],
                            cwd=web,
                            input=json.dumps(
                                {
                                    "origin": origin,
                                    "sid": sid,
                                    "csrf": csrf,
                                    "spki": spki,
                                    "manualStartReplyAcceptance": payload,
                                }
                            ),
                            capture_output=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=90,
                            check=False,
                        )
                    assert result.returncode == 0, (result.stderr or "")[:3000]
                    assert_manual_start_reply_ledger(
                        app_dsn,
                        dry_dsn,
                        graphs,
                        before_app,
                        before_mode,
                        json.loads(result.stdout),
                        observed_manual_start,
                    )
                    return

                if manual_clock:
                    graphs = tuple(
                        Graph.model_validate(
                            {
                                **child_graph().model_dump(mode="json"),
                                "workflow_id": f"s207-clock-{key}",
                                "name": f"Manual Clock {key.upper()}",
                                "reset_policy": {"calendar_version": XNYS_VERSION},
                            }
                        )
                        for key in ("a", "b")
                    )
                    with psycopg.connect(app_dsn) as conn:
                        for graph in graphs:
                            assert {n.node_type for n in graph.nodes} == {
                                "indicator",
                                "condition_result",
                            }
                            store.save_definition(conn, OWNER, graph, 0)
                    switch = scenario == "delayed-clock-enrollment"
                    payload = {
                        key: {"data": g.model_dump(mode="json"), "approval_hash": g.approval_hash()}
                        for key, g in zip(("pinned", "other"), graphs, strict=True)
                    }
                    with child_browser_progress(True):
                        result = subprocess.run(
                            ["node", "tests/strategy-real.mjs"],
                            cwd=web,
                            input=json.dumps(
                                {
                                    "origin": origin,
                                    "sid": sid,
                                    "csrf": csrf,
                                    "spki": spki,
                                    "manualClockEnrollmentAcceptance": {
                                        **payload,
                                        "switchEditor": switch,
                                    },
                                }
                            ),
                            capture_output=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=90,
                            check=False,
                        )
                    assert result.returncode == 0, (result.stderr or "")[:3000]
                    assert_manual_clock_enrollment_ledger(
                        app_dsn,
                        dry_dsn,
                        graphs,
                        json.loads(result.stdout),
                        observed_manual_clock,
                        switch=switch,
                    )
                    return

                if manual_stop:
                    graphs = tuple(
                        child_graph().model_copy(
                            update={
                                "workflow_id": f"s206-stop-{key}",
                                "name": f"Manual Stop {key.upper()}",
                            }
                        )
                        for key in ("a", "b")
                    )
                    sample = inbox_fixture_event(0)
                    seed = sample.model_copy(
                        update={
                            "event_id": "s206-before-stop",
                            "observations": tuple(
                                source
                                for source in sample.observations
                                if source.series_id == "signal"
                            ),
                        }
                    )
                    assert len(seed.observations) == 1
                    with psycopg.connect(app_dsn) as conn:
                        for graph in graphs:
                            assert {n.node_type for n in graph.nodes} == {
                                "indicator",
                                "condition_result",
                            }
                            store.save_definition(conn, OWNER, graph, 0)
                    payload = {
                        key: {"data": g.model_dump(mode="json"), "approval_hash": g.approval_hash()}
                        for key, g in zip(("pinned", "other"), graphs, strict=True)
                    }
                    with child_browser_progress(True):
                        result = subprocess.run(
                            ["node", "tests/strategy-real.mjs"],
                            cwd=web,
                            input=json.dumps(
                                {
                                    "origin": origin,
                                    "sid": sid,
                                    "csrf": csrf,
                                    "spki": spki,
                                    "manualStopReplyAcceptance": {
                                        **payload,
                                        "seed": seed.model_dump(mode="json"),
                                    },
                                }
                            ),
                            capture_output=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=90,
                            check=False,
                        )
                    assert result.returncode == 0, (result.stderr or "")[:3000]
                    assert_manual_stop_reply_ledger(
                        app_dsn,
                        dry_dsn,
                        graphs,
                        seed,
                        json.loads(result.stdout),
                        observed_manual_stop,
                    )
                    return

                if manual_refresh:
                    pinned = Graph.model_validate(
                        {
                            **graph_data(),
                            "workflow_id": "s202-refresh-a",
                            "name": "Manual Refresh A",
                        }
                    )
                    other = child_graph().model_copy(
                        update={"workflow_id": "s202-refresh-b", "name": "Manual Refresh B"}
                    )
                    seed, low = inbox_fixture_event(0), inbox_fixture_event(1, signal="0")
                    first = evaluate(pinned, RunState(run_id="s202-safety-preview"), seed)
                    [request] = first.refresh_requests
                    assert not first.new_intents
                    preview = evaluate(
                        pinned,
                        first.state,
                        Evaluation.model_validate(
                            {
                                **low.model_dump(mode="json"),
                                "refresh": {
                                    "generation": request.generation,
                                    "status": "completed",
                                },
                            }
                        ),
                    )
                    assert preview.source_quality_ok and not preview.state.stopped
                    assert not preview.new_intents and not preview.state.emitted
                    assert (
                        preview.nodes["c"].effective
                        == preview.nodes["stop"].effective
                        == Truth.FALSE
                    )
                    with psycopg.connect(app_dsn) as conn:
                        for graph in (pinned, other):
                            store.save_definition(conn, OWNER, graph, 0)
                    payload = {
                        key: {"data": g.model_dump(mode="json"), "approval_hash": g.approval_hash()}
                        for key, g in (("pinned", pinned), ("other", other))
                    }
                    with child_browser_progress(True):
                        result = subprocess.run(
                            ["node", "tests/strategy-real.mjs"],
                            cwd=web,
                            input=json.dumps(
                                {
                                    "origin": origin,
                                    "sid": sid,
                                    "csrf": csrf,
                                    "spki": spki,
                                    "manualRefreshReplyAcceptance": {
                                        **payload,
                                        "seed": seed.model_dump(mode="json"),
                                        "low": low.model_dump(mode="json"),
                                    },
                                }
                            ),
                            capture_output=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=90,
                            check=False,
                        )
                    assert result.returncode == 0, (result.stderr or "")[:3000]
                    assert_manual_refresh_reply_ledger(
                        app_dsn,
                        dry_dsn,
                        (pinned, other),
                        seed,
                        low,
                        json.loads(result.stdout),
                        observed_manual_refresh,
                    )
                    return
                if inbox_reply:
                    case = "s201-refresh" if refresh_reply else "s196-inbox"
                    graphs = tuple(
                        Graph.model_validate(
                            {
                                **(
                                    graph_data()
                                    if refresh_reply and key == "a"
                                    else child_graph().model_dump(mode="json")
                                ),
                                "workflow_id": f"{case}-{key}",
                                "name": f"Inbox reply fixture {key.upper()}",
                            }
                        )
                        for key in ("a", "b")
                    )
                    with psycopg.connect(app_dsn) as conn:
                        for index, graph in enumerate(graphs):
                            assert sum(n.node_type == "intent" for n in graph.nodes) == int(
                                refresh_reply and index == 0
                            )
                            store.save_definition(conn, OWNER, graph, 0)
                    refresh = (
                        {
                            "seed": inbox_fixture_event(0).model_dump(mode="json"),
                            "completion": inbox_fixture_event(1).model_dump(mode="json"),
                        }
                        if refresh_reply
                        else None
                    )
                    pinned, other = (
                        {"data": g.model_dump(mode="json"), "approval_hash": g.approval_hash()}
                        for g in graphs
                    )
                    with child_browser_progress(True):
                        result = subprocess.run(
                            ["node", "tests/strategy-real.mjs"],
                            cwd=web,
                            input=json.dumps(
                                {
                                    "origin": origin,
                                    "sid": sid,
                                    "csrf": csrf,
                                    "spki": spki,
                                    "inboxReplyAcceptance": {
                                        "pinned": pinned,
                                        "other": other,
                                        "refresh": refresh,
                                    },
                                }
                            ),
                            capture_output=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=90,
                            check=False,
                        )
                    assert result.returncode == 0, (result.stderr or "")[:3000]
                    assert_inbox_reply_ledger(
                        app_dsn,
                        dry_dsn,
                        graphs,
                        json.loads(result.stdout),
                        observed_inbox,
                        refresh=refresh,
                    )
                    return
                if scenario == "delayed-manual-evaluation":
                    graphs = tuple(
                        Graph.model_validate(
                            {
                                **child_graph().model_dump(mode="json"),
                                "workflow_id": f"s165-evaluation-{key}",
                                "name": f"Manual evaluation reply fixture {key.upper()}",
                            }
                        )
                        for key in ("a", "b")
                    )
                    with psycopg.connect(app_dsn) as conn:
                        for graph in graphs:
                            assert all(n.node_type != "intent" for n in graph.nodes)
                            store.save_definition(conn, OWNER, graph, 0)
                    pinned, other = (
                        {"data": g.model_dump(mode="json"), "approval_hash": g.approval_hash()}
                        for g in graphs
                    )
                    with child_browser_progress(True):
                        result = subprocess.run(
                            ["node", "tests/strategy-real.mjs"],
                            cwd=web,
                            env={**os.environ, "NODE_EXTRA_CA_CERTS": str(tmp_path / "cert.pem")},
                            input=json.dumps(
                                {
                                    "origin": origin,
                                    "sid": sid,
                                    "csrf": csrf,
                                    "spki": spki,
                                    "manualEvaluationReplyAcceptance": {
                                        "pinned": pinned,
                                        "other": other,
                                    },
                                }
                            ),
                            capture_output=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=90,
                            check=False,
                        )
                    assert result.returncode == 0, (result.stderr or "")[:3000]
                    assert_manual_evaluation_reply_ledger(
                        app_dsn, dry_dsn, graphs, json.loads(result.stdout)
                    )
                    return
                if scenario != "existing":
                    absolute = scenario == "absolute-expiry-editor"
                    editor_case = "absoluteExpiryEditor" if absolute else "statefulEditor"
                    result = subprocess.run(
                        ["node", "tests/strategy-real.mjs"],
                        cwd=web,
                        input=json.dumps(
                            {
                                "origin": origin,
                                "sid": sid,
                                "csrf": csrf,
                                "spki": spki,
                                editor_case: True,
                            }
                        ),
                        capture_output=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=90,
                        check=False,
                    )
                    assert result.returncode == 0, (result.stderr or "")[:3000]
                    if absolute:
                        assert_absolute_expiry_browser_ledger(
                            app_dsn, dry_dsn, json.loads(result.stdout)
                        )
                        return
                    assert "Session95 stateful editor HTTPS/PG roundtrip passed" in result.stdout
                    with psycopg.connect(app_dsn) as conn:
                        assert conn.execute(
                            "SELECT count(*) FROM control.workflows"
                        ).fetchone() == (1,)
                    with psycopg.connect(dry_dsn) as conn:
                        assert conn.execute(
                            "SELECT count(*) FROM workflow.runs WHERE stopped"
                        ).fetchone() == (1,)
                        assert conn.execute(
                            "SELECT count(*) FROM workflow.evaluations"
                        ).fetchone() == (7,)
                        assert conn.execute("SELECT count(*) FROM workflow.intents").fetchone() == (
                            0,
                        )
                    return
                worker = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "autoaxe.entrypoints.workflow_inbox_cli",
                        "--interval",
                        "1",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                capture_worker = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "autoaxe.entrypoints.workflow_capture_cli",
                        "--interval",
                        "1",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                result = subprocess.run(
                    ["node", "tests/strategy-real.mjs"],
                    cwd=web,
                    input=json.dumps({"origin": origin, "sid": sid, "csrf": csrf, "spki": spki}),
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=90,
                    check=False,
                )
                assert result.returncode == 0, (
                    "browser roundtrip failed: " + (result.stderr or "")[:3000]
                )
                assert "roundtrip passed" in result.stdout
                with psycopg.connect(app_dsn) as conn:
                    assert conn.execute(
                        "SELECT count(*) FROM control.run_reference_releases "
                        "WHERE disposition='released'"
                    ).fetchone() == (3,)
                    assert conn.execute(
                        "SELECT count(*) FROM control.workflow_version_archives"
                    ).fetchone() == (1,)
                    assert conn.execute("SELECT count(*) FROM control.workflows").fetchone() == (2,)
                    assert conn.execute(
                        "SELECT count(*) FROM control.workflow_drafts WHERE closed_at IS NOT NULL"
                    ).fetchone() == (1,)
                    assert conn.execute(
                        "SELECT count(*) FROM control.workflow_draft_revisions"
                    ).fetchone() == (1,)
                with psycopg.connect(dry_dsn) as conn:
                    assert conn.execute(
                        "SELECT count(*) FROM workflow.runs WHERE stopped"
                    ).fetchone() == (4,)
                    assert conn.execute(
                        "SELECT count(*) FROM workflow.clock_schedules WHERE status='stopped'"
                    ).fetchone() == (1,)
                    assert conn.execute("SELECT count(*) FROM workflow.evaluations").fetchone() == (
                        2,
                    )
                    assert conn.execute("SELECT count(*) FROM workflow.intents").fetchone() == (0,)
                    assert conn.execute(
                        "SELECT count(*) FROM workflow.event_inbox WHERE status='committed'"
                    ).fetchone() == (1,)
                    assert conn.execute(
                        "SELECT healthy_until>clock_timestamp() FROM workflow.worker_pool "
                        "WHERE kind='inbox'"
                    ).fetchone() == (True,)
                    assert conn.execute(
                        "SELECT status,refresh_requested FROM workflow.market_captures"
                    ).fetchall() == [("captured", False), ("captured", False)]
                    assert conn.execute(
                        "SELECT count(*) FROM workflow.market_capture_dispatches"
                    ).fetchone() == (0,)
                    assert conn.execute(
                        "SELECT ordinal,auto_refresh_requested "
                        "FROM workflow.committed_condition_history"
                    ).fetchall() == [(1, False)]
                    assert conn.execute(
                        "SELECT count(*) FROM workflow.committed_condition_generations"
                    ).fetchone() == (0,)
                # Seed a separate committed run only after the existing fixture
                # assertions; use actual ingestion and consumers, not mock JSON.
                graph = market_graph()
                run_id = "browser-committed"
                with psycopg.connect(app_dsn) as c:
                    store.save_definition(c, OWNER, graph, 0)
                    payload = store.reserve_run(
                        c, OWNER, run_id, graph.workflow_id, 1, graph.approval_hash()
                    )
                with psycopg.connect(dry_dsn) as c:
                    store.import_run(c, OWNER, run_id, payload)
                with psycopg.connect(app_dsn) as c:
                    store.acknowledge_run(c, OWNER, run_id, payload)
                with psycopg.connect(admin, dbname="autoaxe_market") as c:
                    set_permission(
                        c,
                        "yfinance",
                        approved=True,
                        evidence="disposable-browser-fixture",
                        fetch=True,
                        storage=True,
                        trading=True,
                    )
                args = (app_dsn, dry_dsn, dsn("autoaxe_market", "read"), OWNER, run_id)
                assert run_once(*args, enroll=True) == "active"
                stamp = datetime.now(UTC) - timedelta(seconds=1)
                with psycopg.connect(dsn("autoaxe_market")) as c:
                    ingest(c, Candidate("UST_10Y", "browser-event", "4.2", stamp, stamp, stamp))
                    c.execute(
                        "INSERT INTO ops.collector_health(series_id,status,reason) "
                        "VALUES ('UST_10Y','healthy','fixture')"
                    )
                assert run_once(*args) == "received"
                assert run_once(*args, clock=True) == "idle"
                assert run_once(*args, evaluate=True) == "evaluated"
                assert run_once(*args, clock=True) in {"idle", "clocked"}
                result = subprocess.run(
                    ["node", "tests/strategy-real.mjs"],
                    cwd=web,
                    input=json.dumps(
                        {
                            "origin": origin,
                            "sid": sid,
                            "csrf": csrf,
                            "spki": spki,
                            "committedRun": run_id,
                        }
                    ),
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=45,
                    check=False,
                )
                assert result.returncode == 0, (result.stderr or "")[:3000]
                assert "committed monitor passed" in result.stdout
                # Actual group reference ledger, with a controlled historical
                # session and deliberately absent quotes. No mocked BFF data.
                definition = group()
                policy = GroupPolicy(
                    as_of=NOW,
                    reference_at=REFERENCE,
                    session_id="2026-11-25",
                    max_age_seconds=10,
                    max_skew_seconds=5,
                )
                graph = pinned_graph(definition, policy)
                group_run = "browser-group-committed"
                with psycopg.connect(app_dsn) as c:
                    store.save_definition(c, OWNER, definition, 0)
                    store.save_definition(c, OWNER, graph, 0)
                    payload = store.reserve_run(
                        c, OWNER, group_run, graph.workflow_id, 1, graph.approval_hash()
                    )
                    auth_version = c.execute(
                        "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s",
                        (OWNER,),
                    ).fetchone()[0]
                with psycopg.connect(dry_dsn) as c:
                    store.import_run(c, OWNER, group_run, payload)
                with psycopg.connect(app_dsn) as c:
                    store.acknowledge_run(c, OWNER, group_run, payload)
                    digest = store.check_import(c, OWNER, group_run)
                with psycopg.connect(admin, dbname="autoaxe_market") as c:
                    set_permission(
                        c,
                        SOURCE,
                        approved=True,
                        evidence="disposable-browser-group",
                        fetch=True,
                        storage=True,
                    )
                original_snapshot = group_sequence.market_snapshot

                def controlled_snapshot(c):
                    original_snapshot(c)
                    return NOW

                with monkeypatch.context() as patch:
                    patch.setattr(group_sequence, "market_snapshot", controlled_snapshot)
                    with (
                        psycopg.connect(dry_dsn) as mode,
                        psycopg.connect(dsn("autoaxe_market", "read")) as market,
                    ):
                        group_result = group_sequence.replay(
                            mode,
                            market,
                            OWNER,
                            group_run,
                            digest,
                            auth_version,
                            "browser-group-seed",
                            policy=policy,
                        )
                        assert group_result is not None and group_result.reason == "unknown"
                result = subprocess.run(
                    ["node", "tests/strategy-real.mjs"],
                    cwd=web,
                    input=json.dumps(
                        {
                            "origin": origin,
                            "sid": sid,
                            "csrf": csrf,
                            "spki": spki,
                            "groupRun": group_run,
                        }
                    ),
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=45,
                    check=False,
                )
                assert result.returncode == 0, (result.stderr or "")[:3000]
                assert "group monitor passed" in result.stdout
                # Real mixed history with two pinned groups, absent price
                # evidence, and explicit worker enrollment. No mock BFF data.
                definitions = mixed_definitions()
                graph = mixed_graph(definitions, policy)
                mixed_run = "browser-mixed-committed"
                with psycopg.connect(app_dsn) as c:
                    for definition in definitions:
                        store.save_definition(c, OWNER, definition, 0)
                    store.save_definition(c, OWNER, graph, 0)
                    payload = store.reserve_run(
                        c, OWNER, mixed_run, graph.workflow_id, 1, graph.approval_hash()
                    )
                with psycopg.connect(dry_dsn) as c:
                    store.import_run(c, OWNER, mixed_run, payload)
                with psycopg.connect(app_dsn) as c:
                    store.acknowledge_run(c, OWNER, mixed_run, payload)
                    digest = store.check_import(c, OWNER, mixed_run)
                original_mixed_snapshot = ingress.market_snapshot

                def controlled_mixed_snapshot(c):
                    original_mixed_snapshot(c)
                    return NOW

                mixed_body = MixedPreviewInput(
                    policies=tuple(
                        PinnedPolicy(group_id=g.group_id, version=g.version, policy=policy)
                        for g in definitions
                    )
                )
                with monkeypatch.context() as patch:
                    patch.setattr(ingress, "market_snapshot", controlled_mixed_snapshot)
                    with (
                        psycopg.connect(dry_dsn) as mode,
                        psycopg.connect(dsn("autoaxe_market", "read")) as market,
                    ):
                        seeded = mixed_sequence.replay(
                            mode,
                            market,
                            OWNER,
                            mixed_run,
                            digest,
                            auth_version,
                            "browser-mixed-seed",
                            body=mixed_body,
                        )
                        assert seeded is not None and seeded.reason == "unknown"
                    assert (
                        mixed_once(
                            app_dsn,
                            dry_dsn,
                            dsn("autoaxe_market", "read"),
                            OWNER,
                            mixed_run,
                            enroll=True,
                        )
                        == "active"
                    )
                result = subprocess.run(
                    ["node", "tests/strategy-real.mjs"],
                    cwd=web,
                    input=json.dumps(
                        {
                            "origin": origin,
                            "sid": sid,
                            "csrf": csrf,
                            "spki": spki,
                            "mixedRun": mixed_run,
                        }
                    ),
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=45,
                    check=False,
                )
                assert result.returncode == 0, (result.stderr or "")[:3000]
                assert "mixed monitor passed" in result.stdout
            finally:
                if capture_worker is not None:
                    capture_worker.terminate()
                    try:
                        capture_worker.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        capture_worker.kill()
                        capture_worker.wait(timeout=5)
                if worker is not None:
                    worker.terminate()
                    try:
                        worker.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        worker.kill()
                        worker.wait(timeout=5)

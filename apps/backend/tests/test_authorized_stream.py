"""SSE admission, bounded replay, disconnect and revocation regressions.

The loopback test uses real HTTP sockets but a synthetic snapshot authority.
No provider, production DB, or public listener is involved.
"""

import asyncio
import json
import os
import secrets
import socket
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore
from types import SimpleNamespace

import httpx
import psycopg
import pytest
import uvicorn
from fastapi import HTTPException
from test_r15_typed_manual import csv_text, records
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import authorized_dashboard as live
from autoaxe.adapters.manual import manual_candidates
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure import market_store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, review_manual, set_permission
from autoaxe.infrastructure.sessions import create_session, digest, revoke


def state(version=0, *, replay=None, permission=1):
    return live.SnapshotState(
        live.AuthorizedSnapshot(
            data=[],
            meta=live.SnapshotMeta(
                request_id="synthetic",
                as_of=datetime(2026, 11, 27, tzinfo=UTC),
                versions={"VIX": version},
            ),
        ),
        ("fixture-session-hash", 1, True),
        {"VIX": permission},
        replay,
    )


class Request:
    state = SimpleNamespace(request_id="synthetic")
    disconnected = False

    async def is_disconnected(self):
        return self.disconnected


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (psycopg.errors.AdminShutdown("private password=fixture"), "57P01"),
        (psycopg.OperationalError("Address already in use (10048) private DSN"), "winsock_10048"),
        (psycopg.OperationalError("connection refused; private credential"), "operational"),
        (psycopg.Error("raw database details"), "database"),
    ],
)
def test_database_diagnostic_does_not_return_raw_error(error, expected):
    assert live.database_failure_code(error) == expected


def test_replay_boundary_and_mixed_ledger_metadata_contract():
    old = state()
    exact = replace(
        state(live.MAX_REPLAY, replay=tuple(("VIX", n) for n in range(1, live.MAX_REPLAY + 1))),
        manual_review_count=1,
    )
    events = live.changes(old, exact)
    assert len(events) == live.MAX_REPLAY
    for version, chunk in enumerate(events, 1):
        assert chunk == live.sse_event(
            "market.invalidate",
            {
                "schema_version": 1,
                "mode": "market_read",
                "aggregate_id": "VIX",
                "aggregate_version": version,
                "event_type": "market.observation.recorded",
            },
        )
    assert live.changes(old, state(live.MAX_REPLAY + 1)) == [
        live.sse_event("resync", {"reason": "replay_overflow"})
    ]
    assert live.changes(exact, replace(exact, manual_review_count=2)) == [
        live.sse_event("market.refresh", {"schema_version": 1, "mode": "market_read"})
    ]
    assert live.changes(exact, old) == [live.sse_event("resync", {"reason": "version_reset"})]
    for replay in (exact.replay[:-1], (*exact.replay, ("VIX", 256)), tuple(reversed(exact.replay))):
        assert live.changes(old, replace(exact, replay=replay)) == [
            live.sse_event("resync", {"reason": "version_gap"})
        ]


@pytest.mark.asyncio
async def test_all_450_polls_and_heartbeat_bound(monkeypatch):
    monkeypatch.setattr(live, "POLL_SECONDS", 0)
    reads = []

    async def read(_fn, _sid, _rid, *, touch, previous):
        assert not touch
        reads.append(previous)
        return state()

    monkeypatch.setattr(live, "run_in_threadpool", read)
    chunks = [chunk async for chunk in live.market_stream(Request(), "fixture", state())]
    assert len(reads) == live.MAX_POLLS == 450
    assert chunks[0].startswith("event: ready\n")
    assert len(chunks) == 451
    assert all(chunk.startswith("event: heartbeat\n") for chunk in chunks[1:])


@pytest.mark.parametrize(
    ("new", "reason"),
    [
        (state(1, permission=2), "authorization_changed"),
        (state(257), "replay_overflow"),
        (state(2, replay=(("VIX", 2),)), "version_gap"),
        (replace(state(), authority=("different", 2, False)), "authorization_changed"),
    ],
)
@pytest.mark.asyncio
async def test_stream_resync_is_terminal(monkeypatch, new, reason):
    monkeypatch.setattr(live, "POLL_SECONDS", 0)

    async def read(*args, **kwargs):
        return new

    monkeypatch.setattr(live, "run_in_threadpool", read)
    chunks = [chunk async for chunk in live.market_stream(Request(), "fixture", state())]
    assert len(chunks) == 2
    assert chunks[-1].startswith("event: resync\n") and reason in chunks[-1]


@pytest.mark.asyncio
async def test_disconnect_before_poll_and_authority_failure(monkeypatch):
    monkeypatch.setattr(live, "POLL_SECONDS", 0)
    request = Request()
    calls = []

    async def read(*args, **kwargs):
        calls.append(1)
        raise HTTPException(401, "revoked")

    monkeypatch.setattr(live, "run_in_threadpool", read)
    generator = live.market_stream(request, "fixture", state())
    assert (await anext(generator)).startswith("event: ready")
    request.disconnected = True
    with pytest.raises(StopAsyncIteration):
        await anext(generator)
    assert calls == []
    request.disconnected = False
    chunks = [chunk async for chunk in live.market_stream(request, "fixture", state())]
    assert len(chunks) == 2 and "authority_unavailable" in chunks[-1]


@pytest.mark.asyncio
async def test_real_loopback_eight_streams_capacity_revoke_and_reopen(monkeypatch):
    monkeypatch.setattr(live, "_connections", BoundedSemaphore(8))
    monkeypatch.setattr(live, "POLL_SECONDS", 0.05)
    revoked = False

    def read(sid, request_id, *, touch, previous=None):
        if revoked:
            raise HTTPException(401, "revoked")
        assert sid == "fixture"
        return state()

    monkeypatch.setattr(live, "read_snapshot", read)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(create_app(), log_level="error", lifespan="off", timeout_graceful_shutdown=2)
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    task.result()
                    raise AssertionError("loopback server failed to start")
                await asyncio.sleep(0.01)
            async with (
                httpx.AsyncClient(
                    base_url=f"http://127.0.0.1:{port}",
                    trust_env=False,
                    cookies={"__Host-autoaxe-sid": "fixture"},
                    timeout=3,
                ) as client,
                AsyncExitStack() as stack,
            ):
                path = "/api/v1/dashboard/authorized/stream"
                lines = []
                for _ in range(8):
                    response = await stack.enter_async_context(client.stream("GET", path))
                    assert response.status_code == 200
                    assert response.headers["cache-control"] == "no-store"
                    assert response.headers["x-accel-buffering"] == "no"
                    iterator = response.aiter_lines()
                    assert await anext(iterator) == "event: ready"
                    lines.append(iterator)
                overflow = await client.get(path)
                assert overflow.status_code == 503
                revoked = True
                for iterator in lines:
                    received = [line async for line in iterator]
                    assert "event: resync" in received
                    assert any("authority_unavailable" in line for line in received)
                # Failed authorization must also release admission.
                denied = await client.get(path)
                assert denied.status_code == 401
                revoked = False
                async with client.stream("GET", path) as reopened:
                    assert reopened.status_code == 200
                    assert await anext(reopened.aiter_lines()) == "event: ready"
                # Abrupt close: all eight permits must become available.
                for _ in range(100):
                    permits = 0
                    while live._connections.acquire(blocking=False):
                        permits += 1
                    for _ in range(permits):
                        live._connections.release()
                    if permits == 8:
                        break
                    await asyncio.sleep(0.01)
                assert permits == 8
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=5)
        sock.close()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_committed_pg17_http_replay_reconnect_source_and_session_revocation(monkeypatch):
    """Actual socket, DB roles and authority; no provider or operating service."""
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    owner = "https://idp.example.test/realms/fixture|stream-owner"
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
    monkeypatch.setattr(live, "_connections", BoundedSemaphore(8))
    image = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
    secret = secrets.token_urlsafe(24)
    with PostgresContainer(
        image, username="fixture_admin", password=secret, dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, suffix):
            role = f"{db}_{suffix}"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=role, password=passwords[role]
            )

        app = dsn("autoaxe_app", "runtime")
        market = dsn("autoaxe_market", "runtime")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", dsn("autoaxe_market", "read"))
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (owner,),
            )
        with psycopg.connect(app) as conn:
            sid, _ = create_session(
                conn, owner, owner.split("|")[0], datetime.now(UTC) + timedelta(minutes=30)
            )

        def permission(approved):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    "yfinance",
                    approved=approved,
                    evidence="disposable SSE fixture",
                    fetch=approved,
                    storage=approved,
                    redistribution=False,
                )

        def ticks(*values):
            with psycopg.connect(market) as conn:
                db_now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
                now = min(datetime.now(UTC), db_now) - timedelta(seconds=1)
                for key, value in values:
                    assert ingest(conn, Candidate("VIX", key, value, now, now, now))[2]

        permission(True)
        ticks(("first", "23"))
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(), log_level="error", lifespan="off", timeout_graceful_shutdown=2
            )
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        path = "/api/v1/dashboard/authorized/"

        async def event(lines, name):
            async with asyncio.timeout(12):
                async for line in lines:
                    if line == f"event: {name}":
                        payload = await anext(lines)
                        assert payload.startswith("data: ")
                        return json.loads(payload[6:])
                    if line == "event: resync":
                        payload = await anext(lines)
                        raise AssertionError("unexpected terminal resync: " + payload)
            raise AssertionError(f"missing {name}")

        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        task.result()
                        raise AssertionError("loopback startup failed")
                    await asyncio.sleep(0.01)
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}",
                trust_env=False,
                cookies={"__Host-autoaxe-sid": sid},
                timeout=12,
            ) as client:
                async with client.stream("GET", path + "stream") as response:
                    assert response.status_code == 200
                    lines = response.aiter_lines()
                    assert (await event(lines, "ready"))["mode"] == "market_read"
                    baseline = await client.get(path + "snapshot")
                    assert baseline.status_code == 200
                    assert baseline.json()["meta"]["versions"]["VIX"] == 1
                    await asyncio.to_thread(ticks, ("second", "24"), ("third", "25"))
                    for version in (2, 3):
                        delta = await event(lines, "market.invalidate")
                        assert delta["aggregate_id"] == "VIX"
                        assert delta["aggregate_version"] == version
                    await event(lines, "heartbeat")
                    updated = (await client.get(path + "snapshot")).json()
                    assert updated["meta"]["versions"]["VIX"] == 3
                    assert (
                        next(p for p in updated["data"] if p["series_id"] == "VIX")["value"] == "25"
                    )
                    # Reproduce a committed observation ahead of the DB PIT cutoff:
                    # the producer clock is deliberately advanced only in this fixture.
                    with psycopg.connect(market) as conn:
                        now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
                    future = now + timedelta(seconds=6)

                    class ProducerClock(datetime):
                        @classmethod
                        def now(cls, tz=None):
                            return future.astimezone(tz)

                    with monkeypatch.context() as patch:
                        patch.setattr(market_store, "datetime", ProducerClock)
                        with psycopg.connect(market) as conn:
                            assert ingest(
                                conn, Candidate("VIX", "clock-skew", "26", now, now, future)
                            )[2]
                    pending = (await client.get(path + "snapshot")).json()
                    assert pending["meta"]["versions"]["VIX"] == 4
                    assert datetime.fromisoformat(pending["meta"]["as_of"]) < future
                    assert (
                        next(p for p in pending["data"] if p["series_id"] == "VIX")["value"] is None
                    )
                    delta = await event(lines, "market.invalidate")
                    assert delta["aggregate_id"] == "VIX" and delta["aggregate_version"] == 4
                    # The notification is not the value; PIT remains authoritative.
                    await event(lines, "heartbeat")
                    await event(lines, "market.refresh")
                    visible = (await client.get(path + "snapshot")).json()
                    assert visible["meta"]["versions"]["VIX"] == 4
                    assert (
                        next(p for p in visible["data"] if p["series_id"] == "VIX")["value"] == "26"
                    )
                    await asyncio.to_thread(permission, False)
                    assert (await event(lines, "resync"))["reason"] == "authorization_changed"
                    assert [line async for line in lines] == [""]
                # Same valid session, but revoked source disappears after reconnect.
                async with client.stream("GET", path + "stream") as response:
                    assert response.status_code == 200
                    lines = response.aiter_lines()
                    await event(lines, "ready")
                    fresh = await client.get(path + "snapshot")
                    assert fresh.status_code == 200
                    assert "VIX" not in fresh.json()["meta"]["versions"]
                    assert (await client.get(path + "market/VIX")).status_code == 403
                    with psycopg.connect(app) as conn:
                        revoke(conn, sid)
                    assert (await event(lines, "resync"))["reason"] == "authority_unavailable"
                    assert [line async for line in lines] == [""]
                assert (await client.get(path + "snapshot")).status_code == 401
                assert (await client.get(path + "stream")).status_code == 401
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=5)
            sock.close()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg17_multi_client_mixed_review_reconnect_and_replay_limits(monkeypatch):
    """Independent HTTP clients, real committed replay and private review ledger."""
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    issuer = "https://idp.example.test/realms/fixture"
    owner = issuer + "|mixed-stream-owner"
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
    monkeypatch.setattr(live, "_connections", BoundedSemaphore(8))
    image = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
    with PostgresContainer(
        image, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, suffix):
            role = f"{db}_{suffix}"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=role, password=passwords[role]
            )

        app = dsn("autoaxe_app", "runtime")
        market = dsn("autoaxe_market", "runtime")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", dsn("autoaxe_market", "read"))
        manual_id = "EARNINGS_CONSENSUS"
        manual = records()[manual_id]
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            for source in ("yfinance", "manual:" + manual_id):
                set_permission(
                    conn,
                    source,
                    approved=True,
                    evidence="disposable mixed fixture",
                    fetch=True,
                    storage=True,
                    redistribution=False,
                )
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (owner,),
            )
        with psycopg.connect(app) as conn:
            expires = conn.execute("SELECT clock_timestamp()").fetchone()[0] + timedelta(hours=1)
            sid_a, _ = create_session(conn, owner, issuer, expires)
            sid_b, _ = create_session(conn, owner, issuer, expires)

        def now(conn):
            return min(
                datetime.now(UTC), conn.execute("SELECT clock_timestamp()").fetchone()[0]
            ) - timedelta(seconds=1)

        def append_ticks(conn, lo, hi):
            stamp = now(conn)
            for n in range(lo, hi + 1):
                assert ingest(conn, Candidate("VIX", f"mixed-{n}", str(n), stamp, stamp, stamp))[2]

        with psycopg.connect(market) as conn:
            append_ticks(conn, 1, 1)
            candidate = manual_candidates(csv_text({manual_id: manual}, now(conn)))[0]
            oid, _, inserted = ingest(conn, candidate)
            assert inserted

        def batch(lo, hi, *, review=None):
            with psycopg.connect(market) as conn:
                if review:
                    review_manual(
                        conn, oid, "fixture-independent-reviewer", review, "mixed fixture"
                    )
                append_ticks(conn, lo, hi)

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(), log_level="error", lifespan="off", timeout_graceful_shutdown=2
            )
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        path = "/api/v1/dashboard/authorized/"

        async def receive(lines, name):
            async with asyncio.timeout(20):
                async for line in lines:
                    assert not line.startswith("id:")  # no global cursor
                    if line == f"event: {name}":
                        data = await anext(lines)
                        assert data.startswith("data: ")
                        return json.loads(data[6:])
                    assert line != "event: resync", "unexpected terminal resync"
            raise AssertionError(f"missing {name}")

        async def snapshot(client, version, *, reviewed):
            async with asyncio.timeout(12):
                while True:
                    result = await client.get(path + "snapshot")
                    assert result.status_code == 200
                    body = result.json()
                    assert body["meta"]["versions"]["VIX"] == version
                    assert body["meta"]["versions"][manual_id] == 1
                    value = next(p["value"] for p in body["data"] if p["series_id"] == "VIX")
                    response = await client.get(path + "manual/" + manual_id)
                    assert response.status_code == 200
                    rows = response.json()["data"]
                    if value == str(version) and bool(rows) == reviewed:
                        if reviewed:
                            assert len(rows) == 1 and rows[0]["details"] == manual
                        return
                    # A committed head can precede PIT visibility under clock skew.
                    await asyncio.sleep(0.1)

        async def deltas(lines, lo, hi):
            async with asyncio.timeout(25):
                for n in range(lo, hi + 1):
                    assert await receive(lines, "market.invalidate") == {
                        "schema_version": 1,
                        "mode": "market_read",
                        "aggregate_id": "VIX",
                        "aggregate_version": n,
                        "event_type": "market.observation.recorded",
                    }

        async def idle_heartbeat(lines):
            async with asyncio.timeout(12):
                async for line in lines:
                    assert not line.startswith("id:")
                    assert line not in ("event: market.invalidate", "event: resync")
                    if line == "event: heartbeat":
                        assert json.loads((await anext(lines))[6:]) == {
                            "schema_version": 1,
                            "mode": "market_read",
                        }
                        return
            raise AssertionError("missing idle heartbeat")

        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        task.result()
                        raise AssertionError("loopback startup failed")
                    await asyncio.sleep(0.01)
            async with (
                httpx.AsyncClient(
                    base_url=origin,
                    trust_env=False,
                    timeout=20,
                    cookies={"__Host-autoaxe-sid": sid_a},
                ) as a,
                httpx.AsyncClient(
                    base_url=origin,
                    trust_env=False,
                    timeout=20,
                    cookies={"__Host-autoaxe-sid": sid_b},
                ) as b,
                a.stream("GET", path + "stream") as first,
            ):
                assert first.status_code == 200
                lines_a = first.aiter_lines()
                assert (await receive(lines_a, "ready"))["mode"] == "market_read"
                await snapshot(a, 1, reviewed=False)
                async with b.stream("GET", path + "stream") as second:
                    assert second.status_code == 200
                    lines_b = second.aiter_lines()
                    await receive(lines_b, "ready")
                    await snapshot(b, 1, reviewed=False)
                    # One atomic commit changes scalar and reviewed manual data.
                    await asyncio.to_thread(batch, 2, 3, review="checked")
                    await asyncio.gather(deltas(lines_a, 2, 3), deltas(lines_b, 2, 3))
                    await asyncio.gather(
                        snapshot(a, 3, reviewed=True), snapshot(b, 3, reviewed=True)
                    )
                # B disconnected; commit new versions and a review rejection.
                await asyncio.to_thread(batch, 4, 5, review="rejected")
                await deltas(lines_a, 4, 5)
                await snapshot(a, 5, reviewed=False)
                async with b.stream(
                    "GET", path + "stream", headers={"Last-Event-ID": "obsolete-fixture-cursor"}
                ) as reopened:
                    assert reopened.status_code == 200
                    lines_b = reopened.aiter_lines()
                    await receive(lines_b, "ready")
                    await snapshot(b, 5, reviewed=False)
                    await idle_heartbeat(lines_b)
                    # Exact replay budget in one committed transaction, two streams.
                    await asyncio.to_thread(batch, 6, 261)
                    await asyncio.gather(deltas(lines_a, 6, 261), deltas(lines_b, 6, 261))
                    await asyncio.gather(
                        snapshot(a, 261, reviewed=False), snapshot(b, 261, reviewed=False)
                    )
                    # One over budget: both must terminally resync, no partial replay.
                    await asyncio.to_thread(batch, 262, 518)
                    for lines in (lines_a, lines_b):
                        async with asyncio.timeout(20):
                            async for line in lines:
                                assert line != "event: market.invalidate"
                                if line == "event: resync":
                                    assert json.loads((await anext(lines))[6:]) == {
                                        "reason": "replay_overflow"
                                    }
                                    break
                            else:
                                raise AssertionError("missing overflow resync")
                            assert [line async for line in lines] == [""]
                # History retained, but re-entry is a fresh snapshot, not a global replay.
                await asyncio.to_thread(batch, 519, 1024)
                async with b.stream(
                    "GET", path + "stream", headers={"Last-Event-ID": "1"}
                ) as fresh:
                    assert fresh.status_code == 200
                    fresh_lines = fresh.aiter_lines()
                    await receive(fresh_lines, "ready")
                    await snapshot(b, 1024, reviewed=False)
                    await idle_heartbeat(fresh_lines)
                    with psycopg.connect(admin, dbname="autoaxe_app") as conn:
                        conn.execute(
                            "UPDATE identity.web_sessions SET idle_expires_at="
                            "clock_timestamp()-interval '1 second' WHERE session_hash=%s",
                            (digest(sid_b),),
                        )
                    assert (await receive(fresh_lines, "resync"))[
                        "reason"
                    ] == "authority_unavailable"
                    assert [line async for line in fresh_lines] == [""]
                assert (await b.get(path + "snapshot")).status_code == 401
                assert (await b.get(path + "stream")).status_code == 401
                await snapshot(a, 1024, reviewed=False)
            for _ in range(100):
                permits = 0
                while live._connections.acquire(blocking=False):
                    permits += 1
                for _ in range(permits):
                    live._connections.release()
                if permits == 8:
                    break
                await asyncio.sleep(0.02)
            assert permits == 8
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=5)
            sock.close()

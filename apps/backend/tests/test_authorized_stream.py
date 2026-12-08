"""SSE admission, bounded replay, disconnect and revocation regressions.

The loopback test uses real HTTP sockets but a synthetic snapshot authority.
No provider, production DB, or public listener is involved.
"""

import asyncio
import json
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
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import authorized_dashboard as live
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure import market_store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session, revoke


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

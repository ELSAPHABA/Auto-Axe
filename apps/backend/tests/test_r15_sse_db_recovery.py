"""Real PostgreSQL authority interruption and recovery over loopback HTTP SSE.

The fixture revokes CONNECT on one database role at a time and terminates its
connections. PostgreSQL and the independent writer stay up; this is a targeted
authority outage, not a full server shutdown or a simulated read_snapshot error.
"""

import asyncio
import json
import os
import secrets
import socket
from contextlib import AsyncExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore

import httpx
import psycopg
import pytest
import uvicorn
from psycopg import sql
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import authorized_dashboard as live
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session, digest, revoke

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
PATH = "/api/v1/dashboard/authorized/"
METADATA = {"schema_version": 1, "mode": "market_read"}


class DiagnosticServer(uvicorn.Server):
    """Expose only shutdown counts; leave Uvicorn's actual shutdown unchanged."""

    async def _wait_tasks_to_complete(self):
        def counts():
            return (
                len(self.server_state.connections),
                len(self.server_state.tasks),
                [getattr(server, "_active_count", None) for server in self.servers],
            )

        print("R15 shutdown enter (connections, tasks, asyncio active):", counts())
        try:
            await super()._wait_tasks_to_complete()
        except asyncio.CancelledError:
            print("R15 shutdown timeout (connections, tasks, asyncio active):", counts())
            raise
        else:
            print("R15 shutdown complete (connections, tasks, asyncio active):", counts())


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg17_authority_outages_terminal_resync_and_recovery(monkeypatch, caplog):
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    issuer = "https://idp.example.test/realms/fixture"
    owner = issuer + "|recovery-owner"
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
    monkeypatch.setattr(live, "_connections", BoundedSemaphore(8))

    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **address, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, suffix):
            role = f"{db}_{suffix}"
            return psycopg.conninfo.make_conninfo(
                **address, dbname=db, user=role, password=passwords[role]
            )

        app = dsn("autoaxe_app", "runtime")
        market = dsn("autoaxe_market", "runtime")
        reader = dsn("autoaxe_market", "read")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "yfinance",
                approved=True,
                fetch=True,
                storage=True,
                evidence="disposable recovery fixture",
                redistribution=False,
            )
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (owner,),
            )
        with psycopg.connect(app) as conn:
            now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            sessions = [
                create_session(conn, owner, issuer, now + timedelta(hours=1)) for _ in range(2)
            ]
        valid_sid, revoked_sid = [sid for sid, _ in sessions]
        private_tokens = [
            pg.password,
            *passwords.values(),
            *(token for session in sessions for token in session),
            *(digest(sid) for sid, _ in sessions),
            owner,
            admin,
            app,
            market,
            reader,
        ]

        def no_private_data(value):
            # Avoid including secret values in an assertion failure's diagnostic.
            if any(token in value for token in private_tokens):
                pytest.fail("private fixture data leaked", pytrace=False)

        def append(key, value):
            with psycopg.connect(market) as conn:
                now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
                stamp = min(now, datetime.now(UTC)) - timedelta(seconds=1)
                assert ingest(conn, Candidate("VIX", key, value, stamp, stamp, stamp))[2]

        append("before-outage", "23.12345")

        @contextmanager
        def interrupt(db, role, target_dsn):
            # Keep a probe connection to prove termination is real even when no
            # per-poll BFF connection happens to be active at fault injection.
            probe = psycopg.connect(target_dsn, autocommit=True)
            with probe, psycopg.connect(admin, autocommit=True) as control:
                assert probe.execute("SELECT current_database(),current_user").fetchone() == (
                    db,
                    role,
                )
                change = sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(
                    sql.Identifier(db), sql.Identifier(role)
                )
                restore = sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(db), sql.Identifier(role)
                )
                control.execute(change)
                try:
                    assert not control.execute(
                        "SELECT has_database_privilege(%s,%s,'CONNECT')", (role, db)
                    ).fetchone()[0]
                    terminated = control.execute(
                        "SELECT pg_terminate_backend(pid, 3000) FROM pg_stat_activity "
                        "WHERE datname=%s AND usename=%s",
                        (db, role),
                    ).fetchall()
                    assert terminated and all(row[0] for row in terminated)
                    with pytest.raises(psycopg.OperationalError):
                        probe.execute("SELECT 1")
                    with pytest.raises(psycopg.OperationalError):
                        with psycopg.connect(target_dsn, connect_timeout=3):
                            pass
                    print(f"R15 recovery fault: {db}/{role}, terminated={len(terminated)}")
                    yield
                finally:
                    control.execute(restore)
                with psycopg.connect(target_dsn, connect_timeout=3) as restored:
                    assert restored.execute("SELECT 1").fetchone() == (1,)

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = DiagnosticServer(
            uvicorn.Config(
                create_app(), log_level="error", lifespan="off", timeout_graceful_shutdown=2
            )
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))

        async def event(lines):
            async with asyncio.timeout(12):
                async for line in lines:
                    no_private_data(line)
                    if not line:
                        continue
                    assert line.startswith("event: ")
                    payload = await anext(lines)
                    no_private_data(payload)
                    assert payload.startswith("data: ")
                    return line[7:], json.loads(payload[6:])
            raise AssertionError("unexpected SSE EOF")

        async def open_stream(stack, client, *, reconnect=False):
            headers = {"Last-Event-ID": "obsolete-fixture-cursor"} if reconnect else {}
            response = await stack.enter_async_context(
                client.stream("GET", PATH + "stream", headers=headers)
            )
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["content-type"].startswith("text/event-stream")
            lines = response.aiter_lines()
            assert await event(lines) == ("ready", METADATA)
            return lines

        async def terminal(lines):
            # A heartbeat already in flight is permitted before the terminal
            # frame; no market value, replay or other event may follow it.
            async with asyncio.timeout(15):
                while True:
                    name, payload = await event(lines)
                    if name == "resync":
                        assert payload == {"reason": "authority_unavailable"}
                        break
                    assert (name, payload) == ("heartbeat", METADATA)
                assert [line async for line in lines] == [""]
            print("R15 recovery: metadata-only terminal resync and EOF")

        async def denied(client, status):
            for endpoint in ("snapshot", "market/VIX", "stream"):
                response = await client.get(PATH + endpoint)
                assert response.status_code == status, (endpoint, response.status_code)
                no_private_data(response.text)
                assert response.headers["cache-control"] == "no-store"
                body = response.json()
                assert set(body) == {"error"}
                detail = body["error"]
                assert detail["code"] == f"HTTP_{status}"
                assert detail["retryable"] is (status == 503)
                reason = (
                    "session invalid or insufficient scope"
                    if status == 401
                    else (
                        "read-only market authority unavailable"
                        if endpoint == "market/VIX"
                        else "market authority unavailable"
                    )
                )
                assert detail["reason"] == detail["message"] == reason
            print(f"R15 recovery: snapshot/history/stream HTTP {status}")

        async def snapshot(client, version, value, key):
            # Ingest clock and DB cutoff can differ on native Windows; wait
            # only for the actual committed observation to become PIT-visible.
            async with asyncio.timeout(12):
                while True:
                    response = await client.get(PATH + "snapshot")
                    assert response.status_code == 200
                    body = response.json()
                    assert body["meta"]["versions"]["VIX"] == version
                    point = next(p for p in body["data"] if p["series_id"] == "VIX")
                    if point["value"] == value:
                        break
                    assert point["value"] is None
                    await asyncio.sleep(0.1)
            history = await client.get(PATH + "market/VIX")
            assert history.status_code == 200
            assert len(history.json()["data"]) == version
            assert any(
                row["event_key"] == key and row["value"] == value for row in history.json()["data"]
            )
            print(f"R15 recovery: fresh authorized version={version}")

        async def resources():
            async with asyncio.timeout(12):
                while True:
                    permits = 0
                    while live._connections.acquire(blocking=False):
                        permits += 1
                    for _ in range(permits):
                        live._connections.release()
                    with psycopg.connect(admin, autocommit=True) as conn:
                        remaining = conn.execute(
                            "SELECT count(*) FROM pg_stat_activity WHERE usename=ANY(%s)",
                            (
                                [
                                    "autoaxe_market_read",
                                    "autoaxe_market_runtime",
                                    "autoaxe_app_runtime",
                                ],
                            ),
                        ).fetchone()[0]
                    if permits == 8 and remaining == 0:
                        break
                    await asyncio.sleep(0.1)
            print("R15 recovery: permits=8 runtime_connections=0")

        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        task.result()
                        raise AssertionError("loopback startup failed")
                    await asyncio.sleep(0.01)
            async with AsyncExitStack() as clients:
                valid, invalid = [
                    await clients.enter_async_context(
                        httpx.AsyncClient(
                            base_url=origin,
                            trust_env=False,
                            timeout=15,
                            cookies={"__Host-autoaxe-sid": sid},
                        )
                    )
                    for sid in (valid_sid, revoked_sid)
                ]
                async with AsyncExitStack() as streams:
                    first = await open_stream(streams, valid)
                    second = await open_stream(streams, invalid)
                    await snapshot(valid, 1, "23.12345", "before-outage")
                    with interrupt("autoaxe_market", "autoaxe_market_read", reader):
                        await asyncio.gather(terminal(first), terminal(second))
                        await denied(valid, 503)
                        await asyncio.to_thread(append, "during-market-outage", "24.12345")
                        with psycopg.connect(app) as conn:
                            revoke(conn, revoked_sid)
                        await denied(invalid, 401)
                        await resources()
                async with AsyncExitStack() as streams:
                    recovered = await open_stream(streams, valid, reconnect=True)
                    await snapshot(valid, 2, "24.12345", "during-market-outage")
                    # Reconnect starts at the new head: no replay of the old
                    # version even with an obsolete Last-Event-ID.
                    assert await event(recovered) == ("heartbeat", METADATA)
                    await denied(invalid, 401)
                    with interrupt("autoaxe_app", "autoaxe_app_runtime", app):
                        await terminal(recovered)
                        await denied(valid, 503)
                        await denied(invalid, 503)
                        await asyncio.to_thread(append, "during-identity-outage", "25.12345")
                        await resources()
                async with AsyncExitStack() as streams:
                    recovered = await open_stream(streams, valid, reconnect=True)
                    await snapshot(valid, 3, "25.12345", "during-identity-outage")
                    assert await event(recovered) == ("heartbeat", METADATA)
                    await denied(invalid, 401)
                    await asyncio.to_thread(append, "after-recovery", "26.12345")
                    assert await event(recovered) == (
                        "market.invalidate",
                        {
                            **METADATA,
                            "aggregate_id": "VIX",
                            "aggregate_version": 4,
                            "event_type": "market.observation.recorded",
                        },
                    )
                    await snapshot(valid, 4, "26.12345", "after-recovery")
                    await denied(invalid, 401)
            await resources()
            no_private_data(caplog.text)
            assert "dashboard authority failure stage=market code=" in caplog.text
            assert "dashboard authority failure stage=identity code=" in caplog.text
            assert "dashboard SSE resync reason=authority_unavailable status=503" in caplog.text
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(task, timeout=5)
            finally:
                sock.close()

"""Opt-in real TCP interruption of a disposable PG17 reader, not a DB role fault."""

import asyncio
import json
import os
import secrets
import socket
import time
from contextlib import AsyncExitStack, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore, Thread

import httpx
import psycopg
import pytest
import uvicorn
from test_r15_sse_db_recovery import DiagnosticServer
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import authorized_dashboard as live
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session, revoke

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
PATH = "/api/v1/dashboard/authorized/"
META = {"schema_version": 1, "mode": "market_read"}


class ReaderLink:
    """Real loopback TCP relay to fixture PG, with reset and silent-drop modes.

    Only the BFF market read DSN goes through it. No OS firewall or Docker
    network settings are changed. In drop mode TCP accepts but sends no PG bytes.
    """

    def __init__(self, host, port):
        self.host = host
        self.port = int(port)
        self.mode = "forward"
        self.transports = set()
        self.tasks = set()
        self.accepted = dict.fromkeys(("forward", "reset", "drop"), 0)
        self.forwarded_bytes = 0

    async def start(self):
        # Isolate the test fault injector from native Windows Proactor socket
        # teardown failures. The BFF continues using its original event loop.
        self.loop = asyncio.SelectorEventLoop()
        self.thread = Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(self._start(), self.loop))

    async def _start(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def handle(self, incoming, downstream):
        task = asyncio.current_task()
        self.tasks.add(task)
        self.transports.add(downstream)
        mode = self.mode
        self.accepted[mode] += 1
        upstream = None
        try:
            if mode == "reset":
                downstream.transport.abort()
                return
            if mode == "drop":
                # Read and discard startup bytes; no upstream socket, no reply.
                while await incoming.read(65536):
                    pass
                return
            outgoing, upstream = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), 5
            )
            self.transports.add(upstream)
            if self.mode != "forward":
                return

            async def copy(reader, writer):
                while data := await reader.read(65536):
                    self.forwarded_bytes += len(data)
                    writer.write(data)
                    await writer.drain()

            pumps = [
                asyncio.create_task(copy(incoming, upstream)),
                asyncio.create_task(copy(outgoing, downstream)),
            ]
            try:
                await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for pump in pumps:
                    pump.cancel()
                await asyncio.gather(*pumps, return_exceptions=True)
        except (OSError, TimeoutError):
            pass
        finally:
            for writer in (upstream, downstream):
                if writer is not None:
                    self.transports.discard(writer)
                    writer.close()
                    with suppress(OSError, TimeoutError):
                        await asyncio.wait_for(writer.wait_closed(), 2)
            self.tasks.discard(task)

    async def fault(self, mode):
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(self._fault(mode), self.loop))

    async def _fault(self, mode):
        assert mode in {"reset", "drop", "forward"}
        self.mode = mode
        if mode != "forward":
            for writer in tuple(self.transports):
                writer.transport.abort()

    async def close(self):
        try:
            await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(self._close(), self.loop))
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            await asyncio.to_thread(self.thread.join, 5)
            assert not self.thread.is_alive()
            self.loop.close()

    async def _close(self):
        self.server.close()
        for writer in tuple(self.transports):
            writer.transport.abort()
        tasks = tuple(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)
        assert not self.tasks and not self.transports
        await asyncio.wait_for(self.server.wait_closed(), 5)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("AUTOAXE_R15_PG_NETWORK") != "1", reason="explicit TCP fault opt-in")
async def test_pg17_reader_tcp_reset_and_silent_drop_recovery(monkeypatch, caplog):
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    issuer = "https://idp.example.test/realms/fixture"
    owner = issuer + "|network-owner"
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
    monkeypatch.setattr(live, "_connections", BoundedSemaphore(8))
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        host, port = pg.get_container_host_ip(), pg.get_exposed_port(5432)
        address = dict(host=host, port=port)
        admin = psycopg.conninfo.make_conninfo(
            **address, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, suffix, addr=address):
            role = f"{db}_{suffix}"
            return psycopg.conninfo.make_conninfo(
                **addr, dbname=db, user=role, password=passwords[role]
            )

        app = dsn("autoaxe_app", "runtime")
        market = dsn("autoaxe_market", "runtime")
        direct = dsn("autoaxe_market", "read")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "yfinance",
                approved=True,
                fetch=True,
                storage=True,
                evidence="disposable network fixture",
                redistribution=False,
                trading=False,
            )
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (owner,),
            )
        with psycopg.connect(app) as conn:
            now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            valid, revoked = [
                create_session(conn, owner, issuer, now + timedelta(hours=1))[0] for _ in range(2)
            ]
        stamp = min(now, datetime.now(UTC)) - timedelta(seconds=10)

        def append(version):
            with psycopg.connect(market) as conn:
                item = Candidate(
                    "VIX", "network-fixture", f"{20 + version}.25", stamp, stamp, stamp
                )
                oid, revision, inserted = ingest(conn, item)
                assert revision == version and inserted
                assert ingest(conn, item) == (oid, version, False)

        append(1)
        relay = ReaderLink(host, port)
        relay_port = await relay.start()
        reader = dsn("autoaxe_market", "read", dict(host="127.0.0.1", port=relay_port))
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        secrets_to_check = [
            pg.password,
            *passwords.values(),
            valid,
            revoked,
            admin,
            app,
            market,
            reader,
            owner,
        ]

        def safe(text):
            if any(token in text for token in secrets_to_check):
                pytest.fail("private fixture data leaked", pytrace=False)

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
            async with asyncio.timeout(15):
                async for line in lines:
                    safe(line)
                    if line:
                        assert line.startswith("event: ")
                        payload = await anext(lines)
                        safe(payload)
                        assert payload.startswith("data: ")
                        return line[7:], json.loads(payload[6:])
            raise AssertionError("unexpected SSE EOF")

        async def open_stream(stack, client, reconnect=False):
            response = await stack.enter_async_context(
                client.stream(
                    "GET",
                    PATH + "stream",
                    headers={"Last-Event-ID": "obsolete"} if reconnect else {},
                )
            )
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            lines = response.aiter_lines()
            assert await event(lines) == ("ready", META)
            return lines

        async def terminal(lines):
            async with asyncio.timeout(15):
                while True:
                    name, payload = await event(lines)
                    if name == "resync":
                        assert payload == {"reason": "authority_unavailable"}
                        break
                    assert (name, payload) == ("heartbeat", META)
                assert [line async for line in lines] == [""]

        async def denied(client, status):
            elapsed = []
            for endpoint in ("snapshot", "market/VIX", "stream"):
                before = time.monotonic()
                response = await client.get(PATH + endpoint)
                elapsed.append(round(time.monotonic() - before, 3))
                assert response.status_code == status, (endpoint, response.status_code)
                safe(response.text)
                assert response.headers["cache-control"] == "no-store"
                body = response.json()
                assert set(body) == {"error"}
                assert body["error"]["code"] == f"HTTP_{status}"
                assert body["error"]["retryable"] is (status == 503)
            return elapsed

        async def snapshot(client, version):
            async with asyncio.timeout(12):
                while True:
                    response = await client.get(PATH + "snapshot")
                    assert response.status_code == 200
                    body = response.json()
                    assert body["meta"]["versions"]["VIX"] == version
                    point = next(p for p in body["data"] if p["series_id"] == "VIX")
                    if point["value"] == f"{20 + version}.25":
                        break
                    assert point["value"] is None
                    await asyncio.sleep(0.1)
            history = await client.get(PATH + "market/VIX")
            assert history.status_code == 200
            # History returns the latest visible revision of each event key.
            rows = history.json()["data"]
            assert len(rows) == 1
            assert (rows[0]["event_key"], rows[0]["revision"], rows[0]["value"]) == (
                "network-fixture",
                version,
                f"{20 + version}.25",
            )
            with psycopg.connect(market) as conn:
                revisions = conn.execute(
                    "SELECT revision,series_version,value FROM market.observations "
                    "WHERE series_id='VIX' ORDER BY revision"
                ).fetchall()
                assert [(r[0], r[1]) for r in revisions] == [(n, n) for n in range(1, version + 1)]

        async def direct_health():
            def query():
                with psycopg.connect(direct) as conn:
                    return conn.execute("SELECT pg_postmaster_start_time()").fetchone()[0]

            return await asyncio.to_thread(query)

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
                    if permits == 8 and remaining == 0 and not relay.tasks:
                        return
                    await asyncio.sleep(0.1)

        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        task.result()
                        raise AssertionError("loopback startup failed")
                    await asyncio.sleep(0.01)
            start_time = await direct_health()
            async with AsyncExitStack() as clients:
                good, bad = [
                    await clients.enter_async_context(
                        httpx.AsyncClient(
                            base_url=origin,
                            trust_env=False,
                            timeout=12,
                            cookies={"__Host-autoaxe-sid": sid},
                        )
                    )
                    for sid in (valid, revoked)
                ]
                await snapshot(good, 1)
                for version, mode in ((2, "reset"), (3, "drop")):
                    async with AsyncExitStack() as streams:
                        line = await open_stream(streams, good, reconnect=version > 2)
                        assert await event(line) == ("heartbeat", META)
                        # Hold a real PG session through the relay before cutting it.
                        probe = await asyncio.to_thread(psycopg.connect, reader, autocommit=True)
                        try:
                            assert (
                                await asyncio.to_thread(probe.execute, "SELECT 1")
                            ).fetchone() == (1,)
                            before = time.monotonic()
                            await relay.fault(mode)
                            with pytest.raises(psycopg.OperationalError):
                                await asyncio.to_thread(probe.execute, "SELECT 1")
                            await terminal(line)
                            terminal_s = round(time.monotonic() - before, 3)
                            assert await direct_health() == start_time
                            durations = await denied(good, 503)
                            assert relay.accepted[mode] > 0
                            # Identity and the independent direct writer remain available.
                            if mode == "reset":
                                with psycopg.connect(app) as conn:
                                    revoke(conn, revoked)
                            await denied(bad, 401)
                            await asyncio.to_thread(append, version)
                            assert await direct_health() == start_time
                            print(
                                f"R15 TCP fault={mode} terminal_s={terminal_s} "
                                f"denied_s={durations} accepted={relay.accepted[mode]}",
                                flush=True,
                            )
                        finally:
                            probe.close()
                            await relay.fault("forward")
                    await resources()
                    async with AsyncExitStack() as streams:
                        fresh = await open_stream(streams, good, reconnect=True)
                        await snapshot(good, version)
                        assert await event(fresh) == ("heartbeat", META)
                        await denied(bad, 401)
                async with AsyncExitStack() as streams:
                    fresh = await open_stream(streams, good, reconnect=True)
                    await asyncio.to_thread(append, 4)
                    async with asyncio.timeout(15):
                        while True:
                            name, payload = await event(fresh)
                            if name == "market.invalidate":
                                assert payload == {
                                    **META,
                                    "aggregate_id": "VIX",
                                    "aggregate_version": 4,
                                    "event_type": "market.observation.recorded",
                                }
                                break
                            assert (name, payload) == ("heartbeat", META)
                    await snapshot(good, 4)
            await resources()
            assert relay.forwarded_bytes > 0
            assert await direct_health() == start_time
            safe(caplog.text)
            print(
                f"R15 TCP recovery: unchanged_postmaster=True accepted={relay.accepted} "
                "permits=8 runtime_connections=0 relay_tasks=0",
                flush=True,
            )
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(task, 5)
            finally:
                sock.close()
                await relay.close()

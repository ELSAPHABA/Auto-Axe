"""Opt-in, isolated PostgreSQL 17 BFF pool integration.

One small fixture, one stream at a time, real HTTP and real pool lifecycle.
The fault phases intentionally distinguish CONNECT-only revocation from
terminating a PostgreSQL backend. No production DSN or host setting is used.
"""

import asyncio
import json
import os
import secrets
import socket
import sys
import time
from contextlib import AsyncExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore

import httpx
import psycopg
import pytest
import uvicorn
from psycopg import sql
from psycopg.pq import TransactionStatus
from pydantic import ValidationError
from test_r15_sse_db_recovery import IMAGE, METADATA, PATH, DiagnosticServer
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import authorized_dashboard as live
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure import bff_pool
from autoaxe.infrastructure.config import Settings
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session, digest, revoke

ROLES = ("autoaxe_app_runtime", "autoaxe_market_read", "autoaxe_market_runtime")
TEST_SECRET = "synthetic-pool-unit-secret"
IDENTITY_DSN = f"dbname=autoaxe_app user=autoaxe_app_runtime password={TEST_SECRET}"
READER_DSN = f"dbname=autoaxe_market user=autoaxe_market_read password={TEST_SECRET}"


@pytest.fixture
def clean_pool_env(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    return monkeypatch


def configure_pool(monkeypatch):
    monkeypatch.setenv("AUTOAXE_BFF_POOL_ENABLED", "true")
    monkeypatch.setenv("AUTOAXE_BFF_POOL_MIN_SIZE", "1")
    monkeypatch.setenv("AUTOAXE_BFF_POOL_MAX_SIZE", "1")
    monkeypatch.setenv("AUTOAXE_BFF_POOL_MAX_WAITING", "1")
    monkeypatch.setenv("AUTOAXE_BFF_POOL_ACQUIRE_TIMEOUT", "1")


@pytest.mark.parametrize("value", ["0", "1", "yes", "on", "", " true "])
def test_pool_opt_in_rejects_ambiguous_values(clean_pool_env, value):
    clean_pool_env.setenv("AUTOAXE_BFF_POOL_ENABLED", value)
    with pytest.raises(ValidationError, match="explicit true or false"):
        Settings()


@pytest.mark.parametrize(
    "settings",
    [
        {"MIN_SIZE": "0"},
        {"MAX_SIZE": "5"},
        {"MIN_SIZE": "4", "MAX_SIZE": "1"},
        {"MAX_WAITING": "0"},
        {"MAX_WAITING": "9"},
        {"ACQUIRE_TIMEOUT": "0"},
        {"ACQUIRE_TIMEOUT": "2.1"},
        {"ACQUIRE_TIMEOUT": "nan"},
    ],
)
def test_pool_settings_are_bounded(clean_pool_env, settings):
    for key, value in settings.items():
        clean_pool_env.setenv("AUTOAXE_BFF_POOL_" + key, value)
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.asyncio
async def test_direct_default_lifespan_does_not_create_pool(clean_pool_env):
    def unexpected_pool(*args, **kwargs):
        pytest.fail("direct mode constructed a pool", pytrace=False)

    clean_pool_env.setattr(bff_pool.BffPool, "from_environment", unexpected_pool)
    for value in (None, "false", "FALSE"):
        if value is not None:
            clean_pool_env.setenv("AUTOAXE_BFF_POOL_ENABLED", value)
        app = create_app()
        assert app.state.bff_pool_enabled is False
        async with app.router.lifespan_context(app):
            assert app.state.bff_pool is None
        assert app.state.bff_pool is None


@pytest.mark.parametrize(
    "identity,reader",
    [
        (f"dbname=autoaxe_app password={TEST_SECRET}", READER_DSN),
        (IDENTITY_DSN.replace("autoaxe_app_runtime", "autoaxe_app_read"), READER_DSN),
        (READER_DSN, READER_DSN),
        (IDENTITY_DSN, READER_DSN.replace("autoaxe_market_read", "autoaxe_market_runtime")),
        (IDENTITY_DSN, IDENTITY_DSN),
        (IDENTITY_DSN, f"user=autoaxe_market_read password={TEST_SECRET}"),
        (IDENTITY_DSN, f"invalid_keyword={TEST_SECRET}"),
    ],
)
def test_pool_rejects_invalid_principals_before_constructing_resources(
    clean_pool_env, identity, reader
):
    def unexpected_pool(*args, **kwargs):
        pytest.fail("invalid principal constructed a pool", pytrace=False)

    clean_pool_env.setattr(bff_pool, "ConnectionPool", unexpected_pool)
    with pytest.raises(RuntimeError, match="BFF pool") as caught:
        bff_pool.BffPool(Settings(), identity, reader)
    assert TEST_SECRET not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["APP_RUNTIME_DSN", "MARKET_READ_DSN"])
async def test_pool_missing_authority_during_startup(clean_pool_env, missing):
    configure_pool(clean_pool_env)
    clean_pool_env.setenv("AUTOAXE_APP_RUNTIME_DSN", IDENTITY_DSN)
    clean_pool_env.setenv("AUTOAXE_MARKET_READ_DSN", READER_DSN)
    clean_pool_env.delenv("AUTOAXE_" + missing)

    def unexpected_pool(*args, **kwargs):
        pytest.fail("incomplete authorities constructed a pool", pytrace=False)

    clean_pool_env.setattr(bff_pool, "ConnectionPool", unexpected_pool)
    app = create_app()
    with pytest.raises(RuntimeError, match="authorities not configured") as caught:
        async with app.router.lifespan_context(app):
            pytest.fail("startup accepted incomplete authorities")
    assert app.state.bff_pool is None
    assert TEST_SECRET not in str(caught.value)


@pytest.mark.asyncio
async def test_simulated_second_pool_start_failure_closes_both(clean_pool_env, caplog):
    """No-DB lifecycle fault simulation; not a real authentication failure."""
    configure_pool(clean_pool_env)
    clean_pool_env.setenv("AUTOAXE_APP_RUNTIME_DSN", IDENTITY_DSN)
    clean_pool_env.setenv("AUTOAXE_MARKET_READ_DSN", READER_DSN)
    created = []

    class SimulatedPool:
        def __init__(self, dsn, *, name, open, **kwargs):
            assert open is False
            self.name = name
            self.opened = False
            self.closed = False
            created.append(self)

        def open(self, **kwargs):
            self.opened = True
            if self.name == "bff-market_read":
                raise RuntimeError(TEST_SECRET)

        def close(self, **kwargs):
            self.closed = True

    @contextmanager
    def simulated_lease(self, role, dsn):
        assert role == "identity"
        yield None

    clean_pool_env.setattr(bff_pool, "ConnectionPool", SimulatedPool)
    clean_pool_env.setattr(bff_pool.BffPool, "lease", simulated_lease)
    app = create_app()
    with pytest.raises(RuntimeError, match="BFF pool startup failed") as caught:
        async with app.router.lifespan_context(app):
            pytest.fail("failed startup published resources")
    assert len(created) == 2
    assert all(pool.opened and pool.closed for pool in created)
    assert app.state.bff_pool is None
    assert TEST_SECRET not in str(caught.value) + caplog.text


@pytest.mark.parametrize("role", ["identity", "market_read"])
def test_changed_dsn_rejected_without_checkout(clean_pool_env, role, caplog):
    configure_pool(clean_pool_env)
    pool = bff_pool.BffPool(Settings(), IDENTITY_DSN, READER_DSN)

    def unexpected_checkout(*args, **kwargs):
        pytest.fail("changed DSN reached checkout", pytrace=False)

    try:
        for owned_pool in pool._pools.values():
            assert owned_pool.closed
            clean_pool_env.setattr(owned_pool, "getconn", unexpected_checkout)
        dsn = IDENTITY_DSN if role == "identity" else READER_DSN
        with pytest.raises(psycopg.OperationalError, match="configuration changed") as caught:
            with pool.lease(role, dsn + " application_name=changed"):
                pytest.fail("changed configuration leased a connection")
        assert TEST_SECRET not in str(caught.value) + caplog.text
    finally:
        pool.close()


def test_pool_connection_error_is_sanitized(clean_pool_env):
    def simulated_connect(cls, *args, **kwargs):
        raise psycopg.OperationalError(TEST_SECRET)

    clean_pool_env.setattr(psycopg.Connection, "connect", classmethod(simulated_connect))
    with pytest.raises(psycopg.OperationalError, match="BFF pool connection unavailable") as caught:
        bff_pool._PoolConnection.connect(IDENTITY_DSN)
    assert TEST_SECRET not in str(caught.value)
    assert caught.value.__suppress_context__


@pytest.mark.asyncio
async def test_enabled_but_unstarted_pool_fails_closed(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", "dbname=autoaxe_app user=autoaxe_app_runtime")
    monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", "dbname=autoaxe_market user=autoaxe_market_read")
    monkeypatch.setattr(live, "_connections", BoundedSemaphore(8))
    direct = create_app()
    assert direct.state.bff_pool_enabled is False
    assert direct.state.bff_pool is None
    configure_pool(monkeypatch)
    enabled = create_app()
    assert enabled.state.bff_pool_enabled is True and enabled.state.bff_pool is None

    def no_direct(*args, **kwargs):
        raise AssertionError("enabled pool cannot fall back to direct DB connection")

    monkeypatch.setattr(psycopg, "connect", no_direct)
    # ASGITransport intentionally does not execute startup/lifespan.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=enabled), base_url="http://test.invalid", trust_env=False
    ) as client:
        for endpoint in ("snapshot", "market/VIX", "stream"):
            async with asyncio.timeout(3), client.stream("GET", PATH + endpoint) as response:
                assert response.status_code == 503
                await response.aread()
                assert response.headers["cache-control"] == "no-store"
                assert response.json()["error"]["code"] == "HTTP_503"
    assert all(live._connections.acquire(blocking=False) for _ in range(8))
    assert not live._connections.acquire(blocking=False)
    for _ in range(8):
        live._connections.release()


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.skipif(
    os.environ.get("AUTOAXE_R15_BFF_POOL") != "1", reason="explicit disposable BFF pool opt-in"
)
async def test_pg17_bff_pool_authority_and_lifecycle(monkeypatch, caplog):
    if sys.platform == "win32":
        from test_r15_connection_profile import headroom, port_ranges, sample_tcp

        sample = await asyncio.to_thread(sample_tcp, port_ranges())
        print("R15_POOL_PREFLIGHT", sample, flush=True)
        if headroom(sample) < 400:
            pytest.skip("conservative observed TCP port headroom below start guard")

    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    issuer = "https://idp.example.test/realms/fixture"
    owner = issuer + "|bff-pool-owner"
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
    monkeypatch.setattr(live, "_connections", BoundedSemaphore(8))
    configure_pool(monkeypatch)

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

        identity = dsn("autoaxe_app", "runtime")
        writer = dsn("autoaxe_market", "runtime")
        reader = dsn("autoaxe_market", "read")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", identity)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "yfinance",
                approved=True,
                fetch=True,
                storage=True,
                evidence="disposable BFF pool fixture",
                redistribution=False,
            )
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (owner,),
            )
        with psycopg.connect(identity) as conn:
            now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            sessions = [
                create_session(conn, owner, issuer, now + timedelta(hours=1)) for _ in range(2)
            ]
        valid_sid, revoked_sid = [sid for sid, _ in sessions]
        secrets_to_exclude = [
            pg.password,
            *passwords.values(),
            *(token for session in sessions for token in session),
            *(digest(sid) for sid, _ in sessions),
            owner,
            admin,
            identity,
            reader,
            writer,
        ]

        def no_secret(value):
            if any(secret in value for secret in secrets_to_exclude):
                pytest.fail("private fixture data leaked", pytrace=False)

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        app = create_app()
        assert app.state.bff_pool is None
        assert app.state.bff_pool_enabled is True
        server = DiagnosticServer(
            uvicorn.Config(app, log_level="error", lifespan="on", timeout_graceful_shutdown=2)
        )

        async def event(lines):
            async with asyncio.timeout(12):
                async for line in lines:
                    no_secret(line)
                    if not line:
                        continue
                    assert line.startswith("event: ")
                    payload = await anext(lines)
                    no_secret(payload)
                    assert payload.startswith("data: ")
                    return line[7:], json.loads(payload[6:])
            raise AssertionError("unexpected SSE EOF")

        async def open_stream(stack, client):
            response = await stack.enter_async_context(
                client.stream("GET", PATH + "stream", headers={"Last-Event-ID": "obsolete"})
            )
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            lines = response.aiter_lines()
            assert await event(lines) == ("ready", METADATA)
            return lines

        async def terminal(lines):
            began = time.monotonic()
            async with asyncio.timeout(15):
                while True:
                    name, payload = await event(lines)
                    if name == "resync":
                        assert payload == {"reason": "authority_unavailable"}
                        break
                    assert (name, payload) == ("heartbeat", METADATA)
                assert [line async for line in lines] == [""]
            print(f"R15_POOL_TERMINAL seconds={time.monotonic() - began:.3f}", flush=True)

        async def denied(client, status):
            for endpoint in ("snapshot", "market/VIX", "stream"):
                # Check status before reading: an erroneously accepted SSE
                # must fail promptly, rather than hang on live heartbeats.
                async with asyncio.timeout(12), client.stream("GET", PATH + endpoint) as response:
                    assert response.status_code == status, (endpoint, response.status_code)
                    await response.aread()
                    no_secret(response.text)
                    assert response.headers["cache-control"] == "no-store"
                    body = response.json()
                    assert set(body) == {"error"}
                    assert body["error"]["code"] == f"HTTP_{status}"
                    assert body["error"]["retryable"] is (status == 503)
            print(f"R15_POOL_DENIED status={status}", flush=True)

        async def fresh(client, version, key, value, *, recovering=False):
            began = time.monotonic()
            attempts = []
            async with asyncio.timeout(12):
                while True:
                    response = await client.get(PATH + "snapshot")
                    attempts.append(response.status_code)
                    no_secret(response.text)
                    if response.status_code == 503 and recovering:
                        # Bounded observation of the recovery interval, not a
                        # retry of a failed assertion or a stale successful response.
                        await asyncio.sleep(0.25)
                        continue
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
            no_secret(history.text)
            assert len(history.json()["data"]) == version
            assert any(
                row["event_key"] == key and row["value"] == value for row in history.json()["data"]
            )
            print(
                f"R15_POOL_FRESH version={version} statuses={attempts} "
                f"seconds={time.monotonic() - began:.3f}",
                flush=True,
            )

        def permits():
            count = 0
            while live._connections.acquire(blocking=False):
                count += 1
            for _ in range(count):
                live._connections.release()
            return count

        with (
            psycopg.connect(admin, autocommit=True) as control,
            psycopg.connect(writer) as producer,
            psycopg.connect(admin, dbname="autoaxe_app", autocommit=True) as session_admin,
        ):

            def active(role):
                return dict(
                    control.execute(
                        "SELECT pid,state FROM pg_stat_activity WHERE usename=%s", (role,)
                    ).fetchall()
                )

            def append(version):
                key = f"pool-version-{version}"
                value = f"{20 + version}.12345"
                with producer.transaction():
                    now = producer.execute("SELECT clock_timestamp()").fetchone()[0]
                    stamp = min(now, datetime.now(UTC)) - timedelta(seconds=2)
                    assert ingest(producer, Candidate("VIX", key, value, stamp, stamp, stamp))[2]
                return version, key, value

            @contextmanager
            def database_fault(db, role, kind):
                original = active(role)
                assert original, "pool did not retain any physical role connection"
                identifier = sql.Identifier(role)
                database = sql.Identifier(db)
                if kind == "connect":
                    change = sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(
                        database, identifier
                    )
                    restore = sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                        database, identifier
                    )
                    predicate = "SELECT has_database_privilege(%s,%s,'CONNECT')"
                    params = (role, db)
                elif kind == "nologin":
                    change = sql.SQL("ALTER ROLE {} NOLOGIN").format(identifier)
                    restore = sql.SQL("ALTER ROLE {} LOGIN").format(identifier)
                    predicate = "SELECT rolcanlogin FROM pg_roles WHERE rolname=%s"
                    params = (role,)
                elif kind == "expired":
                    change = sql.SQL("ALTER ROLE {} VALID UNTIL '2000-01-01 UTC'").format(
                        identifier
                    )
                    restore = sql.SQL("ALTER ROLE {} VALID UNTIL 'infinity'").format(identifier)
                    predicate = (
                        "SELECT rolvaliduntil > clock_timestamp() FROM pg_roles WHERE rolname=%s"
                    )
                    params = (role,)
                else:
                    raise AssertionError(kind)
                control.execute(change)
                try:
                    assert control.execute(predicate, params).fetchone() == (False,)
                    # No pg_terminate_backend here. Existing connections must be
                    # denied by checkout authority validation, not a broken socket.
                    assert original.keys() <= active(role).keys()
                    print(f"R15_POOL_FAULT {kind} role={role} existing={len(original)}", flush=True)
                    yield
                finally:
                    control.execute(restore)

            version = append(1)
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(15):
                    while not server.started:
                        if task.done():
                            task.result()
                            raise AssertionError("lifespan startup failed")
                        await asyncio.sleep(0.01)
                pool = app.state.bff_pool
                assert pool is not None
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
                    await fresh(valid, *version)
                    baseline = {role: active(role) for role in ROLES[:2]}
                    assert all(baseline.values())
                    await fresh(valid, *version)
                    assert {role: active(role).keys() for role in ROLES[:2]} == {
                        role: rows.keys() for role, rows in baseline.items()
                    }
                    print("R15_POOL_PHYSICAL_REUSE", {r: len(v) for r, v in baseline.items()})
                    assert all(len(rows) == 1 for rows in baseline.values())

                    # Check actual lease transaction boundaries and session
                    # reset, using the same pool object as the HTTP endpoints.
                    with pool.lease("identity", identity) as conn:
                        assert conn.info.transaction_status == TransactionStatus.IDLE
                        default_timeout = conn.execute("SHOW statement_timeout").fetchone()[0]
                        default_path = conn.execute("SHOW search_path").fetchone()[0]
                        conn.execute("SET statement_timeout = '1234ms'")
                        conn.execute("SET search_path = pg_catalog")
                        conn.execute("PREPARE pool_fixture_statement AS SELECT 1")
                        conn.execute("SELECT pg_advisory_lock(912345678)")
                        committed_sid, committed_csrf = create_session(
                            conn, owner, issuer, datetime.now(UTC) + timedelta(minutes=30)
                        )
                        secrets_to_exclude.extend(
                            (committed_sid, committed_csrf, digest(committed_sid))
                        )
                    assert session_admin.execute(
                        "SELECT count(*) FROM identity.web_sessions WHERE session_hash=%s",
                        (digest(committed_sid),),
                    ).fetchone() == (1,)
                    with pytest.raises(RuntimeError, match="fixture rollback"):
                        with pool.lease("identity", identity) as conn:
                            assert conn.info.transaction_status == TransactionStatus.IDLE
                            assert conn.execute("SHOW statement_timeout").fetchone() == (
                                default_timeout,
                            )
                            assert conn.execute("SHOW search_path").fetchone() == (default_path,)
                            assert conn.execute(
                                "SELECT count(*) FROM pg_prepared_statements "
                                "WHERE name='pool_fixture_statement'"
                            ).fetchone() == (0,)
                            assert conn.execute(
                                "SELECT count(*) FROM pg_locks "
                                "WHERE pid=pg_backend_pid() AND locktype='advisory'"
                            ).fetchone() == (0,)
                            revoke(conn, committed_sid)
                            raise RuntimeError("fixture rollback")
                    assert session_admin.execute(
                        "SELECT revoked_at FROM identity.web_sessions WHERE session_hash=%s",
                        (digest(committed_sid),),
                    ).fetchone() == (None,)
                    with pool.lease("market_read", reader) as conn:
                        assert conn.info.transaction_status == TransactionStatus.IDLE
                        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                        assert conn.execute("SHOW transaction_isolation").fetchone() == (
                            "repeatable read",
                        )
                        assert conn.execute("SHOW transaction_read_only").fetchone() == ("on",)
                        conn.execute("SET LOCAL statement_timeout = '1234ms'")
                    with pool.lease("market_read", reader) as conn:
                        assert conn.info.transaction_status == TransactionStatus.IDLE
                        assert conn.execute("SHOW transaction_isolation").fetchone() == (
                            "read committed",
                        )
                        assert conn.execute("SHOW statement_timeout").fetchone() != ("1234ms",)
                    print("R15_POOL_RESET_COMMIT_ROLLBACK", flush=True)

                    # Holding the sole identity lease forces a real bounded
                    # acquisition timeout. With a single waiter allowed, the
                    # second concurrent request also exercises queue rejection.
                    with pool.lease("identity", identity):
                        start = time.monotonic()
                        async with asyncio.timeout(6):
                            queued = asyncio.create_task(valid.get(PATH + "snapshot"))
                            await asyncio.sleep(0.1)
                            overflow = asyncio.create_task(valid.get(PATH + "snapshot"))
                            outcomes = await asyncio.gather(queued, overflow)
                        assert [r.status_code for r in outcomes] == [503, 503]
                        for response in outcomes:
                            no_secret(response.text)
                            assert response.json()["error"]["code"] == "HTTP_503"
                        assert len(active(ROLES[0])) == 1
                        assert time.monotonic() - start >= 0.9
                        await denied(valid, 503)
                    await fresh(valid, *version)
                    print("R15_POOL_QUEUE_TIMEOUT_RECOVERY", flush=True)
                    async with AsyncExitStack() as streams:
                        lines = await open_stream(streams, valid)
                        version = append(2)
                        assert await event(lines) == (
                            "market.invalidate",
                            {
                                **METADATA,
                                "aggregate_id": "VIX",
                                "aggregate_version": 2,
                                "event_type": "market.observation.recorded",
                            },
                        )
                        await fresh(valid, *version)
                    for number, (db, role, kind) in enumerate(
                        [
                            ("autoaxe_market", ROLES[1], "connect"),
                            ("autoaxe_app", ROLES[0], "connect"),
                            ("autoaxe_market", ROLES[1], "nologin"),
                            ("autoaxe_app", ROLES[0], "expired"),
                        ],
                        start=3,
                    ):
                        async with AsyncExitStack() as streams:
                            lines = await open_stream(streams, valid)
                            with database_fault(db, role, kind):
                                await terminal(lines)
                                await denied(valid, 503)
                                version = append(number)
                        await fresh(valid, *version, recovering=True)
                    # A dead idle server-side connection must not return stale
                    # data; a validated replacement is allowed to recover.
                    previous = active(ROLES[1])
                    assert previous and set(previous.values()) == {"idle"}
                    assert all(
                        row[0]
                        for row in control.execute(
                            "SELECT pg_terminate_backend(pid,3000) FROM pg_stat_activity "
                            "WHERE usename=%s",
                            (ROLES[1],),
                        ).fetchall()
                    )
                    assert not previous.keys() & active(ROLES[1]).keys()
                    version = append(7)
                    await fresh(valid, *version, recovering=True)
                    assert active(ROLES[1]) and not previous.keys() & active(ROLES[1]).keys()
                    print("R15_POOL_DEAD_IDLE_REPLACED", flush=True)
                    async with AsyncExitStack() as streams:
                        lines = await open_stream(streams, invalid)
                        session_admin.execute(
                            "UPDATE identity.web_sessions SET revoked_at=clock_timestamp() "
                            "WHERE session_hash=%s",
                            (digest(revoked_sid),),
                        )
                        await terminal(lines)
                        await denied(invalid, 401)
                    await fresh(valid, *version)
                    # A closed pool must not silently fall back to direct DB
                    # connections while the opt-in configuration remains on.
                    await asyncio.to_thread(pool.close)
                    await denied(valid, 503)
                    assert not active(ROLES[0]) and not active(ROLES[1])
                    print("R15_POOL_CLOSED_NO_FALLBACK", flush=True)
            finally:
                server.should_exit = True
                try:
                    await asyncio.wait_for(task, timeout=8)
                finally:
                    sock.close()
        with psycopg.connect(admin, autocommit=True) as control:
            assert control.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE usename=ANY(%s)", (list(ROLES),)
            ).fetchone() == (0,)
        assert permits() == 8
        assert app.state.bff_pool is None
        no_secret(caplog.text)
        print("R15_POOL_CLEANUP permits=8 db_sessions=0", flush=True)

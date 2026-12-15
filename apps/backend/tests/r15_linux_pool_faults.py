"""Opt-in actual PG17 cancellation/held-lease lifecycle diagnostic.

Local pinned images only, fresh internal fixture network, no published DB
ports. PostgreSQL control signals target only observed fixture backends.
No HTTP/client disconnect cancellation guarantee is implied by SQL cancel.
"""

import asyncio
import json
import os
import secrets
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore, Event

from r15_linux_pool_benchmark import IMAGE, PG, ROOT, WHEEL, docker, emit, verified_wheel

OPT_IN = "AUTOAXE_R15_POOL_FAULTS"
ROLES = {"identity": "autoaxe_app_runtime", "market_read": "autoaxe_market_read"}
PATH = "/api/v1/dashboard/authorized/"


def host():
    for image in (IMAGE, PG):
        docker("image", "inspect", image, "--format", "{{.Id}} {{.Os}} {{.Architecture}}")
    emit("R15_FAULT_WHEEL", verified_wheel())
    tag = "r15-pool-fault-" + secrets.token_hex(5)
    network, pg, runner = tag + "-net", tag + "-pg", tag + "-runner"
    env = {**os.environ, "POSTGRES_PASSWORD": secrets.token_urlsafe(32)}
    docker("network", "create", "--internal", network)
    try:
        assert (
            docker(
                "network",
                "inspect",
                network,
                "--format",
                "{{.Internal}}",
                capture_output=True,
                text=True,
            ).stdout.strip()
            == "true"
        )
        docker(
            "run",
            "-d",
            "--pull",
            "never",
            "--name",
            pg,
            "--network",
            network,
            "--network-alias",
            "fixture-pg",
            "-e",
            "POSTGRES_PASSWORD",
            "-e",
            "POSTGRES_USER=fixture_admin",
            "-e",
            "POSTGRES_DB=postgres",
            PG,
            env=env,
        )
        try:
            deadline = time.monotonic() + 45
            while subprocess.run(
                [
                    "docker",
                    "exec",
                    pg,
                    "pg_isready",
                    "-h",
                    "127.0.0.1",
                    "-U",
                    "fixture_admin",
                    "-d",
                    "postgres",
                ],
                capture_output=True,
                timeout=5,
            ).returncode:
                assert time.monotonic() < deadline, "PG startup deadline"
                time.sleep(0.5)
            assert docker("port", pg, capture_output=True, text=True).stdout.strip() == ""
            docker(
                "run",
                "--rm",
                "--pull",
                "never",
                "--name",
                runner,
                "--network",
                network,
                "--mount",
                f"type=bind,source={ROOT},target=/fixture/backend,readonly",
                "-e",
                f"PYTHONPATH=/fixture/backend/src:/fixture/backend/{WHEEL.as_posix()}",
                "-e",
                "PYTHONDONTWRITEBYTECODE=1",
                "-e",
                "POSTGRES_PASSWORD",
                "-e",
                OPT_IN + "=1",
                "--entrypoint",
                "/app/.venv/bin/python",
                IMAGE,
                "/fixture/backend/tests/r15_linux_pool_faults.py",
                "--worker",
                env=env,
                timeout=180,
            )
        finally:
            subprocess.run(["docker", "rm", "-f", runner], capture_output=True, timeout=30)
            docker("rm", "-fv", pg)
    finally:
        docker("network", "rm", network)


async def worker():
    import httpx
    import psycopg
    import psycopg_pool
    import uvicorn
    from psycopg.pq import TransactionStatus
    from psycopg_pool import PoolClosed

    import autoaxe
    from autoaxe.adapters import authorized_dashboard as live
    from autoaxe.domain.market import Candidate
    from autoaxe.entrypoints.api import create_app
    from autoaxe.infrastructure.db_bootstrap import provision
    from autoaxe.infrastructure.market_store import ingest, set_permission
    from autoaxe.infrastructure.sessions import create_session, digest, revoke

    assert sys.platform.startswith("linux")
    assert Path(autoaxe.__file__).resolve().is_relative_to(ROOT / "src")
    assert not Path("/var/run/docker.sock").exists()
    assert psycopg_pool.__version__ == verified_wheel()["version"]
    assert str(ROOT / WHEEL) in psycopg_pool.__file__
    password = os.environ.pop("POSTGRES_PASSWORD")
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            del os.environ[key]
    os.environ.update(AUTOAXE_DISPOSABLE_DB="true", PGCONNECT_TIMEOUT="5")
    issuer = "https://idp.example.test/realms/fixture"
    owner = issuer + "|pool-fault-owner"
    os.environ["AUTOAXE_OWNER_SUBJECT_REF"] = owner
    live._connections = BoundedSemaphore(8)
    address = {"host": "fixture-pg", "port": 5432}
    admin = psycopg.conninfo.make_conninfo(
        **address, dbname="postgres", user="fixture_admin", password=password
    )
    passwords = provision(admin, ROOT / "alembic.ini")

    def dsn(db, role):
        return psycopg.conninfo.make_conninfo(
            **address, dbname=db, user=role, password=passwords[role]
        )

    identity = dsn("autoaxe_app", ROLES["identity"])
    reader = dsn("autoaxe_market", ROLES["market_read"])
    writer = dsn("autoaxe_market", "autoaxe_market_runtime")
    dsns = {"identity": identity, "market_read": reader}
    os.environ.update(
        AUTOAXE_APP_RUNTIME_DSN=identity,
        AUTOAXE_MARKET_READ_DSN=reader,
        AUTOAXE_BFF_POOL_ENABLED="true",
        AUTOAXE_BFF_POOL_MIN_SIZE="1",
        AUTOAXE_BFF_POOL_MAX_SIZE="1",
        AUTOAXE_BFF_POOL_MAX_WAITING="1",
        AUTOAXE_BFF_POOL_ACQUIRE_TIMEOUT="2",
    )
    original = psycopg.connect
    with original(admin, dbname="autoaxe_market") as conn:
        set_permission(
            conn,
            "yfinance",
            approved=True,
            fetch=True,
            storage=True,
            redistribution=False,
            trading=False,
            evidence="disposable pool fault fixture",
        )
    with original(admin, dbname="autoaxe_app") as conn:
        conn.execute(
            "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
            "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
            (owner,),
        )
    with original(identity) as conn:
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        sid, csrf = create_session(conn, owner, issuer, now + timedelta(hours=1))
        spare, spare_csrf = create_session(conn, owner, issuer, now + timedelta(hours=1))
    private = [
        password,
        *passwords.values(),
        admin,
        identity,
        reader,
        writer,
        owner,
        sid,
        csrf,
        spare,
        spare_csrf,
        digest(sid),
        digest(spare),
    ]

    def no_private(value):
        assert not any(item in value for item in private), "private fixture data leaked"

    def append(version):
        with original(writer) as conn:
            stamp = min(
                datetime.now(UTC), conn.execute("SELECT clock_timestamp()").fetchone()[0]
            ) - timedelta(seconds=2)
            candidate = Candidate(
                "VIX", f"pool-fault-{version}", f"{20 + version}.125", stamp, stamp, stamp
            )
            oid, rev, inserted = ingest(conn, candidate)
            assert (rev, inserted) == (1, True)
            assert ingest(conn, candidate) == (oid, 1, False)

    append(1)
    fallback_attempts = 0

    def no_fallback(conninfo="", *args, **kwargs):
        nonlocal fallback_attempts
        if conninfo in dsns.values():
            fallback_attempts += 1
            raise AssertionError("pooled request used direct authority DSN")
        return original(conninfo, *args, **kwargs)

    api = create_app()
    server = uvicorn.Server(
        uvicorn.Config(
            api,
            host="127.0.0.1",
            port=0,
            log_level="error",
            lifespan="on",
            timeout_graceful_shutdown=3,
        )
    )
    psycopg.connect = no_fallback
    server_task = asyncio.create_task(server.serve())
    cases = []
    pool = None

    async def wait_for(predicate, *, seconds=3):
        async with asyncio.timeout(seconds):
            while True:
                value = predicate()
                if value:
                    return value
                await asyncio.sleep(0.02)

    try:
        async with asyncio.timeout(20):
            while not server.started:
                if server_task.done():
                    server_task.result()
                    raise AssertionError("server startup failed")
                await asyncio.sleep(0.02)
        pool = api.state.bff_pool
        assert pool is not None and api.state.bff_pool_enabled
        origin = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"

        with (
            original(admin, autocommit=True) as control,
            original(admin, dbname="autoaxe_app", autocommit=True) as session_admin,
        ):

            def pids(role):
                return dict(
                    control.execute(
                        "SELECT pid,state FROM pg_stat_activity WHERE usename=%s", (ROLES[role],)
                    ).fetchall()
                )

            def sole_pid(role):
                rows = pids(role)
                assert len(rows) == 1
                return next(iter(rows))

            def active_sleep(role, pid):
                return control.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE pid=%s AND usename=%s "
                    "AND state='active' AND wait_event='PgSleep'",
                    (pid, ROLES[role]),
                ).fetchone() == (1,)

            def clean_lease(role, expected_pid, baseline):
                with pool.lease(role, dsns[role]) as conn:
                    assert conn.info.backend_pid == expected_pid
                    assert conn.info.transaction_status == TransactionStatus.IDLE
                    assert not conn.autocommit and conn.prepare_threshold is None
                    assert conn.isolation_level is None and conn.read_only is None
                    assert (
                        conn.execute(
                            "SELECT current_setting('application_name'), "
                            "current_setting('search_path'), current_setting('statement_timeout')"
                        ).fetchone()
                        == baseline
                    )
                    assert conn.execute(
                        "SELECT count(*) FROM pg_prepared_statements "
                        "WHERE name='r15_fault_sentinel'"
                    ).fetchone() == (0,)
                    assert conn.execute(
                        "SELECT count(*) FROM pg_locks WHERE pid=pg_backend_pid() "
                        "AND locktype='advisory'"
                    ).fetchone() == (0,)
                    assert conn.execute("SELECT 1").fetchone() == (1,)

            async def sql_cancel(role, method):
                entered = Event()
                detail = {}

                def operation():
                    try:
                        with pool.lease(role, dsns[role]) as conn:
                            detail.update(
                                conn=conn,
                                pid=conn.info.backend_pid,
                                baseline=conn.execute(
                                    "SELECT current_setting('application_name'), "
                                    "current_setting('search_path'), "
                                    "current_setting('statement_timeout')"
                                ).fetchone(),
                            )
                            conn.execute("SET application_name='r15_fault_sentinel'")
                            conn.execute("SET search_path=pg_catalog")
                            conn.execute("PREPARE r15_fault_sentinel AS SELECT 1")
                            conn.execute("SELECT pg_advisory_lock(912345679)")
                            # Commit session dirt so rollback alone cannot remove it.
                            conn.commit()
                            if role == "identity":
                                revoke(conn, spare)
                            else:
                                conn.execute(
                                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
                                )
                            conn.execute("SET LOCAL statement_timeout='8s'")
                            entered.set()
                            try:
                                conn.execute("SELECT pg_sleep(20)")
                            except psycopg.errors.QueryCanceled as exc:
                                assert exc.sqlstate == "57014"
                                assert conn.info.transaction_status == TransactionStatus.INERROR
                                detail["inerror"] = True
                                raise
                    except psycopg.errors.QueryCanceled as exc:
                        return exc.sqlstate
                    raise AssertionError("active query was not canceled")

                task = asyncio.create_task(asyncio.to_thread(operation))
                try:
                    await wait_for(entered.is_set)
                    pid = detail["pid"]
                    await wait_for(lambda: active_sleep(role, pid))
                    began = time.monotonic()
                    if method == "server":
                        assert control.execute(
                            "SELECT pg_cancel_backend(%s)", (pid,)
                        ).fetchone() == (True,)
                    else:
                        await asyncio.to_thread(detail["conn"].cancel_safe, timeout=2)
                    assert await asyncio.wait_for(asyncio.shield(task), 3) == "57014"
                    elapsed = time.monotonic() - began
                    assert detail["inerror"] and pids(role) == {pid: "idle"}
                    assert session_admin.execute(
                        "SELECT revoked_at FROM identity.web_sessions WHERE session_hash=%s",
                        (digest(spare),),
                    ).fetchone() == (None,)
                    clean_lease(role, pid, detail["baseline"])
                    record = {
                        "case": "active_sql_cancel",
                        "role": role,
                        "method": method,
                        "sqlstate": "57014",
                        "observed_active": True,
                        "inerror": True,
                        "same_pid": True,
                        "rollback_reset": True,
                        "seconds": elapsed,
                    }
                    cases.append(record)
                    emit("R15_FAULT_CASE", record)
                finally:
                    if not task.done():
                        await asyncio.wait_for(asyncio.shield(task), 12)

            async def fresh(client, version):
                snapshot = await client.get(PATH + "snapshot")
                history = await client.get(PATH + "market/VIX")
                for response in (snapshot, history):
                    no_private(response.text)
                    assert (
                        response.status_code == 200
                        and response.headers["cache-control"] == "no-store"
                    )
                assert snapshot.json()["meta"]["versions"]["VIX"] == version
                point = next(p for p in snapshot.json()["data"] if p["series_id"] == "VIX")
                assert point["value"] == f"{20 + version}.125"
                assert len(history.json()["data"]) == version
                assert any(
                    row["event_key"] == f"pool-fault-{version}" for row in history.json()["data"]
                )

            def denied(response):
                no_private(response.text)
                assert (
                    response.status_code == 503 and response.headers["cache-control"] == "no-store"
                )
                assert set(response.json()) == {"error"}
                assert response.json()["error"]["code"] == "HTTP_503"

            async def event(lines):
                async with asyncio.timeout(8):
                    async for line in lines:
                        if not line:
                            continue
                        assert line.startswith("event: ")
                        data = await anext(lines)
                        no_private(data)
                        assert data.startswith("data: ")
                        return line[7:], json.loads(data[6:])
                raise AssertionError("unexpected stream end")

            async def cancel_blocked(role, blocker, pid):
                await wait_for(
                    lambda: (
                        control.execute(
                            "SELECT count(*) FROM pg_stat_activity WHERE pid=%s AND usename=%s "
                            "AND state='active' AND wait_event_type='Lock' "
                            "AND %s=ANY(pg_blocking_pids(pid))",
                            (pid, ROLES[role], blocker),
                        ).fetchone()
                        == (1,)
                    )
                )
                began = time.monotonic()
                assert control.execute("SELECT pg_cancel_backend(%s)", (pid,)).fetchone() == (True,)
                return began

            async with httpx.AsyncClient(
                base_url=origin, trust_env=False, timeout=12, cookies={"__Host-autoaxe-sid": sid}
            ) as client:
                await fresh(client, 1)
                await sql_cancel("identity", "server")
                await sql_cancel("market_read", "libpq_cancel_safe")
                await fresh(client, 1)
                for role, endpoint, db, table in (
                    ("identity", "snapshot", "autoaxe_app", "identity.web_sessions"),
                    ("market_read", "market/VIX", "autoaxe_market", "catalog.series"),
                ):
                    pid = sole_pid(role)
                    with original(admin, dbname=db) as blocker:
                        blocker.execute("SET LOCAL statement_timeout='5s'")
                        # Fixed fixture identifiers only, never user input.
                        blocker.execute("LOCK TABLE " + table + " IN ACCESS EXCLUSIVE MODE")
                        task = asyncio.create_task(client.get(PATH + endpoint))
                        try:
                            began = await cancel_blocked(role, blocker.info.backend_pid, pid)
                            response = await asyncio.wait_for(asyncio.shield(task), 2)
                            denied(response)
                            elapsed = time.monotonic() - began
                        finally:
                            blocker.rollback()
                            if not task.done():
                                await asyncio.wait_for(asyncio.shield(task), 8)
                    assert pids(role) == {pid: "idle"}
                    await fresh(client, 1)
                    record = {
                        "case": "http_active_sql_cancel",
                        "role": role,
                        "endpoint": endpoint,
                        "observed_blocked": True,
                        "status": 503,
                        "same_pid": True,
                        "fresh": 200,
                        "seconds": elapsed,
                    }
                    cases.append(record)
                    emit("R15_FAULT_CASE", record)

                # Cancel the real periodic snapshot of an already-open SSE.
                async with client.stream("GET", PATH + "stream") as response:
                    assert response.status_code == 200
                    lines = response.aiter_lines()
                    assert await event(lines) == (
                        "ready",
                        {"schema_version": 1, "mode": "market_read"},
                    )
                    pid = sole_pid("market_read")
                    with original(admin, dbname="autoaxe_market") as blocker:
                        blocker.execute("SET LOCAL statement_timeout='5s'")
                        blocker.execute("LOCK TABLE catalog.series IN ACCESS EXCLUSIVE MODE")
                        began = await cancel_blocked("market_read", blocker.info.backend_pid, pid)
                        async with asyncio.timeout(2):
                            assert await event(lines) == (
                                "resync",
                                {"reason": "authority_unavailable"},
                            )
                            assert [line async for line in lines] == [""]
                        elapsed = time.monotonic() - began
                        blocker.rollback()
                assert pids("market_read") == {pid: "idle"}
                append(2)
                await fresh(client, 2)
                async with client.stream("GET", PATH + "stream") as response:
                    assert response.status_code == 200
                    lines = response.aiter_lines()
                    assert (await event(lines))[0] == "ready"
                    append(3)
                    assert await event(lines) == (
                        "market.invalidate",
                        {
                            "schema_version": 1,
                            "mode": "market_read",
                            "aggregate_id": "VIX",
                            "aggregate_version": 3,
                            "event_type": "market.observation.recorded",
                        },
                    )
                await fresh(client, 3)
                record = {
                    "case": "sse_active_sql_cancel",
                    "terminal_resync_eof": True,
                    "same_pid": True,
                    "fresh_version": 3,
                    "exact_invalidation": True,
                    "seconds": elapsed,
                }
                cases.append(record)
                emit("R15_FAULT_CASE", record)

            # Actual lifespan shutdown with both roles leased, and a queued
            # request in each pool. close() fences new borrows but is NOT an
            # immediate kill of checked-out PostgreSQL sessions.
            def queued(role):
                try:
                    with pool.lease(role, dsns[role]):
                        raise AssertionError("closed pool admitted a waiting request")
                except PoolClosed:
                    return "PoolClosed"

            class FixtureRollback(Exception):
                pass

            held = {}
            try:
                with pool.lease("identity", identity) as a, pool.lease("market_read", reader) as b:
                    held = {"identity": a, "market_read": b}
                    retained = {role: conn.info.backend_pid for role, conn in held.items()}
                    revoke(a, spare)
                    b.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                    assert b.execute("SELECT 1").fetchone() == (1,)
                    waiters = [
                        asyncio.create_task(asyncio.to_thread(queued, role)) for role in dsns
                    ]
                    try:
                        await wait_for(
                            lambda: all(
                                p.get_stats().get("requests_waiting") == 1
                                for p in pool._pools.values()
                            ),
                            seconds=1,
                        )
                        began = time.monotonic()
                        server.should_exit = True
                        await asyncio.wait_for(asyncio.shield(server_task), 10)
                        close_seconds = time.monotonic() - began
                        assert api.state.bff_pool is None and all(
                            p.closed for p in pool._pools.values()
                        )
                        assert await asyncio.wait_for(asyncio.gather(*waiters), 3) == [
                            "PoolClosed",
                            "PoolClosed",
                        ]
                        for role, conn in held.items():
                            assert not conn.closed and retained[role] in pids(role)
                            assert queued(role) == "PoolClosed"
                            assert conn.execute("SELECT 1").fetchone() == (1,)
                        # Same enabled app after lifecycle exit refuses DB work;
                        # ASGI transport tests the app gate, not a live listener.
                        async with httpx.AsyncClient(
                            transport=httpx.ASGITransport(app=api),
                            base_url="http://fixture.invalid",
                            cookies={"__Host-autoaxe-sid": sid},
                        ) as after:
                            for endpoint in ("snapshot", "market/VIX", "stream"):
                                denied(await after.get(PATH + endpoint))
                    finally:
                        if any(not task.done() for task in waiters):
                            await asyncio.wait_for(
                                asyncio.gather(*waiters, return_exceptions=True), 4
                            )
                    raise FixtureRollback()
            except FixtureRollback:
                pass
            assert all(conn.closed for conn in held.values())
            await wait_for(lambda: all(not pids(role) for role in dsns))
            assert session_admin.execute(
                "SELECT revoked_at FROM identity.web_sessions WHERE session_hash=%s",
                (digest(spare),),
            ).fetchone() == (None,)
            record = {
                "case": "held_lease_lifespan_close",
                "held_roles": 2,
                "waiters_pool_closed": 2,
                "new_borrows_rejected": 2,
                "retained_sql_until_return": True,
                "returned_closed": 2,
                "rollback": True,
                "db_sessions": 0,
                "after_lifespan_http": 503,
                "close_seconds": close_seconds,
            }
            cases.append(record)
            emit("R15_FAULT_CASE", record)
            with original(admin, dbname="autoaxe_market", autocommit=True) as audit:
                for table in ("market.observations", "market.source_events"):
                    assert audit.execute(
                        "SELECT count(*) FROM " + table + " WHERE series_id='VIX'"
                    ).fetchone() == (3,)
                assert audit.execute(
                    "SELECT version FROM market.series_versions WHERE series_id='VIX'"
                ).fetchone() == (3,)
                assert audit.execute(
                    "SELECT count(*) FROM ops.outbox WHERE aggregate_type='market_series' "
                    "AND aggregate_id='VIX'"
                ).fetchone() == (3,)
            assert all(live._connections.acquire(blocking=False) for _ in range(8))
            assert not live._connections.acquire(blocking=False)
            for _ in range(8):
                live._connections.release()
            assert fallback_attempts == 0 and len(cases) == 6
            emit(
                "R15_FAULT_RESULT",
                {
                    "passed": True,
                    "cases": len(cases),
                    "permits": 8,
                    "db_sessions": 0,
                    "fallback_attempts": fallback_attempts,
                    "ledger": 3,
                },
            )
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(asyncio.shield(server_task), 15)
        finally:
            psycopg.connect = original


if __name__ == "__main__":
    if os.environ.get(OPT_IN) != "1":
        raise SystemExit("explicit disposable fixture opt-in required")
    if sys.argv[1:] == ["--worker"]:
        asyncio.run(worker())
    elif not sys.argv[1:]:
        host()
    else:
        raise SystemExit("unexpected arguments")

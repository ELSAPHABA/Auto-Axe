"""Disposable PG17 password-rotation proof, not a production rotation command.

Only random fixture credentials are changed. The admission fence is a
test-only ASGI wrapper; no claim of a deployed ingress fence is made.
"""

import asyncio
import json
import logging
import os
import secrets
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore

from r15_linux_pool_benchmark import IMAGE, PG, ROOT, WHEEL, docker, emit, verified_wheel

OPT_IN = "AUTOAXE_R15_POOL_ROTATION"
PATH = "/api/v1/dashboard/authorized/"
META = {"schema_version": 1, "mode": "market_read"}
ROLES = {"identity": "autoaxe_app_runtime", "market_read": "autoaxe_market_read"}
DBS = {"identity": "autoaxe_app", "market_read": "autoaxe_market"}


def host():
    for image in (IMAGE, PG):
        docker("image", "inspect", image, "--format", "{{.Id}} {{.Os}} {{.Architecture}}")
    emit("R15_ROTATION_WHEEL", verified_wheel())
    tag = "r15-pool-rotation-" + secrets.token_hex(5)
    network, pg, runner = (tag + suffix for suffix in ("-net", "-pg", "-runner"))
    env = {**os.environ, "POSTGRES_PASSWORD": secrets.token_urlsafe(32)}
    docker("network", "create", "--internal", network)
    pg_id = None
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
        pg_id = docker(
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
            capture_output=True,
            text=True,
        ).stdout.strip()
        deadline = time.monotonic() + 45
        while subprocess.run(
            ["docker", "exec", pg_id, "pg_isready", "-h", "127.0.0.1", "-U", "fixture_admin"],
            capture_output=True,
            timeout=5,
        ).returncode:
            assert time.monotonic() < deadline
            time.sleep(0.3)
        assert docker("port", pg_id, capture_output=True, text=True).stdout.strip() == ""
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
            "/fixture/backend/tests/r15_linux_pool_rotation.py",
            "--worker",
            env=env,
            timeout=150,
        )
    finally:
        subprocess.run(["docker", "rm", "-f", runner], capture_output=True, timeout=30)
        if pg_id is not None:
            docker("rm", "-fv", pg_id)
        docker("network", "rm", network)


class Fence:
    """Fixture ingress gate, wrapping every HTTP route, not just pooled ones."""

    def __init__(self, app, *, closed=False):
        self.app = app
        self.closed = closed
        self.denied = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and self.closed:
            self.denied += 1
            body = b'{"error":{"code":"HTTP_503","reason":"fixture rotation fence"}}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 503,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"cache-control", b"no-store"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
        else:
            await self.app(scope, receive, send)


async def worker():
    import httpx
    import psycopg
    import psycopg_pool
    import uvicorn
    from psycopg import sql
    from psycopg.pq import TransactionStatus
    from psycopg_pool import PoolClosed

    import autoaxe
    from autoaxe.adapters import authorized_dashboard as live
    from autoaxe.domain.market import Candidate
    from autoaxe.entrypoints.api import create_app
    from autoaxe.infrastructure.db_bootstrap import provision
    from autoaxe.infrastructure.market_store import ingest, set_permission
    from autoaxe.infrastructure.sessions import create_session, digest, revoke

    assert sys.platform.startswith("linux") and not Path("/var/run/docker.sock").exists()
    assert Path(autoaxe.__file__).resolve().is_relative_to(ROOT / "src")
    assert psycopg_pool.__version__ == verified_wheel()["version"]
    assert str(ROOT / WHEEL) in psycopg_pool.__file__
    password = os.environ.pop("POSTGRES_PASSWORD")
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            del os.environ[key]
    os.environ.update(AUTOAXE_DISPOSABLE_DB="true", PGCONNECT_TIMEOUT="5")
    issuer = "https://idp.example.test/realms/fixture"
    owner = issuer + "|pool-rotation-owner"
    os.environ["AUTOAXE_OWNER_SUBJECT_REF"] = owner
    live._connections = BoundedSemaphore(8)
    original = psycopg.connect
    admin = psycopg.conninfo.make_conninfo(
        host="fixture-pg", port=5432, dbname="postgres", user="fixture_admin", password=password
    )
    passwords = provision(admin, ROOT / "alembic.ini")

    def dsn(db, role, secret):
        return psycopg.conninfo.make_conninfo(
            host="fixture-pg", port=5432, dbname=db, user=role, password=secret
        )

    old = {key: dsn(DBS[key], role, passwords[role]) for key, role in ROLES.items()}
    replacements = {key: secrets.token_urlsafe(40) for key in ROLES}
    assert not set(replacements.values()) & set(passwords.values())
    new = {key: dsn(DBS[key], role, replacements[key]) for key, role in ROLES.items()}
    writer = dsn("autoaxe_market", "autoaxe_market_runtime", passwords["autoaxe_market_runtime"])

    def config(dsns):
        os.environ.update(
            AUTOAXE_APP_RUNTIME_DSN=dsns["identity"],
            AUTOAXE_MARKET_READ_DSN=dsns["market_read"],
            AUTOAXE_BFF_POOL_ENABLED="true",
            AUTOAXE_BFF_POOL_MIN_SIZE="1",
            AUTOAXE_BFF_POOL_MAX_SIZE="1",
            AUTOAXE_BFF_POOL_MAX_WAITING="1",
            AUTOAXE_BFF_POOL_ACQUIRE_TIMEOUT="2",
        )

    config(old)
    with original(admin, dbname="autoaxe_market") as conn:
        set_permission(
            conn,
            "yfinance",
            approved=True,
            fetch=True,
            storage=True,
            redistribution=False,
            trading=False,
            evidence="disposable rotation fixture",
        )
    with original(admin, dbname="autoaxe_app") as conn:
        conn.execute(
            "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
            "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
            (owner,),
        )
    with original(old["identity"]) as conn:
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        good, bad, spare = [
            create_session(conn, owner, issuer, now + timedelta(hours=1)) for _ in range(3)
        ]
        revoke(conn, bad[0])
    private = [
        password,
        *passwords.values(),
        *replacements.values(),
        *old.values(),
        *new.values(),
        admin,
        writer,
        owner,
        *good,
        *bad,
        *spare,
        *(digest(s[0]) for s in (good, bad, spare)),
    ]

    def safe(text):
        assert not any(item in text for item in private), "private fixture data leaked"

    stamp = min(now, datetime.now(UTC)) - timedelta(seconds=10)
    ids = []

    def append(version):
        with original(writer) as conn:
            item = Candidate("VIX", "pool-rotation-vix", f"{20 + version}.125", stamp, stamp, stamp)
            oid, revision, inserted = ingest(conn, item)
            assert (revision, inserted) == (version, True)
            assert ingest(conn, item) == (oid, version, False)
            ids.append(oid)

    def audit():
        with original(admin, dbname="autoaxe_market") as conn:
            rows = conn.execute(
                "SELECT series_version,revision,observation_id::text,value "
                "FROM market.observations WHERE series_id='VIX' ORDER BY series_version"
            ).fetchall()
            assert [(v, r, oid) for v, r, oid, _ in rows] == [
                (i, i, oid) for i, oid in enumerate(ids, 1)
            ]
            assert [str(row[3]) for row in rows] == [
                f"{20 + i}.125" for i in range(1, len(ids) + 1)
            ]
            events = conn.execute(
                "SELECT revision,observation_id::text,payload_hash "
                "FROM market.source_events WHERE series_id='VIX' ORDER BY revision"
            ).fetchall()
            assert [(r, oid) for r, oid, _ in events] == list(enumerate(ids, 1))
            assert conn.execute(
                "SELECT version FROM market.series_versions WHERE series_id='VIX'"
            ).fetchone() == (len(ids),)
            assert conn.execute(
                "SELECT aggregate_version,observation_id::text "
                "FROM market.latest_observations WHERE series_id='VIX'"
            ).fetchone() == (len(ids), ids[-1])
            outbox = conn.execute(
                "SELECT aggregate_version,event_type,envelope FROM ops.outbox "
                "WHERE aggregate_type='market_series' AND aggregate_id='VIX' "
                "ORDER BY aggregate_version"
            ).fetchall()
            assert len(outbox) == len(ids)
            for i, (v, event, envelope) in enumerate(outbox, 1):
                assert (v, event) == (i, "market.observation.recorded")
                assert (
                    envelope["aggregate_version"] == i
                    and envelope["payload"]["observation_id"] == ids[i - 1]
                )
            return rows, events, outbox

    def session_state():
        with original(admin, dbname="autoaxe_app") as conn:
            values = dict(
                conn.execute(
                    "SELECT session_hash,revoked_at FROM identity.web_sessions "
                    "WHERE session_hash=ANY(%s)",
                    ([digest(s[0]) for s in (good, bad, spare)],),
                ).fetchall()
            )
            assert values[digest(good[0])] is None and values[digest(spare[0])] is None
            assert values[digest(bad[0])] is not None
            return values

    append(1)
    session_baseline = session_state()
    fallback = 0

    def no_fallback(conninfo="", *args, **kwargs):
        nonlocal fallback
        if conninfo in (*old.values(), *new.values()):
            fallback += 1
            raise AssertionError("unexpected direct BFF authority connection")
        return original(conninfo, *args, **kwargs)

    def pids():
        with original(admin, autocommit=True) as conn:
            return {
                role: set(
                    row[0]
                    for row in conn.execute(
                        "SELECT pid FROM pg_stat_activity WHERE usename=%s AND datname=%s",
                        (user, DBS[role]),
                    ).fetchall()
                )
                for role, user in ROLES.items()
            }

    async def wait(predicate, seconds=10):
        async with asyncio.timeout(seconds):
            while not predicate():
                await asyncio.sleep(0.05)

    def rejected_login(target):
        try:
            with original(target, connect_timeout=3):
                raise AssertionError("obsolete password authenticated")
        except psycopg.OperationalError as exc:
            assert "password authentication failed" in str(exc).lower(), (
                "not an authentication rejection"
            )

    def denied(response, status, *, fenced=False):
        safe(response.text)
        assert response.status_code == status and response.headers["cache-control"] == "no-store"
        assert set(response.json()) == {"error"}
        assert response.json()["error"]["code"] == f"HTTP_{status}"
        if fenced:
            assert response.json()["error"]["reason"] == "fixture rotation fence"

    async def unavailable(client, status, *, fenced=False):
        for endpoint in ("snapshot", "market/VIX", "stream"):
            async with client.stream("GET", PATH + endpoint) as response:
                assert response.status_code == status
                await response.aread()
                denied(response, status, fenced=fenced)

    async def fresh(client, version):
        response = await client.get(PATH + "snapshot")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        safe(response.text)
        assert response.json()["meta"]["versions"]["VIX"] == version
        point = next(p for p in response.json()["data"] if p["series_id"] == "VIX")
        assert point["value"] == f"{20 + version}.125"
        response = await client.get(PATH + "market/VIX")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        safe(response.text)
        (row,) = response.json()["data"]
        assert (row["revision"], row["value"]) == (version, f"{20 + version}.125")

    async def event(lines):
        async with asyncio.timeout(12):
            async for line in lines:
                if line:
                    assert line.startswith("event: ")
                    data = await anext(lines)
                    safe(data)
                    assert data.startswith("data: ")
                    return line[7:], json.loads(data[6:])
        raise AssertionError("unexpected SSE EOF")

    async def delta(lines, version):
        async with asyncio.timeout(12):
            while True:
                name, payload = await event(lines)
                if name == "market.invalidate":
                    assert payload == {
                        **META,
                        "aggregate_id": "VIX",
                        "aggregate_version": version,
                        "event_type": "market.observation.recorded",
                    }
                    return
                assert (name, payload) == ("heartbeat", META)

    async def terminal(lines):
        async with asyncio.timeout(12):
            while True:
                name, payload = await event(lines)
                if name == "resync":
                    assert payload == {"reason": "authority_unavailable"}
                    break
                assert (name, payload) == ("heartbeat", META)
            assert [line async for line in lines] == [""]

    class LogAudit(logging.Handler):
        def emit(self, record):
            safe(record.getMessage())

    log_audit = LogAudit()
    logging.getLogger("psycopg.pool").addHandler(log_audit)
    logging.getLogger("autoaxe").addHandler(log_audit)
    servers = []

    async def start(*, closed=False):
        app = create_app()
        fence = Fence(app, closed=closed)
        server = uvicorn.Server(
            uvicorn.Config(
                fence,
                host="127.0.0.1",
                port=0,
                log_level="error",
                lifespan="on",
                timeout_graceful_shutdown=3,
            )
        )
        task = asyncio.create_task(server.serve())
        servers.append((server, task))
        await wait(lambda: server.started, 20)
        assert app.state.bff_pool is not None
        origin = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
        return app, fence, server, task, origin

    async def stop(server, task):
        server.should_exit = True
        await asyncio.wait_for(asyncio.shield(task), 12)

    def clients(origin, session):
        return httpx.AsyncClient(
            base_url=origin, trust_env=False, timeout=12, cookies={"__Host-autoaxe-sid": session[0]}
        )

    cases = []

    def record(case, **detail):
        cases.append(case)
        emit("R15_ROTATION_CASE", {"case": case, **detail})

    psycopg.connect = no_fallback
    held = {}
    try:
        app, fence, server, task, origin = await start()
        pool = app.state.bff_pool
        async with clients(origin, good) as client, clients(origin, bad) as invalid:
            await fresh(client, 1)
            await unavailable(invalid, 401)
            pool_pids = pids()
            assert all(len(values) == 1 for values in pool_pids.values())
            # Deliberate unsafe negative control, restricted to isolated fixture:
            # ALTER PASSWORD alone does not revoke already-authenticated sessions.
            held = {role: original(target) for role, target in old.items()}
            held_pids = {role: conn.info.backend_pid for role, conn in held.items()}
            baseline_pids = pids()
            assert all(baseline_pids[role] == pool_pids[role] | {held_pids[role]} for role in ROLES)
            with original(admin, autocommit=True) as control:
                assert control.execute("SHOW log_statement").fetchone() == ("none",)
                for role, user in ROLES.items():
                    # psycopg SQL composition, no plaintext secret in output.
                    control.execute(
                        sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                            sql.Identifier(user), sql.Literal(replacements[role])
                        )
                    )
                    assert control.execute(
                        "SELECT rolpassword LIKE 'SCRAM-SHA-256$%%' "
                        "FROM pg_authid WHERE rolname=%s",
                        (user,),
                    ).fetchone() == (True,)
            for role, conn in held.items():
                rejected_login(old[role])
                assert conn.execute("SELECT 1").fetchone() == (1,)
                with original(new[role], connect_timeout=3) as probe:
                    assert probe.execute("SELECT current_database(),session_user").fetchone() == (
                        DBS[role],
                        ROLES[role],
                    )
            await fresh(client, 1)
            assert pids() == baseline_pids
            record(
                "password_only_negative_control",
                old_new_logins_denied=2,
                new_logins_ok=2,
                retained_direct_sql=2,
                retained_pool_http=200,
                original_pool_pids=True,
            )

            async with client.stream("GET", PATH + "stream") as response:
                assert response.status_code == 200
                lines = response.aiter_lines()
                assert await event(lines) == ("ready", META)
                append(2)
                await delta(lines, 2)
                baseline = audit()
                # Keep a genuinely uncommitted identity mutation across the fence.
                revoke(held["identity"], spare[0])
                assert (
                    held["identity"]
                    .execute(
                        "SELECT revoked_at FROM identity.web_sessions WHERE session_hash=%s",
                        (digest(spare[0]),),
                    )
                    .fetchone()[0]
                    is not None
                )
                assert session_state() == session_baseline
                fence.closed = True
                began = time.monotonic()
                await unavailable(client, 503, fenced=True)
                await unavailable(invalid, 503, fenced=True)
                # Non-pooled routes also cannot pass this fixture gate.
                denied(await client.get("/api/v1/system/health"), 503, fenced=True)
                assert fence.denied == 7
                # Only these exact disposable role/backend IDs are targeted.
                with original(admin, autocommit=True) as control:
                    targets = pids()
                    assert targets == baseline_pids
                    for role, pidset in targets.items():
                        for pid in pidset:
                            assert control.execute(
                                "SELECT pg_terminate_backend(pid,3000) FROM pg_stat_activity "
                                "WHERE pid=%s AND usename=%s AND datname=%s",
                                (pid, ROLES[role], DBS[role]),
                            ).fetchone() == (True,)
                for conn in held.values():
                    try:
                        conn.execute("SELECT 1")
                        raise AssertionError("old held connection survived termination")
                    except psycopg.OperationalError:
                        pass
                    finally:
                        conn.close()
                await terminal(lines)
                terminal_s = time.monotonic() - began
                await unavailable(client, 503, fenced=True)
            await stop(server, task)
            assert app.state.bff_pool is None and all(p.closed for p in pool._pools.values())
            await wait(lambda: not any(pids().values()))
            for role, target in old.items():
                try:
                    with pool.lease(role, target):
                        raise AssertionError("old pool admitted new loan")
                except PoolClosed:
                    pass
                rejected_login(target)
            assert session_state() == session_baseline and audit() == baseline
            record(
                "fence_terminate_drain",
                fenced_requests=fence.denied,
                terminated=sum(map(len, targets.values())),
                terminal_eof=True,
                old_pool_closed=True,
                old_db_sessions=0,
                pending_revoke_rolled_back=True,
                seconds=terminal_s,
            )

        # Incorrect configuration must not expose a partially opened pool.
        for name, dsns in (
            ("all_old", old),
            (
                "mixed_new_identity_old_reader",
                {"identity": new["identity"], "market_read": old["market_read"]},
            ),
        ):
            config(dsns)
            failed = create_app()
            began = time.monotonic()
            try:
                async with failed.router.lifespan_context(failed):
                    raise AssertionError("invalid credential startup succeeded")
            except RuntimeError as exc:
                assert str(exc) == "BFF pool startup failed"
            assert failed.state.bff_pool is None
            await wait(lambda: not any(pids().values()))
            record(
                "invalid_startup",
                configuration=name,
                rejected=True,
                db_sessions=0,
                seconds=time.monotonic() - began,
            )

        config(new)
        new_app, new_fence, new_server, new_task, new_origin = await start(closed=True)
        new_pool = new_app.state.bff_pool
        assert new_pool is not pool
        assert all(len(values) == 1 for values in pids().values())
        assert all(not pids()[role] & baseline_pids[role] for role in ROLES)
        for role, target in old.items():
            rejected_login(target)
            try:
                with new_pool.lease(role, target):
                    raise AssertionError("new pool accepted obsolete DSN")
            except psycopg.OperationalError as exc:
                assert str(exc) == "BFF pool authority configuration changed"
            with new_pool.lease(role, new[role]) as conn:
                assert conn.info.transaction_status == TransactionStatus.IDLE
                assert conn.execute("SELECT current_database(),session_user").fetchone() == (
                    DBS[role],
                    ROLES[role],
                )
        async with clients(new_origin, good) as client, clients(new_origin, bad) as invalid:
            await unavailable(client, 503, fenced=True)
            assert audit() == baseline and session_state() == session_baseline
            new_fence.closed = False
            await fresh(client, 2)
            await unavailable(invalid, 401)
            async with client.stream(
                "GET", PATH + "stream", headers={"Last-Event-ID": "obsolete"}
            ) as response:
                assert response.status_code == 200
                lines = response.aiter_lines()
                assert await event(lines) == ("ready", META)
                append(3)
                await delta(lines, 3)
            await fresh(client, 3)
            await unavailable(invalid, 401)
            async with clients(new_origin, spare) as restored:
                await fresh(restored, 3)
            audit()
            assert session_state() == session_baseline
        await stop(new_server, new_task)
        assert new_app.state.bff_pool is None and all(p.closed for p in new_pool._pools.values())
        await wait(lambda: not any(pids().values()))
        assert all(live._connections.acquire(blocking=False) for _ in range(8))
        assert not live._connections.acquire(blocking=False)
        for _ in range(8):
            live._connections.release()
        assert fallback == 0
        record(
            "new_credentials_recovery",
            new_pool=True,
            new_physical_pids=True,
            old_dsn_rejected=2,
            old_login_denied=2,
            fresh_version=3,
            revoked_401=True,
            spare_rollback=True,
            exact_invalidation=True,
            db_sessions=0,
            permits=8,
        )
    finally:
        for conn in held.values():
            conn.close()
        try:
            for server, task in servers:
                await stop(server, task)
        finally:
            psycopg.connect = original
            logging.getLogger("psycopg.pool").removeHandler(log_audit)
            logging.getLogger("autoaxe").removeHandler(log_audit)
    assert len(cases) == 5
    emit(
        "R15_ROTATION_RESULT",
        {
            "passed": True,
            "cases": len(cases),
            "ledger": len(ids),
            "db_sessions": 0,
            "permits": 8,
            "fallback_attempts": fallback,
            "production_fence_verified": False,
        },
    )


if __name__ == "__main__":
    if os.environ.get(OPT_IN) != "1":
        raise SystemExit("explicit disposable fixture opt-in required")
    if sys.argv[1:] == ["--worker"]:
        asyncio.run(worker())
    elif not sys.argv[1:]:
        host()
    else:
        raise SystemExit("unexpected arguments")

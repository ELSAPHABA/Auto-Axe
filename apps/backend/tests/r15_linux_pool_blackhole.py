"""Established-flow payload blackhole deadline verification (disposable PG17).

The relay ACKs TCP on both sides but discards selected application bytes.
This is NOT a packet-level network partition or a test of TCP retransmission.
Only the selected existing flow is impaired. New flows may authenticate;
rescue is failure containment only, never the cause of a passing response.
"""

import asyncio
import os
import secrets
import subprocess
import sys
import time
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore, Event

from r15_linux_pool_benchmark import IMAGE, PG, ROOT, WHEEL, docker, emit, verified_wheel
from r15_linux_pool_recovery import ReaderLink

OPT_IN = "AUTOAXE_R15_POOL_BLACKHOLE"
PATH = "/api/v1/dashboard/authorized/"
META = {"schema_version": 1, "mode": "market_read"}
ROLES = {"identity": "autoaxe_app_runtime", "market_read": "autoaxe_market_read"}


def host(*, lease_checks=False):
    for image in (IMAGE, PG):
        docker("image", "inspect", image, "--format", "{{.Id}} {{.Os}} {{.Architecture}}")
    emit("R15_BLACKHOLE_WHEEL", verified_wheel())
    tag = "r15-pool-blackhole-" + secrets.token_hex(5)
    net, pg, runner = (tag + suffix for suffix in ("-net", "-pg", "-runner"))
    env = {**os.environ, "POSTGRES_PASSWORD": secrets.token_urlsafe(32)}
    docker("network", "create", "--internal", net)
    pg_id = None
    try:
        assert (
            docker(
                "network",
                "inspect",
                net,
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
            net,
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
            net,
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
            "/fixture/backend/tests/r15_linux_pool_blackhole.py",
            "--lease-worker" if lease_checks else "--worker",
            env=env,
            timeout=150,
        )
        # Do not emit the raw PG log (which may include SQL/fixture secrets).
        if not lease_checks:
            logs = docker("logs", pg_id, capture_output=True, text=True)
            timeout_count = (logs.stdout + logs.stderr).count(
                "canceling statement due to statement timeout"
            )
            assert timeout_count >= 1, "server statement timeout not corroborated"
            emit("R15_BLACKHOLE_HOST", {"server_statement_timeout_count": timeout_count})
    finally:
        subprocess.run(["docker", "rm", "-f", runner], capture_output=True, timeout=30)
        if pg_id is not None:
            docker("rm", "-fv", pg_id)
        docker("network", "rm", net)


class BlackholeLink(ReaderLink):
    """Independent relay, keeps both established sockets open while dropping bytes."""

    def __init__(self):
        super().__init__()
        self.accepted = dict.fromkeys(("forward", "both", "response"), 0)
        self.dropped = {"up": 0, "down": 0}
        self.closed_flows = 0
        self.fault_tasks = set()

    async def handle(self, incoming, downstream):
        task = asyncio.current_task()
        self.tasks.add(task)
        self.writers.add(downstream)
        self.accepted[self.mode] += 1
        upstream = None
        pumps = []
        try:
            outgoing, upstream = await asyncio.wait_for(
                asyncio.open_connection("fixture-pg", 5432), 3
            )
            self.writers.add(upstream)

            async def pump(reader, writer, direction):
                while data := await reader.read(65536):
                    if task in self.fault_tasks and (
                        self.mode == "both" or (self.mode == "response" and direction == "down")
                    ):
                        self.dropped[direction] += len(data)
                        continue
                    self.bytes += len(data)
                    writer.write(data)
                    await writer.drain()

            pumps = [
                asyncio.create_task(pump(incoming, upstream, "up")),
                asyncio.create_task(pump(outgoing, downstream, "down")),
            ]
            await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
        except (OSError, TimeoutError):
            pass
        finally:
            for pump in pumps:
                pump.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)
            for writer in (upstream, downstream):
                if writer is not None:
                    self.writers.discard(writer)
                    writer.close()
                    with suppress(OSError, TimeoutError):
                        await asyncio.wait_for(writer.wait_closed(), 2)
            self.tasks.discard(task)
            self.closed_flows += 1

    async def blackhole(self, mode):
        assert mode in ("both", "response") and self.mode == "forward"
        assert len(self.tasks) == 1 and len(self.writers) == 2
        self.mode = mode
        self.fault_tasks = set(self.tasks)
        self.dropped = {"up": 0, "down": 0}
        return await self.stats()

    async def stats(self):
        return {
            "mode": self.mode,
            "dropped": dict(self.dropped),
            "closed": self.closed_flows,
            "accepted": sum(self.accepted.values()),
            "flows": len(self.tasks),
            "sockets": len(self.writers),
            "closing": sum(w.is_closing() for w in self.writers),
            "fault_flows": len(self.tasks & self.fault_tasks),
        }

    async def restore(self):
        # Never resume a corrupted old stream. The driver must have already
        # closed it before the transport is restored for another fault.
        assert not self.tasks & self.fault_tasks
        self.mode = "forward"
        self.fault_tasks.clear()

    async def rescue(self):
        # Explicit containment, not autonomous application recovery.
        # Drop old stream bytes permanently; never resume forwarding them.
        for writer in tuple(self.writers):
            self.abort(writer, True)
        self.mode = "forward"
        self.fault_tasks.clear()


async def worker():
    import httpx
    import psycopg
    import psycopg_pool
    import uvicorn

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
    owner = issuer + "|pool-blackhole-owner"
    os.environ["AUTOAXE_OWNER_SUBJECT_REF"] = owner
    live._connections = BoundedSemaphore(8)
    original = psycopg.connect
    admin = psycopg.conninfo.make_conninfo(
        host="fixture-pg", port=5432, dbname="postgres", user="fixture_admin", password=password
    )
    passwords = provision(admin, ROOT / "alembic.ini")

    def dsn(db, role, **options):
        return psycopg.conninfo.make_conninfo(
            host="fixture-pg", port=5432, dbname=db, user=role, password=passwords[role], **options
        )

    identity = dsn("autoaxe_app", ROLES["identity"])
    direct_reader = dsn("autoaxe_market", ROLES["market_read"])
    writer = dsn("autoaxe_market", "autoaxe_market_runtime")
    with original(admin, dbname="autoaxe_market") as conn:
        set_permission(
            conn,
            "yfinance",
            approved=True,
            fetch=True,
            storage=True,
            redistribution=False,
            trading=False,
            evidence="disposable blackhole fixture",
        )
    with original(admin, dbname="autoaxe_app") as conn:
        conn.execute(
            "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
            "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
            (owner,),
        )
    with original(identity) as conn:
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        good, good_csrf = create_session(conn, owner, issuer, now + timedelta(hours=1))
        bad, bad_csrf = create_session(conn, owner, issuer, now + timedelta(hours=1))
        revoke(conn, bad)
    stamp = min(now, datetime.now(UTC)) - timedelta(seconds=10)
    ids = []

    def append(version):
        with original(writer) as conn:
            item = Candidate(
                "VIX", "pool-blackhole-vix", f"{20 + version}.125", stamp, stamp, stamp
            )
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
            assert [(v, r, oid, str(val)) for v, r, oid, val in rows] == [
                (i, i, oid, f"{20 + i}.125") for i, oid in enumerate(ids, 1)
            ]
            assert conn.execute(
                "SELECT revision,observation_id::text FROM market.source_events "
                "WHERE series_id='VIX' ORDER BY revision"
            ).fetchall() == list(enumerate(ids, 1))
            assert conn.execute(
                "SELECT version FROM market.series_versions WHERE series_id='VIX'"
            ).fetchone() == (len(ids),)
            assert conn.execute(
                "SELECT aggregate_version,observation_id::text "
                "FROM market.latest_observations WHERE series_id='VIX'"
            ).fetchone() == (len(ids), ids[-1])
            rows = conn.execute(
                "SELECT aggregate_version,event_type,envelope FROM ops.outbox "
                "WHERE aggregate_type='market_series' AND aggregate_id='VIX' "
                "ORDER BY aggregate_version"
            ).fetchall()
            assert len(rows) == len(ids)
            for i, (v, event, envelope) in enumerate(rows, 1):
                assert (v, event) == (i, "market.observation.recorded")
                assert (
                    envelope["aggregate_version"] == i
                    and envelope["payload"]["observation_id"] == ids[i - 1]
                )

    append(1)
    relay = BlackholeLink()
    # TCP_USER_TIMEOUT and keepalive enabled in fixture reader DSN to show
    # they do not detect this ACKing relay's application-level response loss.
    port = await relay.start()
    reader = psycopg.conninfo.make_conninfo(
        direct_reader,
        host="127.0.0.1",
        port=port,
        tcp_user_timeout=3000,
        keepalives=1,
        keepalives_idle=2,
        keepalives_interval=1,
        keepalives_count=2,
    )
    os.environ.update(
        AUTOAXE_APP_RUNTIME_DSN=identity,
        AUTOAXE_MARKET_READ_DSN=reader,
        AUTOAXE_BFF_POOL_ENABLED="true",
        AUTOAXE_BFF_POOL_MIN_SIZE="1",
        AUTOAXE_BFF_POOL_MAX_SIZE="1",
        AUTOAXE_BFF_POOL_MAX_WAITING="1",
        AUTOAXE_BFF_POOL_ACQUIRE_TIMEOUT="2",
    )
    private = [
        password,
        *passwords.values(),
        admin,
        identity,
        reader,
        direct_reader,
        writer,
        owner,
        good,
        bad,
        good_csrf,
        bad_csrf,
        digest(good),
        digest(bad),
    ]

    def safe(value):
        assert not any(item in value for item in private), "private fixture data leaked"

    fallback = 0

    def no_fallback(conninfo="", *args, **kwargs):
        nonlocal fallback
        if conninfo in (identity, reader, direct_reader):
            fallback += 1
            raise AssertionError("unexpected direct authority connection")
        return original(conninfo, *args, **kwargs)

    def state(role):
        with original(admin, autocommit=True) as conn:
            return dict(
                conn.execute(
                    "SELECT pid,state FROM pg_stat_activity WHERE usename=%s", (ROLES[role],)
                ).fetchall()
            )

    def cluster():
        with original(admin) as conn:
            return conn.execute("SELECT pg_postmaster_start_time()").fetchone()[0]

    initial_cluster = cluster()

    async def wait(predicate, seconds=10):
        async with asyncio.timeout(seconds):
            while not predicate():
                await asyncio.sleep(0.05)

    async def relay_wait(direction):
        async with asyncio.timeout(6):
            while True:
                stats = await relay.call(relay.stats())
                if stats["dropped"][direction] > 0:
                    return stats
                await asyncio.sleep(0.05)

    def unchanged(before, after):
        assert after["closed"] == before["closed"] and after["accepted"] == before["accepted"]
        assert after["flows"] == 1 and after["sockets"] == 2 and after["closing"] == 0

    async def autonomous_close(before, pid):
        async with asyncio.timeout(3):
            while True:
                stats = await relay.call(relay.stats())
                if (
                    stats["fault_flows"] == 0
                    and stats["closed"] > before["closed"]
                    and pid not in state("market_read")
                ):
                    return stats
                await asyncio.sleep(0.02)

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
    task = asyncio.create_task(server.serve())
    cases = []
    pending = []

    def record(case, **detail):
        cases.append(case)
        emit("R15_BLACKHOLE_CASE", {"case": case, **detail})

    try:
        await wait(lambda: server.started, 20)
        pool = api.state.bff_pool
        assert pool is not None and api.state.bff_pool_enabled
        origin = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"

        async def event(lines):
            async with asyncio.timeout(20):
                async for line in lines:
                    if line:
                        assert line.startswith("event: ")
                        data = await anext(lines)
                        safe(data)
                        assert data.startswith("data: ")
                        return line[7:], __import__("json").loads(data[6:])
            raise AssertionError("unexpected SSE EOF")

        async def terminal(lines):
            while True:
                name, payload = await event(lines)
                if name == "resync":
                    assert payload == {"reason": "authority_unavailable"}
                    break
                assert (name, payload) == ("heartbeat", META)
            assert [line async for line in lines] == [""]

        def denied(response, status):
            safe(response.text)
            assert (
                response.status_code == status and response.headers["cache-control"] == "no-store"
            )
            assert (
                set(response.json()) == {"error"}
                and response.json()["error"]["code"] == f"HTTP_{status}"
            )

        async def fresh(client, version):
            async with asyncio.timeout(15):
                while True:
                    response = await client.get(PATH + "snapshot")
                    if response.status_code == 503:
                        denied(response, 503)
                        await asyncio.sleep(0.1)
                        continue
                    assert (
                        response.status_code == 200
                        and response.headers["cache-control"] == "no-store"
                    )
                    safe(response.text)
                    assert response.json()["meta"]["versions"]["VIX"] == version
                    point = next(p for p in response.json()["data"] if p["series_id"] == "VIX")
                    assert point["value"] == f"{20 + version}.125"
                    break
            response = await client.get(PATH + "market/VIX")
            assert response.status_code == 200
            safe(response.text)
            (row,) = response.json()["data"]
            assert (row["revision"], row["value"]) == (version, f"{20 + version}.125")

        async def unrelated(invalid, identity_before, version):
            denied(await invalid.get(PATH + "snapshot"), 401)
            assert state("identity") == identity_before and cluster() == initial_cluster
            with original(direct_reader) as conn:
                assert conn.execute("SELECT 1").fetchone() == (1,)
            append(version)
            audit()

        async with (
            httpx.AsyncClient(
                base_url=origin, trust_env=False, timeout=25, cookies={"__Host-autoaxe-sid": good}
            ) as client,
            httpx.AsyncClient(
                base_url=origin, trust_env=False, timeout=25, cookies={"__Host-autoaxe-sid": bad}
            ) as invalid,
        ):
            await fresh(client, 1)
            old_identity = state("identity")
            (pid,) = state("market_read")
            async with client.stream("GET", PATH + "stream") as response:
                assert response.status_code == 200
                lines = response.aiter_lines()
                assert await event(lines) == ("ready", META)
                before = await relay.call(relay.blackhole("both"))
                terminal_task = asyncio.create_task(terminal(lines))
                pending.append(terminal_task)
                try:
                    await relay_wait("up")
                    began = time.monotonic()
                    assert pool._pools["market_read"].get_stats()["pool_available"] == 0
                    queued_at = time.monotonic()
                    denied(await client.get(PATH + "snapshot"), 503)
                    queue_s = time.monotonic() - queued_at
                    await unrelated(invalid, old_identity, 2)
                    assert not terminal_task.done() and pid in state("market_read")
                    after = await relay.call(relay.stats())
                    unchanged(before, after)
                    assert after["dropped"]["up"] > 0 and after["dropped"]["down"] == 0
                    assert pool._pools["market_read"].get_stats()["pool_available"] == 0
                    await asyncio.wait_for(asyncio.shield(terminal_task), 8)
                    elapsed = time.monotonic() - began
                    assert 4.5 <= elapsed <= 7.5
                    await autonomous_close(before, pid)
                    record(
                        "established_bidirectional",
                        deadline_met=True,
                        terminal_seconds=elapsed,
                        queued_http_503_seconds=queue_s,
                        dropped=after["dropped"],
                        same_pid=True,
                        sockets_open=True,
                        writer_committed=True,
                        revoked_401=True,
                        tcp_user_timeout_ms=3000,
                        autonomous_discard=True,
                    )
                    await relay.call(relay.restore())
                finally:
                    if not terminal_task.done():
                        await relay.call(relay.rescue())
                        await asyncio.wait_for(asyncio.shield(terminal_task), 8)
            await fresh(client, 2)
            assert pid not in state("market_read") and api.state.bff_pool is pool
            record(
                "bidirectional_recovery",
                terminal_eof=True,
                fresh_version=2,
                new_reader=True,
            )

            # Actual SQL gets to PG, which enforces its 5s statement_timeout.
            # Only the response is lost; verify aborted transaction remains at
            # the original PID while the HTTP request still waits for bytes.
            (pid,) = state("market_read")
            with (
                original(admin, dbname="autoaxe_market") as blocker,
                original(admin, autocommit=True) as control,
            ):
                blocker.execute("SET LOCAL statement_timeout='5s'")
                blocker.execute("LOCK TABLE catalog.series IN ACCESS EXCLUSIVE MODE")
                request = asyncio.create_task(client.get(PATH + "market/VIX"))
                pending.append(request)
                try:
                    await wait(
                        lambda: (
                            control.execute(
                                "SELECT count(*) FROM pg_stat_activity WHERE pid=%s "
                                "AND usename=%s AND state='active' AND wait_event_type='Lock' "
                                "AND %s=ANY(pg_blocking_pids(pid))",
                                (pid, ROLES["market_read"], blocker.info.backend_pid),
                            ).fetchone()
                            == (1,)
                        ),
                        2,
                    )
                    before = await relay.call(relay.blackhole("response"))
                    began = time.monotonic()
                    await relay_wait("down")
                    await wait(
                        lambda: state("market_read").get(pid) == "idle in transaction (aborted)", 2
                    )
                    server_timeout_s = time.monotonic() - began
                    assert not request.done()
                    blocker.rollback()
                    await unrelated(invalid, old_identity, 3)
                    after = await relay.call(relay.stats())
                    assert after["dropped"]["down"] > 0
                    denied(await asyncio.wait_for(asyncio.shield(request), 8), 503)
                    elapsed = time.monotonic() - began
                    assert server_timeout_s <= elapsed <= 7.5
                    await autonomous_close(before, pid)
                    record(
                        "established_response_loss",
                        deadline_met=True,
                        http_503_seconds=elapsed,
                        server_aborted_seconds=server_timeout_s,
                        server_state="idle in transaction (aborted)",
                        dropped=after["dropped"],
                        sockets_open=True,
                        same_pid=True,
                        writer_committed=True,
                        revoked_401=True,
                        tcp_user_timeout_ms=3000,
                        autonomous_discard=True,
                    )
                    await relay.call(relay.restore())
                finally:
                    blocker.rollback()
                    if not request.done():
                        await relay.call(relay.rescue())
                        denied(await asyncio.wait_for(asyncio.shield(request), 8), 503)
            await fresh(client, 3)
            assert pid not in state("market_read") and api.state.bff_pool is pool
            async with client.stream(
                "GET", PATH + "stream", headers={"Last-Event-ID": "obsolete"}
            ) as response:
                assert response.status_code == 200
                lines = response.aiter_lines()
                assert await event(lines) == ("ready", META)
                append(4)
                async with asyncio.timeout(10):
                    while True:
                        name, payload = await event(lines)
                        if name == "market.invalidate":
                            assert payload == {
                                **META,
                                "aggregate_id": "VIX",
                                "aggregate_version": 4,
                                "event_type": "market.observation.recorded",
                            }
                            break
                        assert (name, payload) == ("heartbeat", META)
            await fresh(client, 4)
            denied(await invalid.get(PATH + "snapshot"), 401)
            assert cluster() == initial_cluster
            audit()
            record(
                "response_loss_recovery",
                http_503=True,
                fresh_version=4,
                exact_invalidation=True,
                new_reader=True,
            )
        server.should_exit = True
        await asyncio.wait_for(asyncio.shield(task), 12)
        assert api.state.bff_pool is None and all(p.closed for p in pool._pools.values())
        await wait(lambda: not state("identity") and not state("market_read"))
        assert all(live._connections.acquire(blocking=False) for _ in range(8))
        assert not live._connections.acquire(blocking=False)
        for _ in range(8):
            live._connections.release()
        assert fallback == 0 and len(cases) == 4
    finally:
        # Rescue before awaiting any task: canceling an async waiter alone
        # cannot stop an already-running synchronous psycopg call.
        await relay.call(relay.rescue())
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), 12)
        server.should_exit = True
        try:
            await asyncio.wait_for(asyncio.shield(task), 15)
        finally:
            psycopg.connect = original
            await relay.close()
    emit(
        "R15_BLACKHOLE_RESULT",
        {
            "diagnostic_completed": True,
            "autonomous_deadline_passed": True,
            "cases": len(cases),
            "ledger": len(ids),
            "db_sessions": 0,
            "permits": 8,
            "fallback_attempts": fallback,
            "relay_tasks": len(relay.tasks),
            "explicit_rescue_required": False,
        },
    )


async def lease_worker():
    """Real transaction/cleanup failures at the bounded driver wait boundary."""
    import psycopg
    import psycopg_pool
    from psycopg.pq import TransactionStatus

    import autoaxe
    from autoaxe.infrastructure.bff_pool import IO_WAIT_SECONDS, BffPool
    from autoaxe.infrastructure.config import Settings
    from autoaxe.infrastructure.db_bootstrap import provision
    from autoaxe.infrastructure.sessions import create_session, digest, revoke

    assert sys.platform.startswith("linux") and not Path("/var/run/docker.sock").exists()
    assert Path(autoaxe.__file__).resolve().is_relative_to(ROOT / "src")
    assert psycopg.__version__ == "3.3.9"
    assert psycopg_pool.__version__ == verified_wheel()["version"]
    assert str(ROOT / WHEEL) in psycopg_pool.__file__
    password = os.environ.pop("POSTGRES_PASSWORD")
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            del os.environ[key]
    os.environ.update(AUTOAXE_DISPOSABLE_DB="true", PGCONNECT_TIMEOUT="5")
    original = psycopg.connect
    admin = psycopg.conninfo.make_conninfo(
        host="fixture-pg", port=5432, dbname="postgres", user="fixture_admin", password=password
    )
    passwords = provision(admin, ROOT / "alembic.ini")

    def dsn(db, role):
        return psycopg.conninfo.make_conninfo(
            host="fixture-pg", port=5432, dbname=db, user=role, password=passwords[role]
        )

    direct = dsn("autoaxe_app", ROLES["identity"])
    reader = dsn("autoaxe_market", ROLES["market_read"])
    owner = "https://idp.example.test/realms/fixture|pool-io-lease-owner"
    issuer = "https://idp.example.test/realms/fixture"
    with original(admin, dbname="autoaxe_app") as conn:
        conn.execute(
            "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
            "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
            (owner,),
        )
    with original(direct) as conn:
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        sessions = [
            create_session(conn, owner, issuer, now + timedelta(hours=1))[0] for _ in range(4)
        ]
    relay = BlackholeLink()
    identity = psycopg.conninfo.make_conninfo(direct, host="127.0.0.1", port=await relay.start())
    os.environ.update(
        AUTOAXE_BFF_POOL_ENABLED="true",
        AUTOAXE_BFF_POOL_MIN_SIZE="1",
        AUTOAXE_BFF_POOL_MAX_SIZE="1",
        AUTOAXE_BFF_POOL_MAX_WAITING="1",
        AUTOAXE_BFF_POOL_ACQUIRE_TIMEOUT="2",
    )
    pool = BffPool(Settings(), identity, reader)
    pending = []
    release = Event()
    cases = []

    def revoked(sid):
        with original(admin, dbname="autoaxe_app") as conn:
            return conn.execute(
                "SELECT revoked_at FROM identity.web_sessions WHERE session_hash=%s", (digest(sid),)
            ).fetchone()[0]

    def pids(role):
        with original(admin) as conn:
            return {
                row[0]
                for row in conn.execute(
                    "SELECT pid FROM pg_stat_activity WHERE usename=%s", (ROLES[role],)
                ).fetchall()
            }

    async def wait(predicate, timeout=3):
        async with asyncio.timeout(timeout):
            while not predicate():
                await asyncio.sleep(0.02)

    class PrimaryRollback(Exception):
        pass

    try:
        await asyncio.to_thread(pool.open)
        for case, sid in zip(
            ("commit_response", "commit_request", "rollback_response", "reset_response"),
            sessions,
            strict=True,
        ):
            ready = Event()
            release = Event()
            detail = {"body_count": 0}

            def operation(case=case, sid=sid, ready=ready, release=release, detail=detail):
                try:
                    with pool.lease("identity", identity) as conn:
                        detail["conn"] = conn
                        detail["pid"] = conn.info.backend_pid
                        detail["body_count"] += 1
                        revoke(conn, sid)
                        if case == "reset_response":
                            # Deliberately commit before injecting at reset, so
                            # the lease's automatic commit is a local IDLE no-op.
                            conn.execute("SET application_name='r15_reset_fixture'")
                            conn.commit()
                            assert conn.info.transaction_status == TransactionStatus.IDLE
                        ready.set()
                        assert release.wait(10), "fixture release deadline"
                        if case == "rollback_response":
                            raise PrimaryRollback("fixture primary")
                except (psycopg.OperationalError, PrimaryRollback) as exc:
                    return type(exc).__name__, str(exc)
                raise AssertionError("faulted lease returned success")

            future = asyncio.create_task(asyncio.to_thread(operation))
            pending.append(future)
            try:
                await wait(ready.is_set)
                pid = detail["pid"]
                assert pids("identity") == {pid}
                assert (revoked(sid) is not None) is (case == "reset_response")
                mode = "both" if case == "commit_request" else "response"
                before = await relay.call(relay.blackhole(mode))
                began = time.monotonic()
                release.set()
                async with asyncio.timeout(3):
                    while True:
                        mid = await relay.call(relay.stats())
                        if mid["dropped"]["up" if mode == "both" else "down"]:
                            break
                        await asyncio.sleep(0.02)
                assert mid["fault_flows"] == 1 and mid["sockets"] == 2 and not future.done()
                # The server committed even though the acknowledgement is lost.
                # For request loss and rollback it must not have committed.
                if case == "commit_response":
                    await wait(lambda sid=sid: revoked(sid) is not None)
                outcome = await asyncio.wait_for(asyncio.shield(future), IO_WAIT_SECONDS + 3)
                elapsed = time.monotonic() - began
                assert IO_WAIT_SECONDS - 0.5 <= elapsed <= IO_WAIT_SECONDS + 2
                assert detail["conn"].closed and detail["body_count"] == 1
                expected = {
                    "commit_response": ("OperationalError", "BFF pool I/O deadline exceeded"),
                    "commit_request": ("OperationalError", "BFF pool I/O deadline exceeded"),
                    "rollback_response": ("PrimaryRollback", "fixture primary"),
                    "reset_response": ("OperationalError", "BFF pool reset failed"),
                }[case]
                assert outcome == expected
                async with asyncio.timeout(3):
                    while True:
                        after = await relay.call(relay.stats())
                        if not after["fault_flows"] and pid not in pids("identity"):
                            break
                        await asyncio.sleep(0.02)
                assert after["closed"] > before["closed"]
                committed = revoked(sid) is not None
                assert committed is (case in ("commit_response", "reset_response"))
                await relay.call(relay.restore())

                def healthy(pid=pid):
                    with pool.lease("identity", identity) as conn:
                        assert conn.info.backend_pid != pid
                        assert conn.info.transaction_status == TransactionStatus.IDLE
                        assert conn.execute("SELECT 1").fetchone() == (1,)

                await asyncio.to_thread(healthy)
                record = {
                    "case": case,
                    "seconds": elapsed,
                    "committed": committed,
                    "body_count": 1,
                    "autonomous_discard": True,
                    "new_pid": True,
                    "primary_preserved": case == "rollback_response",
                    "dropped": after["dropped"],
                }
                cases.append(record)
                emit("R15_LEASE_CASE", record)
            finally:
                release.set()
                if not future.done():
                    await relay.call(relay.rescue())
                    await asyncio.wait_for(asyncio.shield(future), 10)
        assert [revoked(sid) is not None for sid in sessions] == [True, False, False, True]
    finally:
        release.set()
        await relay.call(relay.rescue())
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), 12)
        try:
            await asyncio.to_thread(pool.close)
            await wait(lambda: not pids("identity") and not pids("market_read"))
        finally:
            await relay.close()
    assert len(cases) == 4
    emit(
        "R15_LEASE_RESULT",
        {
            "passed": True,
            "cases": len(cases),
            "db_sessions": 0,
            "relay_tasks": len(relay.tasks),
            "explicit_rescue_required": False,
        },
    )


if __name__ == "__main__":
    if os.environ.get(OPT_IN) != "1":
        raise SystemExit("explicit disposable fixture opt-in required")
    if sys.argv[1:] == ["--worker"]:
        asyncio.run(worker())
    elif sys.argv[1:] == ["--lease-worker"]:
        asyncio.run(lease_worker())
    elif sys.argv[1:] == ["--lease-checks"]:
        host(lease_checks=True)
    elif not sys.argv[1:]:
        host()
    else:
        raise SystemExit("unexpected arguments")

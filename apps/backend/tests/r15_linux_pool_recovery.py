"""Opt-in pooled PG17 backend termination, crash and reader TCP recovery.

The host accepts only a fixed two-message crash/start protocol from its own
runner. No Docker socket, published ports, host networking or production DSN.
"""

import asyncio
import json
import os
import queue
import secrets
import socket
import struct
import subprocess
import sys
import time
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore, Thread

from r15_linux_pool_benchmark import IMAGE, PG, ROOT, WHEEL, docker, emit, verified_wheel

OPT_IN = "AUTOAXE_R15_POOL_RECOVERY"
PATH = "/api/v1/dashboard/authorized/"
META = {"schema_version": 1, "mode": "market_read"}
ROLES = {"identity": "autoaxe_app_runtime", "market_read": "autoaxe_market_read"}


def inspect(name):
    return json.loads(docker("inspect", name, capture_output=True, text=True).stdout)[0]


def host():
    for image in (IMAGE, PG):
        docker("image", "inspect", image, "--format", "{{.Id}} {{.Os}} {{.Architecture}}")
    emit("R15_RECOVERY_WHEEL", verified_wheel())
    tag = "r15-pool-recovery-" + secrets.token_hex(5)
    net, pg, runner = (tag + suffix for suffix in ("-net", "-pg", "-runner"))
    env = {**os.environ, "POSTGRES_PASSWORD": secrets.token_urlsafe(32)}
    docker("network", "create", "--internal", net)
    pg_id = None
    proc = None
    try:
        assert json.loads(docker("network", "inspect", net, capture_output=True, text=True).stdout)[
            0
        ]["Internal"]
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
            assert time.monotonic() < deadline, "fixture startup deadline"
            time.sleep(0.3)
        initial = inspect(pg_id)
        assert initial["Id"] == pg_id and initial["Name"] == "/" + pg
        assert initial["State"]["Running"] and set(initial["NetworkSettings"]["Networks"]) == {net}
        assert docker("port", pg_id, capture_output=True, text=True).stdout.strip() == ""
        args = [
            "docker",
            "run",
            "--rm",
            "-i",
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
            "/fixture/backend/tests/r15_linux_pool_recovery.py",
            "--worker",
        ]
        proc = subprocess.Popen(
            args,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        lines = queue.Queue()

        def relay_output():
            for line in proc.stdout:
                lines.put(line.rstrip("\r\n"))
            lines.put(None)

        thread = Thread(target=relay_output, daemon=True)
        thread.start()
        stage = 0
        reports = []
        deadline = time.monotonic() + 240
        while True:
            remaining = deadline - time.monotonic()
            assert remaining > 0, "runner deadline"
            line = lines.get(timeout=remaining)
            if line is None:
                break
            print(line, flush=True)
            if line == "R15_RECOVERY_CONTROL crash":
                assert stage == 0
                current = inspect(pg_id)
                assert current["Name"] == "/" + pg and current["State"]["Running"]
                docker("kill", "--signal", "SIGKILL", pg_id)
                state = inspect(pg_id)["State"]
                assert not state["Running"] and state["ExitCode"] == 137 and not state["OOMKilled"]
                emit(
                    "R15_RECOVERY_HOST",
                    {"case": "crash", "id": pg_id[:12], "exit": 137, "oom": False},
                )
                stage = 1
                proc.stdin.write("crashed\n")
                proc.stdin.flush()
            elif line == "R15_RECOVERY_CONTROL restart":
                assert stage == 1 and not inspect(pg_id)["State"]["Running"]
                docker("start", pg_id)
                current = inspect(pg_id)
                assert current["Id"] == initial["Id"] and current["State"]["Running"]
                assert current["State"]["StartedAt"] != initial["State"]["StartedAt"]
                assert current["Mounts"] == initial["Mounts"]
                assert set(current["NetworkSettings"]["Networks"]) == {net}
                emit(
                    "R15_RECOVERY_HOST", {"case": "restart", "id": pg_id[:12], "same_mounts": True}
                )
                stage = 2
                proc.stdin.write("restarted\n")
                proc.stdin.flush()
            elif line.startswith("R15_RECOVERY_CONTROL "):
                raise AssertionError("unknown control message")
            elif line.startswith("R15_RECOVERY_RESULT "):
                reports.append(json.loads(line.split(" ", 1)[1]))
        assert proc.wait(timeout=10) == 0, "runner failed"
        assert stage == 2 and len(reports) == 1 and reports[0]["passed"] is True
        assert reports[0]["cases"] == 5 and reports[0]["db_sessions"] == 0
    finally:
        subprocess.run(["docker", "rm", "-f", runner], capture_output=True, timeout=30)
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        if pg_id is not None:
            docker("rm", "-fv", pg_id)
        docker("network", "rm", net)


class ReaderLink:
    """Linux-only loopback relay in its own loop; drop new startup bytes.

    Both fault modes cut existing forwarded sessions. Reset additionally uses
    Linux SO_LINGER(1,0); drop then blackholes NEW connections, not existing SQL.
    """

    def __init__(self):
        self.mode = "forward"
        self.accepted = dict.fromkeys(("forward", "reset", "drop"), 0)
        self.writers = set()
        self.tasks = set()
        self.bytes = 0

    async def call(self, operation):
        return await asyncio.wait_for(
            asyncio.wrap_future(asyncio.run_coroutine_threadsafe(operation, self.loop)), 8
        )

    async def start(self):
        self.loop = asyncio.SelectorEventLoop()
        self.thread = Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        return await self.call(self.listen())

    async def listen(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    @staticmethod
    def abort(writer, reset):
        if reset:
            writer.get_extra_info("socket").setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
            )
        writer.transport.abort()

    async def handle(self, incoming, downstream):
        task = asyncio.current_task()
        self.tasks.add(task)
        self.writers.add(downstream)
        mode = self.mode
        self.accepted[mode] += 1
        upstream = None
        pumps = []
        try:
            if mode == "reset":
                self.abort(downstream, True)
                return
            if mode == "drop":
                while await incoming.read(65536):
                    pass
                return
            outgoing, upstream = await asyncio.wait_for(
                asyncio.open_connection("fixture-pg", 5432), 3
            )
            self.writers.add(upstream)
            if self.mode != "forward":
                return

            async def pump(reader, writer):
                while data := await reader.read(65536):
                    self.bytes += len(data)
                    writer.write(data)
                    await writer.drain()

            pumps = [
                asyncio.create_task(pump(incoming, upstream)),
                asyncio.create_task(pump(outgoing, downstream)),
            ]
            await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
        except (OSError, TimeoutError):
            pass
        finally:
            for p in pumps:
                p.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)
            for writer in (upstream, downstream):
                if writer is not None:
                    self.writers.discard(writer)
                    writer.close()
                    with suppress(OSError, TimeoutError):
                        await asyncio.wait_for(writer.wait_closed(), 2)
            self.tasks.discard(task)

    async def change(self, mode):
        assert mode in self.accepted
        self.mode = mode
        if mode != "forward":
            for writer in tuple(self.writers):
                self.abort(writer, mode == "reset")

    async def finish(self):
        self.server.close()
        for writer in tuple(self.writers):
            writer.transport.abort()
        tasks = tuple(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)
        await self.server.wait_closed()
        assert not self.tasks and not self.writers

    async def close(self):
        try:
            await self.call(self.finish())
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            await asyncio.to_thread(self.thread.join, 5)
            assert not self.thread.is_alive()
            self.loop.close()


async def control_host(command, expected):
    print("R15_RECOVERY_CONTROL " + command, flush=True)
    assert (await asyncio.wait_for(asyncio.to_thread(sys.stdin.readline), 30)).strip() == expected


async def worker():
    import httpx
    import psycopg
    import psycopg_pool
    import uvicorn
    from psycopg.pq import TransactionStatus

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
    owner = issuer + "|pool-recovery-owner"
    os.environ["AUTOAXE_OWNER_SUBJECT_REF"] = owner
    live._connections = BoundedSemaphore(8)
    original = psycopg.connect
    admin = psycopg.conninfo.make_conninfo(
        host="fixture-pg", port=5432, dbname="postgres", user="fixture_admin", password=password
    )
    passwords = provision(admin, ROOT / "alembic.ini")

    def dsn(db, role, host="fixture-pg", port=5432):
        return psycopg.conninfo.make_conninfo(
            host=host, port=port, dbname=db, user=role, password=passwords[role]
        )

    identity = dsn("autoaxe_app", ROLES["identity"])
    writer = dsn("autoaxe_market", "autoaxe_market_runtime")
    direct_reader = dsn("autoaxe_market", ROLES["market_read"])
    with original(admin, dbname="autoaxe_market") as conn:
        set_permission(
            conn,
            "yfinance",
            approved=True,
            fetch=True,
            storage=True,
            redistribution=False,
            trading=False,
            evidence="disposable pool recovery fixture",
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
    # Fixed historical fixture stamp, not a modification of runtime PIT checks.
    stamp = min(now, datetime.now(UTC)) - timedelta(seconds=10)

    def append(conn, version, value=None):
        item = Candidate(
            "VIX", "pool-recovery-vix", value or f"{20 + version}.125", stamp, stamp, stamp
        )
        oid, revision, inserted = ingest(conn, item)
        assert (revision, inserted) == (version, True)
        assert ingest(conn, item) == (oid, version, False)
        return oid

    def commit(version):
        with original(writer) as conn:
            return append(conn, version)

    ids = [commit(1)]

    def ledger():
        with original(admin, dbname="autoaxe_market") as conn:
            queries = {
                "observations": "SELECT series_version,revision,observation_id::text,value "
                "FROM market.observations WHERE series_id='VIX' ORDER BY series_version",
                "events": "SELECT revision,observation_id::text,payload_hash "
                "FROM market.source_events WHERE series_id='VIX' ORDER BY revision",
                "head": "SELECT version FROM market.series_versions WHERE series_id='VIX'",
                "latest": "SELECT aggregate_version,observation_id::text "
                "FROM market.latest_observations WHERE series_id='VIX'",
                "outbox": "SELECT aggregate_version,event_type,envelope FROM ops.outbox "
                "WHERE aggregate_type='market_series' AND aggregate_id='VIX' "
                "ORDER BY aggregate_version",
            }
            return {key: conn.execute(sql).fetchall() for key, sql in queries.items()}

    def audit():
        data = ledger()
        n = len(ids)
        assert [(v, r, oid) for v, r, oid, _ in data["observations"]] == [
            (i, i, oid) for i, oid in enumerate(ids, 1)
        ]
        assert [(r, oid) for r, oid, _ in data["events"]] == list(enumerate(ids, 1))
        assert data["head"] == [(n,)] and data["latest"] == [(n, ids[-1])]
        assert len(data["outbox"]) == n
        for i, (v, event, envelope) in enumerate(data["outbox"], 1):
            assert v == i and event == "market.observation.recorded"
            assert (
                envelope["aggregate_version"] == i
                and envelope["payload"]["observation_id"] == ids[i - 1]
            )
        return data

    def cluster():
        with original(admin, autocommit=True, connect_timeout=2) as conn:
            return conn.execute(
                "SELECT system_identifier,pg_postmaster_start_time() FROM pg_control_system()"
            ).fetchone()

    def revoked_at():
        with original(admin, dbname="autoaxe_app") as conn:
            rows = dict(
                conn.execute(
                    "SELECT session_hash,revoked_at FROM identity.web_sessions "
                    "WHERE session_hash=ANY(%s)",
                    ([digest(good), digest(bad)],),
                ).fetchall()
            )
            assert rows[digest(good)] is None and rows[digest(bad)] is not None
            return rows[digest(bad)]

    revocation = revoked_at()
    before_cluster = cluster()
    with original(admin) as conn:
        for setting in ("fsync", "synchronous_commit", "full_page_writes"):
            assert conn.execute("SELECT current_setting(%s)", (setting,)).fetchone() == ("on",)

    relay = ReaderLink()
    reader = dsn("autoaxe_market", ROLES["market_read"], "127.0.0.1", await relay.start())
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
        writer,
        direct_reader,
        owner,
        good,
        bad,
        good_csrf,
        bad_csrf,
        digest(good),
        digest(bad),
    ]
    fallback = 0

    def no_fallback(conninfo="", *args, **kwargs):
        nonlocal fallback
        if conninfo in (identity, reader, direct_reader):
            fallback += 1
            raise AssertionError("unexpected direct authority connection")
        return original(conninfo, *args, **kwargs)

    def safe(value):
        assert not any(s in value for s in private), "private fixture data leaked"

    def pids(role):
        with original(admin, autocommit=True) as conn:
            return dict(
                conn.execute(
                    "SELECT pid,state FROM pg_stat_activity WHERE usename=%s", (ROLES[role],)
                ).fetchall()
            )

    async def wait(predicate, seconds=10):
        async with asyncio.timeout(seconds):
            while not (result := predicate()):
                await asyncio.sleep(0.05)
            return result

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

    def record(case, **detail):
        cases.append(case)
        emit("R15_RECOVERY_CASE", {"case": case, **detail})

    try:
        await wait(lambda: server.started, 20)
        pool = api.state.bff_pool
        assert pool is not None and api.state.bff_pool_enabled
        origin = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"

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

        async def terminal(lines):
            async with asyncio.timeout(15):
                while True:
                    name, payload = await event(lines)
                    if name == "resync":
                        assert payload == {"reason": "authority_unavailable"}
                        break
                    assert (name, payload) == ("heartbeat", META)
                assert [line async for line in lines] == [""]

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

        def denied(response, status):
            safe(response.text)
            assert (
                response.status_code == status and response.headers["cache-control"] == "no-store"
            )
            assert set(response.json()) == {"error"}
            assert response.json()["error"]["code"] == f"HTTP_{status}"
            assert response.json()["error"]["retryable"] is (status == 503)

        async def unavailable(client, status):
            durations = []
            for endpoint in ("snapshot", "market/VIX", "stream"):
                began = time.monotonic()
                async with client.stream("GET", PATH + endpoint) as response:
                    assert response.status_code == status
                    await response.aread()
                    denied(response, status)
                durations.append(round(time.monotonic() - began, 6))
            return durations

        async def fresh(client, version, recovering=False):
            began = time.monotonic()
            statuses = []
            async with asyncio.timeout(15):
                while True:
                    response = await client.get(PATH + "snapshot")
                    statuses.append(response.status_code)
                    if recovering and response.status_code == 503:
                        denied(response, 503)
                        await asyncio.sleep(0.1)
                        continue
                    assert response.status_code == 200
                    safe(response.text)
                    assert response.headers["cache-control"] == "no-store"
                    assert response.json()["meta"]["versions"]["VIX"] == version
                    point = next(p for p in response.json()["data"] if p["series_id"] == "VIX")
                    assert point["value"] == f"{20 + version}.125"
                    break
            response = await client.get(PATH + "market/VIX")
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            safe(response.text)
            (row,) = response.json()["data"]
            assert (row["revision"], row["value"]) == (version, f"{20 + version}.125")
            return {"seconds": time.monotonic() - began, "statuses": statuses}

        async with (
            httpx.AsyncClient(
                base_url=origin, trust_env=False, timeout=10, cookies={"__Host-autoaxe-sid": good}
            ) as client,
            httpx.AsyncClient(
                base_url=origin, trust_env=False, timeout=10, cookies={"__Host-autoaxe-sid": bad}
            ) as invalid,
        ):
            await fresh(client, 1)
            await unavailable(invalid, 401)
            for role, endpoint, db, table in (
                ("identity", "snapshot", "autoaxe_app", "identity.web_sessions"),
                ("market_read", "market/VIX", "autoaxe_market", "catalog.series"),
            ):
                (pid,) = pids(role)
                with (
                    original(admin, dbname=db) as blocker,
                    original(admin, autocommit=True) as control,
                ):
                    blocker.execute("SET LOCAL statement_timeout='5s'")
                    blocker.execute("LOCK TABLE " + table + " IN ACCESS EXCLUSIVE MODE")
                    pending_http = asyncio.create_task(client.get(PATH + endpoint))
                    try:
                        await wait(
                            lambda pid=pid, role=role: (
                                control.execute(
                                    "SELECT count(*) FROM pg_stat_activity WHERE pid=%s "
                                    "AND usename=%s AND state='active' AND wait_event_type='Lock' "
                                    "AND %s=ANY(pg_blocking_pids(pid))",
                                    (pid, ROLES[role], blocker.info.backend_pid),
                                ).fetchone()
                                == (1,)
                            ),
                            2,
                        )
                        began = time.monotonic()
                        assert control.execute(
                            "SELECT pg_terminate_backend(%s,3000)", (pid,)
                        ).fetchone() == (True,)
                        denied(await asyncio.wait_for(asyncio.shield(pending_http), 3), 503)
                        failed_s = time.monotonic() - began
                    finally:
                        blocker.rollback()
                        if not pending_http.done():
                            await asyncio.wait_for(asyncio.shield(pending_http), 8)
                recovery = await fresh(client, 1, recovering=True)
                assert pid not in pids(role) and len(pids(role)) == 1
                record(
                    "active_backend_terminate",
                    role=role,
                    observed_blocked=True,
                    failed_status=503,
                    failed_seconds=failed_s,
                    replaced=True,
                    recovery=recovery,
                )

            # Same app/pools survive full postmaster crash; keep actual pending
            # ledger mutations uncommitted across the host SIGKILL.
            async with client.stream("GET", PATH + "stream") as response:
                assert response.status_code == 200
                lines = response.aiter_lines()
                assert await event(lines) == ("ready", META)
                ids.append(commit(2))
                await delta(lines, 2)
                baseline = audit()
                pending = original(writer)
                try:
                    abandoned = append(pending, 3, "99.125")
                    assert pending.execute(
                        "SELECT version FROM market.series_versions WHERE series_id='VIX'"
                    ).fetchone() == (3,)
                    assert audit() == baseline
                    await control_host("crash", "crashed")
                    began = time.monotonic()
                    with suppress(psycopg.OperationalError):
                        pending.execute("SELECT 1")
                        raise AssertionError("unfinished writer survived server crash")
                    await terminal(lines)
                    crash_terminal = time.monotonic() - began
                    outage = await unavailable(client, 503)
                    await unavailable(invalid, 503)
                    for target in (identity, direct_reader):
                        try:
                            with original(target, connect_timeout=2):
                                raise AssertionError(
                                    "direct fixture authority reachable during crash"
                                )
                        except psycopg.OperationalError:
                            pass
                finally:
                    pending.close()
            began = time.monotonic()
            await control_host("restart", "restarted")
            async with asyncio.timeout(30):
                while True:
                    try:
                        after_cluster = cluster()
                        break
                    except psycopg.OperationalError:
                        await asyncio.sleep(0.2)
            ready_s = time.monotonic() - began
            assert after_cluster[0] == before_cluster[0] and after_cluster[1] > before_cluster[1]
            assert audit() == baseline and revoked_at() == revocation
            assert api.state.bff_pool is pool
            recovered = await fresh(client, 2, recovering=True)
            await unavailable(invalid, 401)
            async with client.stream(
                "GET", PATH + "stream", headers={"Last-Event-ID": "obsolete"}
            ) as response:
                assert response.status_code == 200
                lines = response.aiter_lines()
                assert await event(lines) == ("ready", META)
                ids.append(commit(3))
                assert ids[-1] != abandoned
                await delta(lines, 3)
            assert abandoned not in repr(audit())
            record(
                "same_container_crash_restart",
                terminal_seconds=crash_terminal,
                outage_seconds=outage,
                sql_ready_seconds=ready_s,
                recovery=recovered,
                same_pool=True,
                same_cluster=True,
                committed_intact=True,
                unfinished_absent=True,
                revoked_401=True,
            )

            for version, mode in ((4, "reset"), (5, "drop")):
                await fresh(client, version - 1)
                old_reader = set(pids("market_read"))
                old_identity = pids("identity")
                before_count = relay.accepted[mode]
                async with client.stream("GET", PATH + "stream") as response:
                    assert response.status_code == 200
                    lines = response.aiter_lines()
                    assert await event(lines) == ("ready", META)
                    began = time.monotonic()
                    await relay.call(relay.change(mode))
                    try:
                        await terminal(lines)
                        terminal_s = time.monotonic() - began
                        durations = await unavailable(client, 503)
                        assert relay.accepted[mode] > before_count
                        assert cluster() == after_cluster and pids("identity") == old_identity
                        await unavailable(invalid, 401)
                        with original(direct_reader) as conn:
                            assert conn.execute("SELECT 1").fetchone() == (1,)
                        ids.append(commit(version))
                        audit()
                    finally:
                        await relay.call(relay.change("forward"))
                recovery = await fresh(client, version, recovering=True)
                assert not old_reader & pids("market_read").keys()
                assert api.state.bff_pool is pool
                await unavailable(invalid, 401)
                record(
                    "reader_tcp_" + mode,
                    terminal_seconds=terminal_s,
                    outage_seconds=durations,
                    recovery=recovery,
                    accepted_fault=relay.accepted[mode] - before_count,
                    reader_replaced=True,
                    writer_committed=True,
                    identity_unchanged=True,
                    postmaster_unchanged=True,
                    revoked_401=True,
                )
            async with client.stream(
                "GET", PATH + "stream", headers={"Last-Event-ID": "obsolete"}
            ) as response:
                assert response.status_code == 200
                lines = response.aiter_lines()
                assert await event(lines) == ("ready", META)
                ids.append(commit(6))
                await delta(lines, 6)
            await fresh(client, 6)
            assert revoked_at() == revocation and cluster() == after_cluster
            audit()
            for role, target in (("identity", identity), ("market_read", reader)):
                with pool.lease(role, target) as conn:
                    assert conn.info.transaction_status == TransactionStatus.IDLE
                    assert conn.execute("SELECT 1").fetchone() == (1,)
        server.should_exit = True
        await asyncio.wait_for(asyncio.shield(task), 12)
        assert api.state.bff_pool is None and all(p.closed for p in pool._pools.values())
        await wait(lambda: all(not pids(role) for role in ROLES))
        assert all(live._connections.acquire(blocking=False) for _ in range(8))
        assert not live._connections.acquire(blocking=False)
        for _ in range(8):
            live._connections.release()
        assert relay.bytes > 0 and len(cases) == 5 and fallback == 0
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(asyncio.shield(task), 15)
        finally:
            psycopg.connect = original
            await relay.close()
    emit(
        "R15_RECOVERY_RESULT",
        {
            "passed": True,
            "cases": len(cases),
            "ledger": len(ids),
            "db_sessions": 0,
            "permits": 8,
            "fallback_attempts": fallback,
            "relay_tasks": len(relay.tasks),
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

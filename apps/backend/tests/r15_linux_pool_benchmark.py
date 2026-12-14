"""Standalone Linux-only disposable HTTP/SSE direct-vs-pool benchmark.

Host: set AUTOAXE_R15_LINUX_POOL=1 and run this file with Python. Only local
images are used. Two fresh databases, same source/migrations and workload.
Prototype uses psycopg (NOT psycopg_pool); no production integration.
"""

import asyncio
import json
import math
import os
import queue
import secrets
import subprocess
import sys
import time
from collections import Counter, defaultdict
from contextlib import AsyncExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore, Event, Lock

IMAGE = "sha256:28f003ca4960f6be95baf4f57a3d161e8fbc7f78e1e59c58fb9f0983e7686faa"
PG = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
ROOT = Path(__file__).resolve().parents[1]
SERIES = ("VIX", "UST_10Y", "UST_3M_PAR_YIELD")
ROLES = ("autoaxe_app_runtime", "autoaxe_market_read", "autoaxe_market_runtime")
PATH = "/api/v1/dashboard/authorized/"
METADATA = {"schema_version": 1, "mode": "market_read"}
SEED = 420
DURATION = 60
POOL_LIMIT = 8


def emit(label, value):
    print(label + " " + json.dumps(value, sort_keys=True), flush=True)


def docker(*args, **kwargs):
    return subprocess.run(
        ["docker", *args], check=True, timeout=kwargs.pop("timeout", 30), **kwargs
    )


def host():
    # Fail closed on missing local images. Never pull, install or build.
    for image in (IMAGE, PG):
        docker("image", "inspect", image, "--format", "{{.Id}} {{.Os}} {{.Architecture}}")
    tag = "r15-pool-" + secrets.token_hex(5)
    network = tag + "-net"
    docker("network", "create", "--internal", network)
    try:
        internal = docker(
            "network",
            "inspect",
            network,
            "--format",
            "{{.Internal}}",
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert internal == "true"
        for arm in ("direct", "pooled"):
            pg_name = tag + "-" + arm + "-pg"
            runner = tag + "-" + arm + "-runner"
            env = {**os.environ, "POSTGRES_PASSWORD": secrets.token_urlsafe(32)}
            emit("R15_POOL_ARM_START", {"arm": arm, "pg": pg_name, "network": network})
            try:
                docker(
                    "run",
                    "-d",
                    "--pull",
                    "never",
                    "--name",
                    pg_name,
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
                deadline = time.monotonic() + 45
                while True:
                    ready = subprocess.run(
                        [
                            "docker",
                            "exec",
                            pg_name,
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
                    )
                    if ready.returncode == 0:
                        break
                    assert time.monotonic() < deadline, "PG startup deadline"
                    time.sleep(0.5)
                assert docker("port", pg_name, capture_output=True, text=True).stdout.strip() == ""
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
                    "PYTHONPATH=/fixture/backend/src",
                    "-e",
                    "PYTHONDONTWRITEBYTECODE=1",
                    "-e",
                    "POSTGRES_PASSWORD",
                    "-e",
                    "AUTOAXE_R15_LINUX_POOL=1",
                    "--entrypoint",
                    "/app/.venv/bin/python",
                    IMAGE,
                    "/fixture/backend/tests/r15_linux_pool_benchmark.py",
                    "--worker",
                    arm,
                    env=env,
                    timeout=180,
                )
            finally:
                # Exact disposable names only. Runner --rm may already have removed it.
                subprocess.run(["docker", "rm", "-f", runner], capture_output=True, timeout=30)
                docker("rm", "-fv", pg_name)
    finally:
        docker("network", "rm", network)


def summarize(values):
    values = sorted(values)
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "p50_ms": round(values[math.ceil(len(values) * 0.5) - 1], 3),
        "p95_ms": round(values[math.ceil(len(values) * 0.95) - 1], 3),
        "max_ms": round(values[-1], 3),
    }


class PrototypePool:
    """Test-only bounded exclusive leases; no background worker or retry.

    Each pool has exactly one fixture DSN. Reset via DISCARD ALL outside a
    transaction, disable automatic prepared statements in both arms. Failed
    physical connections are discarded; never retry an in-flight transaction.
    """

    def __init__(self, connect, dsn, role, record):
        self.connect = connect
        self.dsn = dsn
        self.role = role
        self.record = record
        self.slots = BoundedSemaphore(POOL_LIMIT)
        self.idle = queue.LifoQueue()
        self.counts = Counter()
        self.lock = Lock()

    def count(self, key):
        with self.lock:
            self.counts[key] += 1

    @contextmanager
    def lease(self, timeout):
        began = time.perf_counter()
        if not self.slots.acquire(timeout=5):
            self.count("checkout_timeout")
            raise TimeoutError("prototype checkout deadline")
        conn = None
        reusable = False
        try:
            try:
                conn = self.idle.get_nowait()
            except queue.Empty:
                self.count("physical_attempt")
                physical = time.perf_counter()
                conn = self.connect(self.dsn, connect_timeout=timeout, prepare_threshold=None)
                self.record("physical." + self.role, physical)
                self.count("physical_success")
            else:
                self.count("reuse")
            self.count("leases")
            self.record("acquire." + self.role, began)
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                if not conn.closed and not conn.broken:
                    reset = time.perf_counter()
                    conn.autocommit = True
                    conn.execute("DISCARD ALL")
                    conn.autocommit = False
                    self.record("reset." + self.role, reset)
                    reusable = True
        finally:
            if conn is not None:
                if reusable:
                    self.idle.put(conn)
                else:
                    conn.close()
                    self.count("discarded")
            self.slots.release()

    def close(self):
        # All requests/threads have finished before close.
        count = 0
        while self.slots.acquire(blocking=False):
            count += 1
        try:
            assert count == POOL_LIMIT, "outstanding pooled leases"
            while not self.idle.empty():
                self.idle.get_nowait().close()
                self.count("closed")
        finally:
            for _ in range(count):
                self.slots.release()


async def worker(arm):
    # Imports only inside the isolated Linux runner; host does not need them.
    import httpx
    import psycopg
    import uvicorn
    from psycopg import sql

    import autoaxe
    from autoaxe.adapters import authorized_dashboard as live
    from autoaxe.domain.market import Candidate
    from autoaxe.entrypoints.api import create_app
    from autoaxe.infrastructure.authorized_market import authorized_observations
    from autoaxe.infrastructure.db_bootstrap import provision
    from autoaxe.infrastructure.market_store import ingest, set_permission
    from autoaxe.infrastructure.sessions import create_session, revoke

    assert sys.platform.startswith("linux") and arm in ("direct", "pooled")
    assert Path(autoaxe.__file__).resolve().is_relative_to(ROOT / "src")
    assert not Path("/var/run/docker.sock").exists()
    password = os.environ.pop("POSTGRES_PASSWORD")
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            del os.environ[key]
    os.environ["AUTOAXE_DISPOSABLE_DB"] = "true"
    os.environ["PGCONNECT_TIMEOUT"] = "5"
    issuer = "https://idp.example.test/realms/fixture"
    owner = issuer + "|linux-pool-owner"
    os.environ["AUTOAXE_OWNER_SUBJECT_REF"] = owner
    live._connections = BoundedSemaphore(8)
    address = {"host": "fixture-pg", "port": 5432}
    admin = psycopg.conninfo.make_conninfo(
        **address, dbname="postgres", user="fixture_admin", password=password
    )
    passwords = provision(admin, ROOT / "alembic.ini")

    def dsn(db, suffix):
        role = db + "_" + suffix
        return psycopg.conninfo.make_conninfo(
            **address, dbname=db, user=role, password=passwords[role]
        )

    app = dsn("autoaxe_app", "runtime")
    market = dsn("autoaxe_market", "runtime")
    reader = dsn("autoaxe_market", "read")
    os.environ["AUTOAXE_APP_RUNTIME_DSN"] = app
    os.environ["AUTOAXE_MARKET_READ_DSN"] = reader

    def clock(conn):
        return min(datetime.now(UTC), conn.execute("SELECT clock_timestamp()").fetchone()[0])

    with psycopg.connect(admin, dbname="autoaxe_market") as conn:
        for source in ("yfinance", "treasury"):
            set_permission(
                conn,
                source,
                approved=True,
                fetch=True,
                storage=True,
                redistribution=False,
                trading=False,
                evidence="Linux pool fixture",
            )
        now = clock(conn)
        months = [now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)]
        for _ in range(5):
            months.append((months[-1] - timedelta(days=1)).replace(day=1))
        months.reverse()
        for month in months:
            name = "observations_" + month.strftime("%Y%m")
            end = (month + timedelta(days=32)).replace(day=1)
            if conn.execute("SELECT to_regclass(%s)", ("market." + name,)).fetchone()[0] is None:
                conn.execute(
                    sql.SQL(
                        "CREATE TABLE {} PARTITION OF market.observations "
                        "FOR VALUES FROM ({}) TO ({})"
                    ).format(sql.Identifier("market", name), sql.Literal(month), sql.Literal(end))
                )
    with psycopg.connect(admin, dbname="autoaxe_app") as conn:
        conn.execute(
            "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
            "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
            (owner,),
        )
    with psycopg.connect(app) as conn:
        expiry = clock(conn) + timedelta(hours=1)
        sessions = [create_session(conn, owner, issuer, expiry)[0] for _ in range(9)]
    with psycopg.connect(reader) as conn:
        cutoff = clock(conn)
    seeded = time.monotonic()
    for i, month in enumerate(months):
        end = min((month + timedelta(days=32)).replace(day=1), now)
        for sid in SERIES:
            with psycopg.connect(market) as conn:
                receipt = clock(conn)
                for n in range(70):
                    event = month + (end - month) * (n + 1) / 71
                    assert ingest(
                        conn,
                        Candidate(
                            sid, f"seed-{i}-{n}", f"{10 + n % 20}.125", event, receipt, receipt
                        ),
                    )[1:] == (1, True)
    with psycopg.connect(reader) as conn:
        for sid in SERIES:
            assert (
                authorized_observations(conn, series_id=sid, cutoff=cutoff, private_use=True) == []
            )
    with psycopg.connect(admin, dbname="autoaxe_market") as conn:
        conn.execute("ANALYZE market.observations")
        counts = conn.execute(
            "SELECT tableoid::regclass::text,count(*) FROM market.observations "
            "GROUP BY tableoid ORDER BY 1"
        ).fetchall()
        assert len(counts) == 6 and all(n == 210 for _, n in counts)
    emit("R15_POOL_SEED", {"arm": arm, "seconds": time.monotonic() - seeded, "counts": counts})

    original = psycopg.connect
    labels = {app: "identity", reader: "market_read", market: "writer"}
    metrics = defaultdict(list)
    connections = Counter()
    lock = Lock()
    measuring = True

    def record(label, began):
        with lock:
            if measuring:
                metrics[label].append((time.perf_counter() - began) * 1000)

    pools = (
        {key: PrototypePool(original, key, labels[key], record) for key in (app, reader)}
        if arm == "pooled"
        else {}
    )

    def connect(conninfo="", *args, **kwargs):
        label = labels.get(conninfo)
        if label is None:
            return original(conninfo, *args, **kwargs)
        if conninfo in pools:
            assert not args and set(kwargs) <= {"connect_timeout"}
            return pools[conninfo].lease(kwargs.get("connect_timeout", 5))
        began = time.perf_counter()
        with lock:
            if measuring:
                connections[label] += 1
        conn = original(conninfo, *args, prepare_threshold=None, **kwargs)
        record("physical." + label, began)
        record("acquire." + label, began)
        return conn

    psycopg.connect = connect
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(),
            host="127.0.0.1",
            port=0,
            log_level="error",
            lifespan="off",
            timeout_graceful_shutdown=3,
        )
    )
    server_task = asyncio.create_task(server.serve())
    stop = Event()
    samples = []
    committed = {sid: [] for sid in SERIES}
    aborted = []
    finished = asyncio.Event()
    monitor = None
    workload = None
    result = {}

    def sample():
        with original(admin, autocommit=True) as conn:
            while not stop.is_set():
                samples.append(
                    conn.execute(
                        "SELECT usename,state,wait_event_type,count(*) FROM pg_stat_activity "
                        "WHERE usename=ANY(%s) GROUP BY usename,state,wait_event_type",
                        (list(ROLES),),
                    ).fetchall()
                )
                stop.wait(0.1)

    def write(sid, index):
        began = time.perf_counter()
        rolled = None
        with psycopg.connect(market) as conn:

            def limits():
                conn.execute("SET LOCAL lock_timeout='8s'")
                conn.execute("SET LOCAL statement_timeout='10s'")

            def item(key, value):
                stamp = clock(conn)
                return Candidate(sid, key, value, stamp, stamp, stamp)

            if index % 5 == 0:
                limits()
                rolled, rev, inserted = ingest(conn, item(f"rollback-{index}", "99.125"))
                assert (rev, inserted) == (1, True)
                conn.rollback()
            limits()
            candidate = item(f"live-{index}", f"{30 + index % 20}.125")
            oid, rev, inserted = ingest(conn, candidate)
            assert (rev, inserted) == (1, True)
            assert ingest(conn, candidate) == (oid, 1, False)
        record("writer_rollback" if rolled else "writer", began)
        return oid, rolled

    async def writer_loop(sid, deadline):
        index = 0
        while time.monotonic() < deadline:
            began = time.monotonic()
            oid, rolled = await asyncio.to_thread(write, sid, index)
            committed[sid].append((index, oid))
            if rolled:
                aborted.append(rolled)
            index += 1
            await asyncio.sleep(max(0, min(deadline, began + 2.5) - time.monotonic()))

    async def writers(deadline):
        async with asyncio.TaskGroup() as group:
            for sid in SERIES:
                group.create_task(writer_loop(sid, deadline))
        finished.set()

    async def request(client, endpoint, label):
        began = time.perf_counter()
        response = await client.get(PATH + endpoint)
        record(label, began)
        assert response.status_code == 200, (endpoint, response.status_code)
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    async def rest(client, sid, deadline):
        previous = dict.fromkeys(SERIES, SEED)
        while time.monotonic() < deadline:
            began = time.monotonic()
            body = await request(client, "snapshot", "http.snapshot")
            versions = body["meta"]["versions"]
            assert all(versions[k] >= previous[k] for k in SERIES)
            previous = {k: versions[k] for k in SERIES}
            rows = (await request(client, f"market/{sid}?limit=200", "http.history"))["data"]
            assert len(rows) == len({r["event_key"] for r in rows}) == 200
            assert all(not r["event_key"].startswith("rollback-") for r in rows)
            await asyncio.sleep(max(0, min(deadline, began + 2) - time.monotonic()))

    async def event(lines):
        async with asyncio.timeout(15):
            async for line in lines:
                if not line:
                    continue
                assert line.startswith("event: ")
                payload = await anext(lines)
                assert payload.startswith("data: ")
                return line[7:], json.loads(payload[6:])
        raise AssertionError("unexpected EOF")

    async def consume(lines):
        versions = {sid: [] for sid in SERIES}
        heartbeats = 0
        while True:
            name, body = await event(lines)
            if name == "market.invalidate":
                sid = body["aggregate_id"]
                version = SEED + len(versions[sid]) + 1
                assert body == {
                    **METADATA,
                    "aggregate_id": sid,
                    "aggregate_version": version,
                    "event_type": "market.observation.recorded",
                }
                versions[sid].append(version)
            elif name == "market.refresh":
                assert body == METADATA
            else:
                assert (name, body) == ("heartbeat", METADATA)
                heartbeats += 1
                if finished.is_set():
                    expected = {
                        s: list(range(SEED + 1, SEED + len(committed[s]) + 1)) for s in SERIES
                    }
                    if versions == expected:
                        return heartbeats, versions

    try:
        async with asyncio.timeout(10):
            while not server.started:
                if server_task.done():
                    server_task.result()
                    raise AssertionError("Uvicorn failed to start")
                await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        async with AsyncExitStack() as stack:
            clients = [
                await stack.enter_async_context(
                    httpx.AsyncClient(
                        base_url=origin,
                        trust_env=False,
                        timeout=15,
                        cookies={"__Host-autoaxe-sid": sid},
                    )
                )
                for sid in sessions
            ]
            streams = []
            monitor = asyncio.create_task(asyncio.to_thread(sample))
            for client in clients[:8]:
                response = await stack.enter_async_context(client.stream("GET", PATH + "stream"))
                assert response.status_code == 200
                lines = response.aiter_lines()
                assert await event(lines) == ("ready", METADATA)
                streams.append(lines)
            assert (await clients[8].get(PATH + "stream")).status_code == 503
            began = time.monotonic()
            deadline = began + DURATION
            async with asyncio.timeout(90):
                async with asyncio.TaskGroup() as group:
                    consumers = [group.create_task(consume(lines)) for lines in streams]
                    reads = [
                        group.create_task(rest(c, SERIES[i % 3], deadline))
                        for i, c in enumerate(clients[:8])
                    ]
                    writes = group.create_task(writers(deadline))
                    await writes
                    await asyncio.gather(*reads)
                    workload = time.monotonic() - began
            drain = time.monotonic() - began - workload
            heads = {sid: SEED + len(rows) for sid, rows in committed.items()}
            assert all(len(rows) >= 3 for rows in committed.values())
            assert all(t.result()[0] >= 3 for t in consumers)
            total = sum(map(len, committed.values()))
            assert all(sum(map(len, t.result()[1].values())) == total for t in consumers)
            measuring = False
            stop.set()
            await asyncio.wait_for(monitor, timeout=10)
            monitor = None
            result["pool_workload_counts"] = {p.role: dict(p.counts) for p in pools.values()}
            result["drain_seconds"] = drain
            result["heads"] = heads
            result["invalidations"] = total * 8
            result["heartbeats"] = [t.result()[0] for t in consumers]
        # Independent post-load DB audits.
        with original(admin, dbname="autoaxe_market") as conn:
            for table in ("observations", "source_events"):
                assert (
                    dict(
                        conn.execute(
                            sql.SQL(
                                "SELECT series_id,count(*) FROM market.{} GROUP BY series_id"
                            ).format(sql.Identifier(table))
                        ).fetchall()
                    )
                    == heads
                )
            assert (
                dict(
                    conn.execute("SELECT series_id,version FROM market.series_versions").fetchall()
                )
                == heads
            )
            assert (
                dict(
                    conn.execute(
                        "SELECT series_id,aggregate_version FROM market.latest_observations"
                    ).fetchall()
                )
                == heads
            )
            for sid, rows in committed.items():
                stored = conn.execute(
                    "SELECT o.source_event_key,o.observation_id::text,o.series_version,"
                    "o.revision,e.revision,o.value::text,w.envelope->'payload' "
                    "FROM market.observations o JOIN market.source_events e "
                    "USING(observation_id,partition_at) JOIN ops.outbox w "
                    "ON w.aggregate_type='market_series' AND w.aggregate_id=o.series_id "
                    "AND w.aggregate_version=o.series_version "
                    "WHERE o.series_id=%s AND o.series_version>%s ORDER BY o.series_version",
                    (sid, SEED),
                ).fetchall()
                assert len(stored) == len(rows)
                for i, ((index, oid), row) in enumerate(zip(rows, stored, strict=True), 1):
                    assert row == (
                        f"live-{index}",
                        oid,
                        SEED + i,
                        1,
                        1,
                        f"{30 + index % 20}.125",
                        {"observation_id": oid, "revision": 1, "quality": "valid"},
                    )
                assert conn.execute(
                    "SELECT count(*) FROM ops.outbox "
                    "WHERE aggregate_type='market_series' AND aggregate_id=%s "
                    "AND event_type='market.observation.recorded' AND schema_version=1",
                    (sid,),
                ).fetchone() == (heads[sid],)
            assert conn.execute(
                "SELECT count(*) FROM market.source_events WHERE source_event_key LIKE 'rollback-%'"
            ).fetchone() == (0,)
            assert conn.execute(
                "SELECT count(*) FROM ops.outbox "
                "WHERE envelope->'payload'->>'observation_id'=ANY(%s)",
                (aborted,),
            ).fetchone() == (0,)
        # Same role/transaction/authority checks in both arms, outside timings.
        with psycopg.connect(app) as conn:
            assert conn.execute("SELECT current_user,current_database()").fetchone() == (
                "autoaxe_app_runtime",
                "autoaxe_app",
            )
            initial = conn.execute("SHOW application_name").fetchone()[0]
            conn.execute("SET application_name='pool-isolation-sentinel'")
            pid = conn.info.backend_pid
        with psycopg.connect(app) as conn:
            assert conn.execute("SHOW application_name").fetchone()[0] == initial
            if arm == "pooled":
                assert conn.info.backend_pid == pid
        with psycopg.connect(reader) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            assert conn.execute("SELECT current_user,current_database()").fetchone() == (
                "autoaxe_market_read",
                "autoaxe_market",
            )
            assert conn.execute("SHOW transaction_read_only").fetchone() == ("on",)
        with psycopg.connect(reader) as conn:
            assert conn.execute("SHOW transaction_read_only").fetchone() == ("off",)
        with original(app) as conn:
            revoke(conn, sessions[-1])
        async with httpx.AsyncClient(
            base_url=origin, trust_env=False, cookies={"__Host-autoaxe-sid": sessions[-1]}
        ) as client:
            for endpoint in ("snapshot", "market/VIX", "stream"):
                assert (await client.get(PATH + endpoint)).status_code == 401
        result["role_transaction_revocation_checks"] = True
        # CONNECT revoke alone is not a disconnect. Deliberately measure this
        # semantic difference outside the timed workload. A pooled HTTP 200
        # here is a security/availability contract gap, NOT a success criterion
        # for production pooling. Restore the fixture-only grant even on error.
        with original(reader) as retained:
            assert retained.execute("SELECT 1").fetchone() == (1,)
            retained.commit()
            with original(admin, autocommit=True) as conn:
                conn.execute("REVOKE CONNECT ON DATABASE autoaxe_market FROM autoaxe_market_read")
            try:
                try:
                    fresh = original(reader, connect_timeout=3)
                except psycopg.OperationalError:
                    fresh_denied = True
                else:
                    fresh.close()
                    fresh_denied = False
                assert fresh_denied
                assert retained.execute("SELECT 1").fetchone() == (1,)
                async with httpx.AsyncClient(
                    base_url=origin,
                    trust_env=False,
                    timeout=10,
                    cookies={"__Host-autoaxe-sid": sessions[0]},
                ) as client:
                    response = await client.get(PATH + "snapshot")
                    result["connect_revoke_only"] = {
                        "fresh_connect_denied": fresh_denied,
                        "retained_sql_works": True,
                        "snapshot_http_status": response.status_code,
                    }
                    assert response.status_code == (200 if arm == "pooled" else 503)
            finally:
                with original(admin, autocommit=True) as conn:
                    conn.execute("GRANT CONNECT ON DATABASE autoaxe_market TO autoaxe_market_read")
        with original(admin, autocommit=True) as conn:
            result["runtime_sessions_before_pool_close"] = conn.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE usename=ANY(%s)", (list(ROLES),)
            ).fetchone()[0]
        for pool in pools.values():
            pool.close()
        async with asyncio.timeout(10):
            while True:
                permits = 0
                while live._connections.acquire(blocking=False):
                    permits += 1
                for _ in range(permits):
                    live._connections.release()
                with original(admin, autocommit=True) as conn:
                    remaining = conn.execute(
                        "SELECT count(*) FROM pg_stat_activity WHERE usename=ANY(%s)",
                        (list(ROLES),),
                    ).fetchone()[0]
                if permits == 8 and remaining == 0:
                    break
                await asyncio.sleep(0.1)
        result["returned_permits"] = permits
        result["runtime_sessions_after_close"] = remaining
        result["passed"] = True
    finally:
        stop.set()
        try:
            if monitor is not None:
                await asyncio.wait_for(monitor, timeout=10)
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(server_task, timeout=10)
            finally:
                psycopg.connect = original
                for pool in pools.values():
                    pool.close()
                peaks = Counter()
                for rows in samples:
                    totals = Counter()
                    for role, state, wait, count in rows:
                        totals[role] += count
                        totals["total"] += count
                        if wait == "Lock":
                            totals["lock_wait"] += count
                        if state == "idle in transaction":
                            totals["idle_in_tx"] += count
                    peaks |= totals
                emit(
                    "R15_POOL_RESULT",
                    {
                        "arm": arm,
                        "workload_seconds": workload,
                        "target_seconds": DURATION,
                        "commits": {s: len(rows) for s, rows in committed.items()},
                        "rollbacks": len(aborted),
                        "direct_physical_attempts": dict(connections),
                        "pool_counts_final": {p.role: dict(p.counts) for p in pools.values()},
                        "timings": {k: summarize(v) for k, v in metrics.items()},
                        "sample_count": len(samples),
                        "sampled_peaks": dict(peaks),
                        "rest_per_second": None
                        if workload is None
                        else (len(metrics["http.snapshot"]) + len(metrics["http.history"]))
                        / workload,
                        **result,
                    },
                )


if __name__ == "__main__":
    if os.getenv("AUTOAXE_R15_LINUX_POOL") != "1":
        raise SystemExit("explicit AUTOAXE_R15_LINUX_POOL=1 required")
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        asyncio.run(worker(sys.argv[2]))
    elif len(sys.argv) == 1:
        host()
    else:
        raise SystemExit("unexpected arguments")

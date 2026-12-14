"""Windows-only opt-in real DB/HTTP connection profile, not a load certification.

Two SSE streams, two REST clients and one writer for 20 seconds at modest
cadence. New connections use the unchanged application path. Stop on the
first DB/HTTP fault or conservative port-budget guard; never retry to green.
Timing probes are process-local test wrappers, never runtime or OS changes.
"""

import asyncio
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from collections import Counter, defaultdict
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from functools import wraps
from pathlib import Path
from threading import BoundedSemaphore, Event, Lock

import httpx
import psycopg
import pytest
import uvicorn
from test_r15_sse_db_recovery import DiagnosticServer
from test_r15_sse_load import summary
from test_r15_sustained_load import IMAGE, METADATA, PATH, ROLES
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import authorized_dashboard as live
from autoaxe.adapters import authorized_market_api as history
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session

SECONDS = 20
MIN_START_PROXY = 400
MIN_RUNNING_PROXY = 250
MAX_CONNECT_ATTEMPTS = 100


def powershell(script):
    return subprocess.check_output(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        text=True,
        timeout=10,
    )


def port_ranges():
    result = {}
    for family in ("ipv4", "ipv6"):
        dynamic = subprocess.check_output(
            ["netsh", "int", family, "show", "dynamicport", "tcp"], text=True, timeout=10
        )
        match = re.search(r"Start Port\s*:\s*(\d+).*?Number of Ports\s*:\s*(\d+)", dynamic, re.S)
        if not match:
            raise RuntimeError("unrecognized dynamic-port output; refuse load")
        start, size = map(int, match.groups())
        nominal = set(range(start, start + size))
        excluded = subprocess.check_output(
            ["netsh", "int", family, "show", "excludedportrange", "protocol=tcp"],
            text=True,
            timeout=10,
        )
        intervals = re.findall(r"^\s*(\d+)\s+(\d+)\s*\*?\s*$", excluded, re.M)
        # A recognized heading is required even when no exclusions are present.
        if "Port Exclusion Ranges" not in excluded:
            raise RuntimeError("unrecognized excluded-port output; refuse load")
        blocked = {p for a, b in intervals for p in range(int(a), int(b) + 1)}
        result[family] = (nominal, nominal - blocked)
    return result


def sample_tcp(ranges, fixture_port=None):
    began = datetime.now(UTC)
    # Only aggregate counts leave this function; do not print unrelated
    # local/remote addresses or processes. This is a non-atomic host snapshot.
    output = powershell(
        "$ErrorActionPreference='Stop'; "
        "@(Get-NetTCPConnection | Select-Object LocalAddress,LocalPort,RemotePort,State"
        " | ForEach-Object { [pscustomobject]@{"
        "family=if($_.LocalAddress -match ':'){'ipv6'}else{'ipv4'};"
        "port=[int]$_.LocalPort;remote=[int]$_.RemotePort;state=[string]$_.State} })"
        " | ConvertTo-Json -Compress"
    )
    rows = json.loads(output)
    if isinstance(rows, dict):
        rows = [rows]
    result = {}
    for family, (nominal, eligible) in ranges.items():
        local = [r for r in rows if r["family"] == family]
        used = {r["port"] for r in local} & eligible
        timewait = {r["port"] for r in local if r["state"] == "TimeWait"} & eligible
        target = [r for r in local if fixture_port and r["remote"] == fixture_port]
        result[family] = {
            "nominal": len(nominal),
            "excluded_overlap": len(nominal - eligible),
            "nonexcluded": len(eligible),
            "observed_unique_used": len(used),
            "observed_unique_timewait": len(timewait),
            "unobserved_nonexcluded_proxy": len(eligible - used),
            "states": dict(Counter(r["state"] for r in local)),
            "fixture_remote_port_states": dict(Counter(r["state"] for r in target)),
        }
    return {
        "sample_started_utc": began.isoformat(),
        "sample_completed_utc": datetime.now(UTC).isoformat(),
        "families": result,
    }


def event4227():
    # Include event ID and timestamp only, not system-event text or addresses.
    output = powershell(
        "$events=@(Get-WinEvent -FilterHashtable @{LogName='System';Id=4227,4231;"
        "StartTime=(Get-Date).AddMinutes(-20)} -ErrorAction SilentlyContinue"
        " | Where-Object {$_.ProviderName -match 'Tcpip'} | Select-Object -First 20"
        " | ForEach-Object {[pscustomobject]@{id=$_.Id;record=$_.RecordId;"
        "utc=$_.TimeCreated.ToUniversalTime().ToString('o')}});"
        "ConvertTo-Json -InputObject $events -Compress"
    )
    return json.loads(output)


def emit(label, body):
    print(label + " " + json.dumps(body), flush=True)


def headroom(sample):
    return min(f["unobserved_nonexcluded_proxy"] for f in sample["families"].values())


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.skipif(
    sys.platform != "win32" or os.getenv("AUTOAXE_R15_CONNECTION_PROFILE") != "1",
    reason="explicit Windows disposable connection-profile opt-in",
)
async def test_pg17_bounded_connection_profile(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    issuer = "https://idp.example.test/realms/fixture"
    owner = issuer + "|connection-profile-owner"
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
    monkeypatch.setattr(live, "_connections", BoundedSemaphore(8))
    ranges = port_ranges()
    pre = await asyncio.to_thread(sample_tcp, ranges)
    emit("R15_PROFILE_PREFLIGHT", pre)
    emit("R15_PROFILE_EVENTS_BEFORE", await asyncio.to_thread(event4227))
    if headroom(pre) < MIN_START_PROXY:
        pytest.skip("conservative observed TCP port headroom below start guard")

    fault = Event()
    done = Event()
    mutex = Lock()
    metrics = defaultdict(list)
    errors = []
    samples = []
    attempts = 0
    start = None

    def mark_fault(stage, code):
        with mutex:
            errors.append({"stage": stage, "code": code, "utc": datetime.now(UTC).isoformat()})
            fault.set()

    def record(label, began):
        with mutex:
            metrics[label].append((time.perf_counter() - began) * 1000)

    def code(exc):
        return (
            live.database_failure_code(exc)
            if isinstance(exc, psycopg.Error)
            else type(exc).__name__
        )

    def monitor_tcp(port):
        # Sample every five seconds; wake immediately on a fault. Query
        # timestamps make the observation delay explicit, not exactly at-fault.
        while not done.is_set() or fault.is_set():
            is_fault = fault.wait(5)
            if done.is_set() and not is_fault:
                return
            label = "fault" if is_fault else "periodic"
            try:
                sample = sample_tcp(ranges, port)
                samples.append({"trigger": label, **sample})
                emit("R15_PROFILE_TCP", samples[-1])
                if is_fault:
                    return
                if headroom(sample) < MIN_RUNNING_PROXY:
                    mark_fault("port_budget", "low_observed_headroom")
            except Exception as exc:
                mark_fault("tcp_sampler", type(exc).__name__)
                return

    # The small fixture follows the same roles, repositories, real clock,
    # cookie and Uvicorn path as the sustained regression. Fewer rows/clients
    # avoid spending scarce connection headroom on a second load trial.
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **address, dbname="postgres", user=pg.username, password=pg.password
        )
        try:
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
                    redistribution=False,
                    trading=False,
                    evidence="fixture profile",
                )
            with psycopg.connect(admin, dbname="autoaxe_app") as conn:
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (owner,),
                )
            with psycopg.connect(app) as conn:
                expiry = conn.execute("SELECT clock_timestamp()").fetchone()[0] + timedelta(hours=1)
                sessions = [create_session(conn, owner, issuer, expiry)[0] for _ in range(4)]
            with psycopg.connect(market) as conn:
                receipt = min(
                    datetime.now(UTC), conn.execute("SELECT clock_timestamp()").fetchone()[0]
                )
                for n in range(60):
                    assert ingest(
                        conn,
                        Candidate(
                            "VIX",
                            f"seed-{n}",
                            "20.125",
                            receipt - timedelta(days=60 - n),
                            receipt,
                            receipt,
                        ),
                    )[2]
        except psycopg.Error as exc:
            mark_fault("fixture_setup", code(exc))
            emit("R15_PROFILE_SETUP_FAULT", errors)
            emit("R15_PROFILE_TCP", await asyncio.to_thread(sample_tcp, ranges, address["port"]))
            pytest.fail("fixture setup DB error; not retried", pytrace=False)

        before_work = await asyncio.to_thread(sample_tcp, ranges, address["port"])
        emit("R15_PROFILE_BEFORE_WORK", before_work)
        if headroom(before_work) < MIN_START_PROXY:
            pytest.skip("conservative observed TCP port headroom below workload start guard")
        original_connect = psycopg.connect
        labels = {app: "identity", reader: "market_read", market: "writer"}

        class ProfileCursor(psycopg.Cursor):
            def execute(self, query, params=None, **kwargs):
                role = self.connection.info.user
                began = time.perf_counter()
                try:
                    return super().execute(query, params, **kwargs)
                except psycopg.Error as exc:
                    mark_fault("query." + role, code(exc))
                    raise
                finally:
                    record("query_execute." + role, began)

        def connect(conninfo="", *args, **kwargs):
            nonlocal attempts
            label = labels.get(conninfo)
            if label is None:
                return original_connect(conninfo, *args, **kwargs)
            with mutex:
                attempts += 1
                budget_exceeded = attempts > MAX_CONNECT_ATTEMPTS
            if budget_exceeded:
                mark_fault("connect_budget", "attempt_limit")
                raise psycopg.OperationalError("test connection attempt limit")
            began = time.perf_counter()
            try:
                conn = original_connect(conninfo, *args, cursor_factory=ProfileCursor, **kwargs)
            except psycopg.Error as exc:
                mark_fault("connect." + label, code(exc))
                record("connect_failure." + label, began)
                raise
            record("connect_success." + label, began)
            return conn

        def instrument(fn, label):
            @wraps(fn)
            def wrapped(*args, **kwargs):
                began = time.perf_counter()
                try:
                    return fn(*args, **kwargs)
                finally:
                    record(label, began)

            return wrapped

        monkeypatch.setattr(psycopg, "connect", connect)
        monkeypatch.setattr(live, "authorize", instrument(live.authorize, "authorize.snapshot"))
        monkeypatch.setattr(
            history, "authorize", instrument(history.authorize, "authorize.history")
        )
        monkeypatch.setattr(live, "read_snapshot", instrument(live.read_snapshot, "snapshot.wall"))
        monkeypatch.setattr(
            history,
            "authorized_observations",
            instrument(history.authorized_observations, "history.repository.wall"),
        )
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = DiagnosticServer(
            uvicorn.Config(
                create_app(), log_level="error", lifespan="off", timeout_graceful_shutdown=2
            )
        )
        server_task = asyncio.create_task(server.serve(sockets=[sock]))
        monitor = asyncio.create_task(asyncio.to_thread(monitor_tcp, address["port"]))
        committed = 0
        frames = Counter()
        remaining = None
        permits = None

        async def request(client, path):
            began = time.perf_counter()
            response = await client.get(PATH + path)
            record(f"http.{path.split('/')[0]}.{response.status_code}", began)
            if response.status_code != 200:
                mark_fault("http." + path.split("/")[0], str(response.status_code))
                return None
            return response.json()

        async def rest(client, deadline):
            while time.monotonic() < deadline and not fault.is_set():
                began = time.monotonic()
                try:
                    if await request(client, "snapshot") is None or fault.is_set():
                        return
                    if await request(client, "market/VIX?limit=60") is None:
                        return
                except httpx.HTTPError as exc:
                    mark_fault("http.transport", type(exc).__name__)
                    return
                await asyncio.sleep(max(0, min(deadline, began + 5) - time.monotonic()))

        def write(index):
            began = time.perf_counter()
            with psycopg.connect(market) as conn:
                conn.execute("SET LOCAL statement_timeout='5s'")
                stamp = min(
                    datetime.now(UTC), conn.execute("SELECT clock_timestamp()").fetchone()[0]
                )
                assert ingest(
                    conn,
                    Candidate(
                        "VIX",
                        f"profile-{index}",
                        "22.125",
                        stamp,
                        stamp,
                        stamp,
                    ),
                )[2]
            record("writer.transaction", began)

        async def writer(deadline):
            nonlocal committed
            while time.monotonic() < deadline and not fault.is_set():
                began = time.monotonic()
                try:
                    await asyncio.to_thread(write, committed)
                except psycopg.Error as exc:
                    mark_fault("writer", code(exc))
                    return
                committed += 1
                await asyncio.sleep(max(0, min(deadline, began + 5) - time.monotonic()))

        async def consume(lines):
            try:
                async for line in lines:
                    if line.startswith("event: "):
                        name = line[7:]
                        payload = await anext(lines)
                        frames[name] += 1
                        if name == "resync":
                            mark_fault("sse", json.loads(payload[6:]).get("reason", "unknown"))
                            return
                        if name == "heartbeat":
                            assert json.loads(payload[6:]) == METADATA
                if not done.is_set():
                    mark_fault("sse", "unexpected_eof")
            except httpx.HTTPError as exc:
                mark_fault("sse.transport", type(exc).__name__)

        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if server_task.done():
                        server_task.result()
                        raise AssertionError("loopback startup failed")
                    await asyncio.sleep(0.01)
            async with AsyncExitStack() as stack:
                clients = [
                    await stack.enter_async_context(
                        httpx.AsyncClient(
                            base_url=origin,
                            trust_env=False,
                            timeout=10,
                            cookies={"__Host-autoaxe-sid": sid},
                        )
                    )
                    for sid in sessions
                ]
                consumers = []
                try:
                    for client in clients[:2]:
                        if fault.is_set():
                            break
                        began = time.perf_counter()
                        response = await stack.enter_async_context(
                            client.stream("GET", PATH + "stream")
                        )
                        record(f"http.stream.{response.status_code}", began)
                        if response.status_code != 200:
                            mark_fault("http.stream", str(response.status_code))
                            break
                        lines = response.aiter_lines()
                        async with asyncio.timeout(10):
                            assert await anext(lines) == "event: ready"
                            assert json.loads((await anext(lines))[6:]) == METADATA
                        consumers.append(asyncio.create_task(consume(lines)))
                    if not fault.is_set():
                        start = time.monotonic()
                        deadline = start + SECONDS
                        async with asyncio.timeout(30):
                            await asyncio.gather(
                                rest(clients[2], deadline),
                                rest(clients[3], deadline),
                                writer(deadline),
                            )
                finally:
                    for task in consumers:
                        task.cancel()
                    await asyncio.gather(*consumers, return_exceptions=True)
            # No fresh DB probes after a fault: fixture disposal closes DB
            # sessions. On normal completion audit admission and runtime DB
            # sessions using a single admin connection.
            if not fault.is_set():
                async with asyncio.timeout(5):
                    with original_connect(admin, autocommit=True) as conn:
                        while True:
                            permits = 0
                            while live._connections.acquire(blocking=False):
                                permits += 1
                            for _ in range(permits):
                                live._connections.release()
                            remaining = conn.execute(
                                "SELECT count(*) FROM pg_stat_activity WHERE usename=ANY(%s)",
                                (ROLES,),
                            ).fetchone()[0]
                            if permits == 8 and remaining == 0:
                                break
                            await asyncio.sleep(0.1)
            else:
                permits = 0
                while live._connections.acquire(blocking=False):
                    permits += 1
                for _ in range(permits):
                    live._connections.release()
        finally:
            # Complete a fault-triggered sampling pass even when the workload
            # failed before the next periodic sample. No new workload starts.
            done.set()
            await asyncio.wait_for(monitor, timeout=15)
            server.should_exit = True
            try:
                await asyncio.wait_for(server_task, timeout=5)
            finally:
                sock.close()
                emit(
                    "R15_PROFILE_RESULT",
                    {
                        "elapsed_workload_s_including_cleanup": None
                        if start is None
                        else round(time.monotonic() - start, 2),
                        "connect_attempts": attempts,
                        "commits": committed,
                        "frames": dict(frames),
                        "timings": {key: summary(values) for key, values in metrics.items()},
                        "faults": errors,
                        "returned_permits": permits,
                        "runtime_db_sessions": remaining,
                        "tcp_samples": len(samples),
                        "timing_scope": "connect includes libpq DNS/TCP/startup/DB authentication; "
                        "authorize includes application identity SQL; query_execute excludes "
                        "separate fetch/commit and includes server/transport; overlapping spans",
                    },
                )
                emit(
                    "R15_PROFILE_AFTER_WORK",
                    await asyncio.to_thread(sample_tcp, ranges, address["port"]),
                )
                emit("R15_PROFILE_EVENTS_AFTER", await asyncio.to_thread(event4227))
        assert not fault.is_set(), "first observed fault or budget guard; diagnostic not retried"
        assert permits == 8 and remaining == 0
        assert committed and frames["heartbeat"] and metrics["http.snapshot.200"]

"""Bounded opt-in sustained HTTP SSE/REST load on disposable PostgreSQL 17.

Six monthly source-event partitions hold recently acquired synthetic history.
Receipt/availability use actual acquisition time, never pretend historical PIT.
The one-minute workload and post-load warm history EXPLAIN are descriptive,
not a production retention/capacity/SLA or 24-hour soak certification.
"""

import asyncio
import json
import os
import secrets
import socket
import time
from collections import Counter, defaultdict
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore, Event

import httpx
import psycopg
import pytest
import uvicorn
from psycopg import sql
from test_r15_sse_db_recovery import DiagnosticServer
from test_r15_sse_load import summary
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import authorized_dashboard as live
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.authorized_market import authorized_observations
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
PATH = "/api/v1/dashboard/authorized/"
SERIES = ("VIX", "UST_10Y", "UST_3M_PAR_YIELD")
ROLES = ["autoaxe_market_read", "autoaxe_market_runtime", "autoaxe_app_runtime"]
MONTHS = 6
ROWS_PER_MONTH = 70
SEED = MONTHS * ROWS_PER_MONTH
SECONDS = 60
WRITE_INTERVAL = 2.5
READ_INTERVAL = 2.0
METADATA = {"schema_version": 1, "mode": "market_read"}


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("AUTOAXE_R15_SUSTAINED") != "1",
    reason="explicit disposable sustained SSE/load opt-in",
)
async def test_pg17_sustained_partitioned_history_and_eight_sse(monkeypatch):
    strict_shutdown = os.getenv("AUTOAXE_R15_STRICT_SHUTDOWN") == "1"
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    issuer = "https://idp.example.test/realms/fixture"
    owner = issuer + "|sustained-load-owner"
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
            for source in ("yfinance", "treasury"):
                set_permission(
                    conn,
                    source,
                    approved=True,
                    fetch=True,
                    storage=True,
                    redistribution=False,
                    trading=False,
                    evidence="disposable sustained-load fixture",
                )
            now = conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(UTC)
            months = [now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)]
            for _ in range(MONTHS - 1):
                months.append((months[-1] - timedelta(days=1)).replace(day=1))
            months.reverse()
            partition_names = []
            created_partitions = []
            for month in months:
                name = "observations_" + month.strftime("%Y%m")
                partition_names.append("market." + name)
                end = (month + timedelta(days=32)).replace(day=1)
                if (
                    conn.execute("SELECT to_regclass(%s)", ("market." + name,)).fetchone()[0]
                    is None
                ):
                    # Fixture-only historical children, before any data exist.
                    # Production migrations and partition maintenance are unchanged.
                    conn.execute(
                        sql.SQL(
                            "CREATE TABLE {} PARTITION OF market.observations "
                            "FOR VALUES FROM ({}) TO ({})"
                        ).format(
                            sql.Identifier("market", name), sql.Literal(month), sql.Literal(end)
                        )
                    )
                    created_partitions.append(name)
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (owner,),
            )
        with psycopg.connect(app) as conn:
            expiry = conn.execute("SELECT clock_timestamp()").fetchone()[0] + timedelta(hours=1)
            sessions = [create_session(conn, owner, issuer, expiry)[0] for _ in range(9)]

        def partitions():
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                return {
                    name: {"rows": count, "total_bytes": size}
                    for name, count, size in conn.execute(
                        "SELECT tableoid::regclass::text,count(*),pg_total_relation_size(tableoid) "
                        "FROM market.observations GROUP BY tableoid "
                        "ORDER BY tableoid::regclass::text"
                    ).fetchall()
                }

        def acquisition_clock(conn):
            # Real acquisition sampled on both clocks. Use the conservative
            # earlier reading to avoid future availability when the Windows
            # Python clock and Docker PostgreSQL clock differ slightly.
            db_clock = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            return min(datetime.now(UTC), db_clock)

        with psycopg.connect(reader) as conn:
            before_seed = acquisition_clock(conn)

        def seed():
            began = time.monotonic()
            for month_no, month in enumerate(months):
                end = min((month + timedelta(days=32)).replace(day=1), now)
                for sid in SERIES:
                    with psycopg.connect(market) as conn:
                        # One batch acquired now; the old event timestamps
                        # model imported history, not old receipts or ingest.
                        receipt = acquisition_clock(conn)
                        for n in range(ROWS_PER_MONTH):
                            event_at = month + (end - month) * (n + 1) / (ROWS_PER_MONTH + 1)
                            item = Candidate(
                                sid,
                                f"seed-{month_no}-{n}",
                                f"{10 + n % 20}.125",
                                event_at,
                                receipt,
                                receipt,
                            )
                            assert ingest(conn, item)[1:] == (1, True)
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute("ANALYZE market.observations")
                assert conn.execute(
                    "SELECT count(*) FROM market.observations "
                    "WHERE partition_at=source_event_at AND available_at=received_at "
                    "AND received_at> %s AND ingested_at>=received_at",
                    (before_seed,),
                ).fetchone() == (SEED * len(SERIES),)
            with psycopg.connect(reader) as conn:
                for sid in SERIES:
                    assert (
                        authorized_observations(
                            conn, series_id=sid, cutoff=before_seed, private_use=True
                        )
                        == []
                    )
            distribution = partitions()
            assert set(distribution) == set(partition_names)
            assert all(p["rows"] == len(SERIES) * ROWS_PER_MONTH for p in distribution.values())
            print(
                "R15_SUSTAINED_SEED "
                + json.dumps(
                    {
                        "rows": SEED * len(SERIES),
                        "seconds": round(time.monotonic() - began, 2),
                        "fixture_created_partitions": created_partitions,
                        "partitions": distribution,
                        "pre_acquisition_pit_rows": 0,
                    }
                ),
                flush=True,
            )
            return distribution

        initial_distribution = await asyncio.to_thread(seed)

        def explain_history():
            # Capture the actual SELECT/parameters passed by the real
            # authorized history repository. No duplicate hand-written
            # approximation and no patch to application SQL.
            captured = []

            class RecordingCursor(psycopg.Cursor):
                def execute(self, query, params=None, **kwargs):
                    if isinstance(query, str) and query.lstrip().startswith("WITH visible AS"):
                        captured.append((query, params))
                    return super().execute(query, params, **kwargs)

            with psycopg.connect(reader, cursor_factory=RecordingCursor) as conn:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                conn.execute("SET LOCAL statement_timeout='10s'")
                cutoff = conn.execute("SELECT transaction_timestamp()").fetchone()[0]
                rows = authorized_observations(
                    conn, series_id="VIX", cutoff=cutoff, limit=200, private_use=True
                )
                assert len(rows) == 200 and len(captured) == 1
                query, params = captured[0]
                (plan,) = conn.execute(
                    "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + query, params
                ).fetchone()[0]
            root = plan["Plan"]

            def descendants(node):
                yield node
                for child in node.get("Plans", []):
                    yield from descendants(child)

            scans = [
                {
                    "node": n["Node Type"],
                    "relation": n.get("Relation Name"),
                    "rows": n.get("Actual Rows"),
                    "loops": n.get("Actual Loops"),
                }
                for n in descendants(root)
                if n.get("Relation Name")
            ]
            return {
                "planning_ms": plan["Planning Time"],
                "execution_ms": plan["Execution Time"],
                "rows": root["Actual Rows"],
                "shared_hits": root.get("Shared Hit Blocks", 0),
                "shared_reads": root.get("Shared Read Blocks", 0),
                "temp_reads": root.get("Temp Read Blocks", 0),
                "temp_writes": root.get("Temp Written Blocks", 0),
                "scans": scans,
                "scope": "post-load warm actual history SELECT; excludes connect/auth/HTTP",
            }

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
        metrics = defaultdict(list)
        db_samples = []
        stop = Event()
        monitor = None
        committed = {sid: [] for sid in SERIES}
        rolled_back = []
        writers_finished = asyncio.Event()

        def monitor_connections():
            with psycopg.connect(admin, autocommit=True) as conn:
                conn.execute("SET statement_timeout='3s'")
                while not stop.is_set():
                    rows = conn.execute(
                        "SELECT usename,state,wait_event_type,count(*) FROM pg_stat_activity "
                        "WHERE usename=ANY(%s) GROUP BY usename,state,wait_event_type",
                        (ROLES,),
                    ).fetchall()
                    db_samples.append(rows)
                    stop.wait(0.1)

        def write(sid, index):
            began = time.monotonic()
            rolled = None
            with psycopg.connect(market) as conn:

                def limits():
                    conn.execute("SET LOCAL lock_timeout='8s'")
                    conn.execute("SET LOCAL statement_timeout='10s'")

                def candidate(key, value):
                    stamp = acquisition_clock(conn)
                    return Candidate(sid, key, value, stamp, stamp, stamp)

                if index % 5 == 0:
                    limits()
                    aborted = candidate(f"rollback-{index}", "99.125")
                    rolled, rev, inserted = ingest(conn, aborted)
                    assert (rev, inserted) == (1, True)
                    conn.rollback()
                limits()
                item = candidate(f"live-{index}", f"{30 + index % 20}.125")
                oid, rev, inserted = ingest(conn, item)
                assert (rev, inserted) == (1, True)
                assert ingest(conn, item) == (oid, 1, False)
            return oid, rolled, (time.monotonic() - began) * 1000

        async def writer(sid, deadline):
            index = 0
            while time.monotonic() < deadline:
                began = time.monotonic()
                oid, rolled, elapsed = await asyncio.to_thread(write, sid, index)
                committed[sid].append((index, oid))
                if rolled:
                    rolled_back.append((sid, index, rolled))
                metrics["writer_with_rollback" if rolled else "writer"].append(elapsed)
                index += 1
                await asyncio.sleep(
                    max(0, min(deadline, began + WRITE_INTERVAL) - time.monotonic())
                )

        async def request(client, endpoint, label):
            began = time.monotonic()
            response = await client.get(PATH + endpoint)
            metrics[label].append((time.monotonic() - began) * 1000)
            assert response.status_code == 200, (endpoint, response.status_code)
            assert response.headers["cache-control"] == "no-store"
            return response.json()

        async def reader_loop(client, sid, deadline):
            previous = dict.fromkeys(SERIES, SEED)
            while time.monotonic() < deadline:
                began = time.monotonic()
                snapshot = await request(client, "snapshot", "snapshot")
                versions = snapshot["meta"]["versions"]
                assert all(versions[k] >= previous[k] for k in SERIES)
                previous = {k: versions[k] for k in SERIES}
                history = await request(client, f"market/{sid}?limit=200", "history")
                rows = history["data"]
                assert len(rows) == 200 and len({row["event_key"] for row in rows}) == 200
                assert all(not row["event_key"].startswith("rollback-") for row in rows)
                await asyncio.sleep(max(0, min(deadline, began + READ_INTERVAL) - time.monotonic()))

        async def event(lines):
            async with asyncio.timeout(15):
                async for line in lines:
                    if not line:
                        continue
                    assert line.startswith("event: ")
                    payload = await anext(lines)
                    assert payload.startswith("data: ")
                    return line[7:], json.loads(payload[6:])
            raise AssertionError("unexpected SSE EOF")

        async def consume(lines):
            versions = {sid: [] for sid in SERIES}
            heartbeats = refreshes = 0
            while True:
                name, payload = await event(lines)
                if name == "market.invalidate":
                    sid = payload["aggregate_id"]
                    assert sid in versions
                    version = SEED + len(versions[sid]) + 1
                    assert payload == {
                        **METADATA,
                        "aggregate_id": sid,
                        "aggregate_version": version,
                        "event_type": "market.observation.recorded",
                    }
                    versions[sid].append(version)
                elif name == "market.refresh":
                    assert payload == METADATA
                    refreshes += 1
                else:
                    assert (name, payload) == ("heartbeat", METADATA)
                    heartbeats += 1
                    if writers_finished.is_set():
                        expected = {
                            sid: list(range(SEED + 1, SEED + len(committed[sid]) + 1))
                            for sid in SERIES
                        }
                        if versions == expected:
                            return heartbeats, refreshes, versions
                        assert all(
                            versions[sid] == expected[sid][: len(versions[sid])] for sid in SERIES
                        )

        async def run_writers(deadline):
            async with asyncio.TaskGroup() as group:
                for sid in SERIES:
                    group.create_task(writer(sid, deadline))
            writers_finished.set()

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
                            timeout=15,
                            cookies={"__Host-autoaxe-sid": sid},
                        )
                    )
                    for sid in sessions
                ]
                streams = []
                for client in clients[:8]:
                    response = await stack.enter_async_context(
                        client.stream("GET", PATH + "stream")
                    )
                    assert response.status_code == 200
                    assert response.headers["cache-control"] == "no-store"
                    lines = response.aiter_lines()
                    assert await event(lines) == ("ready", METADATA)
                    streams.append(lines)
                ninth = await clients[8].get(PATH + "stream")
                assert ninth.status_code == 503
                began = time.monotonic()
                deadline = began + SECONDS
                monitor = asyncio.create_task(asyncio.to_thread(monitor_connections))
                async with asyncio.timeout(90):
                    async with asyncio.TaskGroup() as group:
                        consumers = [group.create_task(consume(lines)) for lines in streams]
                        reads = [
                            group.create_task(
                                reader_loop(client, SERIES[i % len(SERIES)], deadline)
                            )
                            for i, client in enumerate(clients[:8])
                        ]
                        write_task = group.create_task(run_writers(deadline))
                        await write_task
                        await asyncio.gather(*reads)
                        workload_seconds = time.monotonic() - began
                drain_seconds = time.monotonic() - began - workload_seconds
                stop.set()
                await asyncio.wait_for(monitor, timeout=10)
                monitor = None
                assert all(len(rows) >= 3 for rows in committed.values())
                total = sum(map(len, committed.values()))
                expected_heads = {sid: SEED + len(committed[sid]) for sid in SERIES}
                expected_versions = {
                    sid: list(range(SEED + 1, expected_heads[sid] + 1)) for sid in SERIES
                }
                for consumer in consumers:
                    heartbeats, _, versions = consumer.result()
                    assert heartbeats >= 3 and versions == expected_versions
                for client in clients[:8]:
                    response = await client.get(PATH + "snapshot")
                    assert response.status_code == 200
                    assert all(
                        response.json()["meta"]["versions"][k] == v
                        for k, v in expected_heads.items()
                    )

            # Verify the final database state independently, including every
            # committed new UUID and the absence of staged rollback UUIDs.
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                for table in ("market.observations", "market.source_events"):
                    assert (
                        dict(
                            conn.execute(
                                sql.SQL(
                                    "SELECT series_id,count(*) FROM {} GROUP BY series_id"
                                ).format(sql.Identifier(*table.split(".")))
                            ).fetchall()
                        )
                        == expected_heads
                    )
                assert (
                    dict(
                        conn.execute(
                            "SELECT series_id,version FROM market.series_versions"
                        ).fetchall()
                    )
                    == expected_heads
                )
                assert (
                    dict(
                        conn.execute(
                            "SELECT series_id,aggregate_version FROM market.latest_observations"
                        ).fetchall()
                    )
                    == expected_heads
                )
                for sid, writes in committed.items():
                    rows = conn.execute(
                        "SELECT o.source_event_key,o.observation_id::text,o.series_version,"
                        "o.revision,e.revision,o.value::text,w.envelope->'payload' "
                        "FROM market.observations o JOIN market.source_events e "
                        "USING(observation_id,partition_at) JOIN ops.outbox w "
                        "ON w.aggregate_type='market_series' AND w.aggregate_id=o.series_id "
                        "AND w.aggregate_version=o.series_version "
                        "WHERE o.series_id=%s AND o.series_version>%s "
                        "ORDER BY o.series_version",
                        (sid, SEED),
                    ).fetchall()
                    assert len(rows) == len(writes)
                    for i, ((index, oid), row) in enumerate(zip(writes, rows, strict=True), 1):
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
                        "SELECT count(*) FROM ops.outbox WHERE aggregate_type='market_series' "
                        "AND aggregate_id=%s AND event_type='market.observation.recorded' "
                        "AND schema_version=1",
                        (sid,),
                    ).fetchone() == (expected_heads[sid],)
                assert conn.execute(
                    "SELECT count(*) FROM market.source_events "
                    "WHERE source_event_key LIKE 'rollback-%'"
                ).fetchone() == (0,)
                assert rolled_back
                assert conn.execute(
                    "SELECT count(*) FROM ops.outbox WHERE envelope->'payload'->>'observation_id'"
                    "=ANY(%s)",
                    ([oid for _, _, oid in rolled_back],),
                ).fetchone() == (0,)
                assert conn.execute(
                    "SELECT count(*) FROM market.observations WHERE observation_id::text=ANY(%s)",
                    ([oid for _, _, oid in rolled_back],),
                ).fetchone() == (0,)

            async with asyncio.timeout(12):
                while True:
                    permits = 0
                    while live._connections.acquire(blocking=False):
                        permits += 1
                    for _ in range(permits):
                        live._connections.release()
                    with psycopg.connect(admin, autocommit=True) as conn:
                        remaining = conn.execute(
                            "SELECT count(*) FROM pg_stat_activity WHERE usename=ANY(%s)", (ROLES,)
                        ).fetchone()[0]
                    if permits == 8 and remaining == 0:
                        break
                    await asyncio.sleep(0.1)

            assert db_samples
            peaks = Counter()
            lock_samples = 0
            for rows in db_samples:
                totals = Counter()
                for role, state, wait, count in rows:
                    totals[role] += count
                    totals["total"] += count
                    if wait == "Lock":
                        totals["lock_wait"] += count
                    if state == "idle in transaction":
                        totals["idle_in_transaction"] += count
                peaks |= totals
                lock_samples += bool(totals["lock_wait"])
            final_distribution = partitions()
            assert set(final_distribution) == set(initial_distribution)
            assert sum(p["rows"] for p in final_distribution.values()) == SEED * len(SERIES) + total
            plan = explain_history()
            print(
                "R15_SUSTAINED_RESULT "
                + json.dumps(
                    {
                        "target_seconds": SECONDS,
                        "workload_seconds": round(workload_seconds, 2),
                        "post_workload_drain_seconds": round(drain_seconds, 2),
                        "rest_readers": 8,
                        "streams": 8,
                        "independent_writers": 3,
                        "write_interval_seconds": WRITE_INTERVAL,
                        "read_interval_seconds": READ_INTERVAL,
                        "committed_writes_by_series": {
                            sid: len(rows) for sid, rows in committed.items()
                        },
                        "duplicate_attempts": total,
                        "rolled_back": len(rolled_back),
                        "sse_invalidations_total": total * 8,
                        "heartbeats_per_stream": [c.result()[0] for c in consumers],
                        "refreshes_per_stream": [c.result()[1] for c in consumers],
                        "timings": {k: summary(v) for k, v in metrics.items()},
                        "commits_per_second": round(total / workload_seconds, 3),
                        "rest_requests_per_second": round(
                            (len(metrics["snapshot"]) + len(metrics["history"])) / workload_seconds,
                            3,
                        ),
                        "sampled_connection_peaks": {
                            **dict.fromkeys(
                                [*ROLES, "total", "lock_wait", "idle_in_transaction"], 0
                            ),
                            **peaks,
                        },
                        "connection_samples": len(db_samples),
                        "samples_with_lock_wait": lock_samples,
                        "initial_partitions": initial_distribution,
                        "final_partitions": final_distribution,
                        "history_explain": plan,
                        "final_runtime_connections": remaining,
                        "returned_permits": permits,
                        "ninth_status": ninth.status_code,
                    }
                ),
                flush=True,
            )
        finally:
            stop.set()
            try:
                if monitor is not None:
                    await asyncio.wait_for(monitor, timeout=10)
            finally:
                server.should_exit = True
                try:
                    await asyncio.wait_for(server_task, timeout=5)
                finally:
                    sock.close()
                    server.shutdown_evidence(server_task, strict=strict_shutdown)

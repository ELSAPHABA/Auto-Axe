"""Bounded disposable PostgreSQL history/concurrent-writer/SSE load regression.

Ordinary CI seeds 200 rows/series; AUTOAXE_R15_SSE_LOAD=1 selects 2,000.
All writes use the real repositories, never a provider or operating DB.
Timings are descriptive, not deployment SLAs.
"""

import asyncio
import json
import math
import os
import secrets
import socket
import time
from collections import Counter, defaultdict
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier, BoundedSemaphore, Event

import httpx
import psycopg
import pytest
import uvicorn
from test_r15_typed_manual import csv_text, records
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import authorized_dashboard as live
from autoaxe.adapters.manual import manual_candidates
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, review_manual, set_permission
from autoaxe.infrastructure.sessions import create_session

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
SERIES = ("VIX", "UST_10Y", "UST_3M_PAR_YIELD")
MANUAL = "EARNINGS_CONSENSUS"
PATH = "/api/v1/dashboard/authorized/"


def summary(values):
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "p50_ms": round(ordered[math.ceil(len(ordered) * 0.5) - 1], 2),
        "p95_ms": round(ordered[math.ceil(len(ordered) * 0.95) - 1], 2),
        "max_ms": round(ordered[-1], 2),
    }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg17_eight_streams_concurrent_writers_and_history(monkeypatch):
    size = 2000 if os.getenv("AUTOAXE_R15_SSE_LOAD") == "1" else 200
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    issuer = "https://idp.example.test/realms/fixture"
    owner = issuer + "|load-owner"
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
            for source in ("yfinance", "treasury", "manual:" + MANUAL):
                set_permission(
                    conn,
                    source,
                    approved=True,
                    fetch=True,
                    storage=True,
                    evidence="disposable load fixture",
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
                create_session(conn, owner, issuer, now + timedelta(hours=1))[0] for _ in range(9)
            ]
        stamp = min(now, datetime.now(UTC)) - timedelta(seconds=2)
        manual = records()[MANUAL]
        with psycopg.connect(market) as conn:
            oid, _, inserted = ingest(conn, manual_candidates(csv_text({MANUAL: manual}, stamp))[0])
            assert inserted

        def seed(lo, hi):
            # Sample source-event times across eight years; observations are ingested now,
            # not falsely backdated. Retain real dedup/version/latest/outbox writes.
            start = stamp - timedelta(days=8 * 365)
            step = timedelta(days=(8 * 365 - 1) / size)
            for series in SERIES:
                for first in range(lo, hi, 200):
                    with psycopg.connect(market) as conn:
                        for n in range(first, min(first + 200, hi)):
                            item = Candidate(
                                series,
                                f"history-{n}",
                                str(10 + n % 20),
                                start + step * n,
                                stamp,
                                stamp,
                            )
                            assert ingest(conn, item)[2]

        seed_start = time.perf_counter()
        await asyncio.to_thread(seed, 0, 200)
        print(f"R15 seed baseline: 600 rows in {time.perf_counter() - seed_start:.2f}s", flush=True)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(), log_level="error", lifespan="off", timeout_graceful_shutdown=2
            )
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        metrics = defaultdict(list)
        stop = Event()
        db_samples = []
        monitor = None

        def sample_connections():
            with psycopg.connect(admin, autocommit=True) as conn:
                while not stop.is_set():
                    rows = conn.execute(
                        "SELECT usename,state,wait_event_type,count(*) "
                        "FROM pg_stat_activity WHERE usename=ANY(%s) "
                        "GROUP BY usename,state,wait_event_type",
                        (["autoaxe_market_read", "autoaxe_market_runtime", "autoaxe_app_runtime"],),
                    ).fetchall()
                    db_samples.append(rows)
                    stop.wait(0.05)

        async def request(client, endpoint, label):
            before = time.perf_counter()
            response = await client.get(PATH + endpoint)
            metrics[label].append((time.perf_counter() - before) * 1000)
            assert response.status_code == 200, (endpoint, response.status_code)
            return response.json()

        async def measure(client, label, rounds):
            for _ in range(rounds):
                body = await request(client, "snapshot", label + "_snapshot")
                assert set(SERIES) <= body["meta"]["versions"].keys()
                history = await request(client, "market/VIX?limit=200", label + "_history")
                assert len(history["data"]) == 200
                assert len({r["event_key"] for r in history["data"]}) == 200

        async def event(lines):
            async for line in lines:
                assert not line.startswith("id:")
                if line.startswith("event: "):
                    payload = await anext(lines)
                    assert payload.startswith("data: ")
                    return line[7:], json.loads(payload[6:])
            raise AssertionError("unexpected SSE close")

        barrier = Barrier(5, timeout=15)
        shared = Candidate("VIX", "contended-shared", "22", stamp, stamp, stamp)

        def write(index):
            before = time.perf_counter()
            with psycopg.connect(market) as conn:
                conn.execute("SET LOCAL lock_timeout='12s'")
                conn.execute("SET LOCAL statement_timeout='15s'")
                barrier.wait()
                if index in (0, 1):
                    results = [
                        ingest(conn, shared)[2],
                        ingest(
                            conn,
                            Candidate(
                                "VIX", f"contended-{index}", str(23 + index), stamp, stamp, stamp
                            ),
                        )[2],
                    ]
                elif index == 4:
                    review_manual(
                        conn, oid, "fixture-independent-reviewer", "checked", "load fixture"
                    )
                    results = []
                else:
                    results = [
                        ingest(
                            conn,
                            Candidate(
                                SERIES[index - 1], f"writer-{index}", "3.5", stamp, stamp, stamp
                            ),
                        )[2]
                    ]
            return index, results, round((time.perf_counter() - before) * 1000, 2)

        expected = {"VIX": size + 3, "UST_10Y": size + 1, "UST_3M_PAR_YIELD": size + 1}

        async def consume(lines):
            found = defaultdict(list)
            async with asyncio.timeout(30):
                while sum(map(len, found.values())) < 5:
                    name, payload = await event(lines)
                    assert name != "resync", payload
                    if name == "market.invalidate":
                        assert set(payload) == {
                            "schema_version",
                            "mode",
                            "aggregate_id",
                            "aggregate_version",
                            "event_type",
                        }
                        assert payload["mode"] == "market_read" and payload["schema_version"] == 1
                        assert payload["event_type"] == "market.observation.recorded"
                        found[payload["aggregate_id"]].append(payload["aggregate_version"])
            assert dict(found) == {k: list(range(size + 1, v + 1)) for k, v in expected.items()}

        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        task.result()
                        raise AssertionError("loopback startup failed")
                    await asyncio.sleep(0.01)
            async with AsyncExitStack() as stack:
                clients = [
                    await stack.enter_async_context(
                        httpx.AsyncClient(
                            base_url=origin,
                            trust_env=False,
                            timeout=20,
                            cookies={"__Host-autoaxe-sid": sid},
                        )
                    )
                    for sid in sessions
                ]
                await measure(clients[0], "baseline_600", 5)
                if size > 200:
                    before = time.perf_counter()
                    await asyncio.to_thread(seed, 200, size)
                    print(
                        f"R15 seed expanded: {3 * size} rows in "
                        f"{time.perf_counter() - before:.2f}s additional",
                        flush=True,
                    )
                await measure(clients[0], "retained_single", 5)
                with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                    counts = dict(
                        conn.execute(
                            "SELECT series_id,count(*) FROM market.observations GROUP BY series_id"
                        ).fetchall()
                    )
                    assert counts == {**dict.fromkeys(SERIES, size), MANUAL: 1}
                    span = conn.execute(
                        "SELECT min(source_event_at),max(source_event_at),"
                        "count(DISTINCT tableoid) FROM market.observations "
                        "WHERE series_id=ANY(%s)",
                        (list(SERIES),),
                    ).fetchone()
                    db_bytes = conn.execute(
                        "SELECT pg_database_size(current_database())"
                    ).fetchone()[0]
                monitor = asyncio.create_task(asyncio.to_thread(sample_connections))
                streams = []
                for client in clients[:8]:
                    response = await stack.enter_async_context(
                        client.stream("GET", PATH + "stream")
                    )
                    assert response.status_code == 200
                    lines = response.aiter_lines()
                    async with asyncio.timeout(15):
                        assert (await event(lines))[0] == "ready"
                    streams.append(lines)
                ninth = await clients[8].get(PATH + "stream")
                assert ninth.status_code == 503
                # All eight streams remain open during concurrent REST reads and independent
                # repository transactions. Do not require a global commit ordering.
                await asyncio.gather(*(measure(c, "eight_idle", 3) for c in clients[:8]))
                writers, _, _ = await asyncio.gather(
                    asyncio.gather(*(asyncio.to_thread(write, i) for i in range(5))),
                    asyncio.gather(*(consume(lines) for lines in streams)),
                    asyncio.gather(*(measure(c, "eight_writing", 3) for c in clients[:8])),
                )
                assert sum(sum(results) for _, results, _ in writers) == 5
                assert sorted(results[0] for i, results, _ in writers if i < 2) == [False, True]
                # A rolled-back append cannot publish a durable version or event.
                with psycopg.connect(market) as conn:
                    assert ingest(conn, Candidate("VIX", "rolled-back", "99", stamp, stamp, stamp))[
                        2
                    ]
                    conn.rollback()
                for client in clients[:8]:
                    async with asyncio.timeout(12):
                        while True:
                            body = await request(client, "snapshot", "final_snapshot")
                            assert all(
                                body["meta"]["versions"][k] == v for k, v in expected.items()
                            )
                            rows = (await request(client, "manual/" + MANUAL, "final_manual"))[
                                "data"
                            ]
                            if rows:
                                assert len(rows) == 1 and rows[0]["details"] == manual
                                break
                            await asyncio.sleep(0.1)
                with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                    assert dict(
                        conn.execute(
                            "SELECT series_id,count(*) FROM market.observations GROUP BY series_id"
                        ).fetchall()
                    ) == {**expected, MANUAL: 1}
                    assert (
                        conn.execute(
                            "SELECT count(*) FROM market.source_events WHERE "
                            "source_event_key='rolled-back'"
                        ).fetchone()[0]
                        == 0
                    )
                    assert (
                        conn.execute(
                            "SELECT count(*) FROM market.source_events WHERE "
                            "source_event_key='contended-shared'"
                        ).fetchone()[0]
                        == 1
                    )
            # All socket admission and DB sessions must eventually be returned.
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
            assert db_samples
            peaks = Counter()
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
            print(
                "R15_LOAD_RESULT "
                + json.dumps(
                    {
                        "rows_per_series": size,
                        "seed_scalar_rows": size * 3,
                        "final_scalar_rows": size * 3 + 5,
                        "source_span_days": (span[1] - span[0]).days,
                        "partitions_used": span[2],
                        "market_db_bytes": db_bytes,
                        "timings": {k: summary(v) for k, v in metrics.items()},
                        "writer_ms": [t for _, _, t in writers],
                        "peak_sampled_connections": dict(peaks),
                        "connection_samples": len(db_samples),
                        "final_runtime_connections": remaining,
                        "returned_permits": permits,
                        "ninth_status": ninth.status_code,
                    }
                ),
                flush=True,
            )
        finally:
            stop.set()
            if monitor is not None:
                await asyncio.wait_for(monitor, timeout=10)
            server.should_exit = True
            await asyncio.wait_for(task, timeout=5)
            sock.close()

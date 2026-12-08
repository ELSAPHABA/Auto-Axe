"""Real OS/PG17 fault boundaries, disposable DB and synthetic transport only."""

import json
import os
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
import uvicorn
from psycopg.types.json import Jsonb
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.application.market_worker import submit_collection
from autoaxe.application.scrape_broker import (
    claim,
    complete,
    heartbeat,
    promote_reviewed,
    schedule_due,
)
from autoaxe.domain.catalog import catalog
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure import collection_provenance, jobs
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, set_permission
from autoaxe.infrastructure.sessions import create_session

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
SID = "BINANCE_GLOBAL_ACCOUNTS_BTCUSDT"
OWNER = "poll:binance_futures"
PIZZA = "PENTAGON_PIZZA_PIZZINT"
TOSS = "UST_2Y_TOSS"
SOURCE = "binance_futures"
ROOT = Path(__file__).resolve().parents[1]
TOSS_CANDIDATE = {
    "series_id": TOSS,
    "value": "4.2",
    "source_event_at": None,
    "quality": "manual_review_required",
    "automated_trading_allowed": False,
}


@contextmanager
def child(dsn, stamp, mode, **options):
    # No inherited operational settings; credentials only in the anonymous pipe.
    env = {k: v for k, v in os.environ.items() if not k.startswith("AUTOAXE_")}
    env["AUTOAXE_DISPOSABLE_DB"] = "true"
    env["PYTHONPATH"] = str(ROOT / "src")
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "tests/_phase2_recovery_worker.py")],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    assert proc.stdin and proc.stdout and proc.stderr
    output = queue.Queue()

    def reader():
        for line in proc.stdout:
            output.put(line)
        output.put(None)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()

    def receive(stage):
        try:
            raw = output.get(timeout=25)
        except queue.Empty:
            pytest.fail(f"child {mode} stage timed out: {stage}")
        assert raw is not None, f"child {mode} exited before {stage}: " + proc.stderr.read()[
            -1500:
        ].replace(dsn, "[redacted]")
        payload = json.loads(raw)
        assert payload["stage"] == stage
        return payload

    try:
        proc.stdin.write(
            json.dumps({"dsn": dsn, "stamp": stamp.isoformat(), "mode": mode, **options}) + "\n"
        )
        proc.stdin.flush()
        yield proc, receive
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)
        proc.stdin.close()
        proc.stdout.close()
        proc.stderr.close()
        thread.join(timeout=5)


def resume(proc):
    proc.stdin.write("continue\n")
    proc.stdin.flush()


def until(predicate, description, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.1)
    pytest.fail(description)


@pytest.mark.integration
def test_collector_process_and_db_recovery(monkeypatch):
    for key in list(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    secret = secrets.token_urlsafe(24)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secret, dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, ROOT / "alembic.ini")

        def dsn(db, suffix="runtime"):
            role = f"{db}_{suffix}"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=role, password=passwords[role]
            )

        market, app = dsn("autoaxe_market"), dsn("autoaxe_app")

        def admin_market():
            return psycopg.connect(admin, dbname="autoaxe_market")

        def approve(source):
            with admin_market() as conn:
                set_permission(
                    conn,
                    source,
                    approved=True,
                    fetch=True,
                    storage=True,
                    evidence="disposable recovery fixture",
                )
                version = conn.execute(
                    "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                    (source,),
                ).fetchone()[0]
                if source == "toss":
                    conn.execute(
                        """INSERT INTO ops.scrape_adapter_grants
                        (source_id,permission_version,adapter_version,schema_version,
                         mapping_versions,interval_seconds,evidence_ref)
                        VALUES ('toss',%s,1,1,%s,900,'synthetic fixture')""",
                        (version, Jsonb({TOSS: catalog()[TOSS].mapping_version})),
                    )
                return version

        for source in (SOURCE, "toss", "pizzint"):
            approve(source)
        issuer = "https://idp.example.test/realms/fixture"
        subject = issuer + "|recovery-owner"
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", subject)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", dsn("autoaxe_market", "read"))
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (subject,),
            )
        with psycopg.connect(app) as conn:
            session, _ = create_session(
                conn, subject, issuer, datetime.now(UTC) + timedelta(minutes=30)
            )
        with psycopg.connect(market) as conn:
            db_now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        stamp = min(db_now, datetime.now(UTC)) - timedelta(seconds=5)

        def run(mode, **options):
            with child(market, stamp, mode, **options) as (proc, receive):
                result = receive("done")["result"]
                assert proc.wait(timeout=5) == 0
                return result

        def row(sql, params=()):
            with psycopg.connect(market) as conn:
                return conn.execute(sql, params).fetchone()

        def count_versions(expected):
            with psycopg.connect(market) as conn:
                assert collection_provenance.series_head(conn, SID) == expected
                for table in (
                    "market.observations",
                    "market.source_events",
                    "market.workflow_observation_events",
                ):
                    assert conn.execute(
                        f"SELECT count(*) FROM {table} WHERE series_id=%s", (SID,)
                    ).fetchone() == (expected,)
                assert conn.execute(
                    "SELECT count(*) FROM ops.outbox WHERE aggregate_id=%s "
                    "AND event_type='market.observation.recorded'",
                    (SID,),
                ).fetchone() == (expected,)

        def enqueue(key):
            with psycopg.connect(market) as conn:
                return submit_collection(conn, SID, OWNER, key)

        baseline = read_snapshot(session, "baseline", touch=False)
        assert baseline.snapshot.meta.versions[SID] == 0
        # Genuine process killed after successful job+ledger+proof writes but
        # before COMMIT. A second scheduler must not enter the leader lock.
        with child(market, stamp, "hold-write") as (proc, receive):
            held = receive("held")
            first = held["job"]
            count_versions(0)
            assert row("SELECT status,attempt FROM ops.jobs WHERE id=%s", (first,)) == (
                "running",
                1,
            )
            assert row("SELECT count(*) FROM market.workflow_collection_results") == (0,)
            assert run("forbid") == {"scheduled": 0, "processed": 0}
            proc.kill()
            assert proc.wait(timeout=5) != 0
        count_versions(0)
        assert row("SELECT count(*) FROM ops.poll_slots WHERE series_id=%s", (SID,)) == (1,)
        old_token = row("SELECT lease_token FROM ops.jobs WHERE id=%s", (first,))[0]
        until(
            lambda: row(
                "SELECT lease_until<=clock_timestamp() FROM ops.jobs WHERE id=%s", (first,)
            )[0],
            "real lease did not expire",
        )
        assert run("normal") == {"scheduled": 0, "processed": 1}
        count_versions(1)
        assert row("SELECT status,attempt FROM ops.jobs WHERE id=%s", (first,)) == ("succeeded", 2)
        with psycopg.connect(market) as conn:
            proof = collection_provenance.read(conn, first)
            assert proof and proof.candidate_count == 2
            assert (proof.before_version, proof.after_version) == (0, 1)
            assert conn.execute(
                "SELECT outcome FROM ops.job_attempts WHERE job_id=%s ORDER BY attempt", (first,)
            ).fetchall() == [("lease_expired",), ("succeeded",)]
            assert not jobs.heartbeat(conn, first, str(old_token))
            with pytest.raises(jobs.StaleLease):
                jobs.finish(conn, first, str(old_token), success=True)
        assert run("forbid") == {"scheduled": 0, "processed": 0}
        recovered = read_snapshot(session, "recovered", touch=False, previous=baseline)
        assert recovered.replay == ((SID, 1),)
        assert len(changes(baseline, recovered)) == 1
        assert '"aggregate_version":1' in changes(baseline, recovered)[0]

        # A PostgreSQL backend termination while the child itself stays alive
        # must roll back the same atomic boundary and permit a fresh worker.
        second = enqueue("db-termination")
        with child(market, stamp, "hold-db", key="recovery-2", value="1.5") as (proc, receive):
            held = receive("held")
            assert held["job"] == second
            count_versions(1)
            with admin_market() as conn:
                assert conn.execute(
                    "SELECT pg_terminate_backend(%s)", (held["pid"],)
                ).fetchone() == (True,)
            until(
                lambda: row(
                    "SELECT NOT EXISTS(SELECT 1 FROM pg_stat_activity WHERE pid=%s)", (held["pid"],)
                )[0],
                "backend termination not observed",
            )
            assert proc.poll() is None
            count_versions(1)
            assert row("SELECT count(*) FROM market.workflow_collection_results") == (1,)
            resume(proc)
            assert receive("done")["result"] == "db_disconnected"
            assert proc.wait(timeout=5) == 0
        until(
            lambda: row(
                "SELECT lease_until<=clock_timestamp() FROM ops.jobs WHERE id=%s", (second,)
            )[0],
            "second lease did not expire",
        )
        assert run("direct", key="recovery-2", value="1.5") == "succeeded"
        count_versions(2)
        duplicate = enqueue("duplicate-after-restart")
        assert run("direct", key="recovery-2", value="1.5") == "succeeded"
        count_versions(2)
        with psycopg.connect(market) as conn:
            proof = collection_provenance.read(conn, duplicate)
            assert proof and (proof.before_version, proof.after_version) == (2, 2)
            assert proof.originals == ()

        # A late failure of an old grant must not corrupt a newer healthy read.
        stale_job = enqueue("old-grant-failure")
        with child(market, stamp, "stale-error", status=429) as (proc, receive):
            receive("held")
            approve(SOURCE)
            fresh = enqueue("new-grant-success")
            assert run("direct", key="recovery-3", value="1.75") == "succeeded"
            health = row(
                "SELECT status,reason,checked_at FROM ops.collector_health WHERE series_id=%s",
                (SID,),
            )
            assert health[0] == "healthy"
            resume(proc)
            assert receive("done")["result"] == "failed"
            assert proc.wait(timeout=5) == 0
        assert row("SELECT status FROM ops.jobs WHERE id=%s", (stale_job,)) == ("failed",)
        assert row("SELECT status FROM ops.jobs WHERE id=%s", (fresh,)) == ("succeeded",)
        assert (
            row(
                "SELECT status,reason,checked_at FROM ops.collector_health WHERE series_id=%s",
                (SID,),
            )
            == health
        )
        assert row("SELECT count(*) FROM ops.poll_circuits WHERE source_id=%s", (SOURCE,)) == (0,)
        count_versions(3)

        cancelled = enqueue("cancelled-inflight")
        with child(market, stamp, "stale-error", status=429) as (proc, receive):
            receive("held")
            with psycopg.connect(market) as conn:
                assert jobs.cancel(conn, cancelled, OWNER) == "cancel_requested"
            resume(proc)
            assert receive("done")["result"] == "cancelled"
            assert proc.wait(timeout=5) == 0
        assert row("SELECT count(*) FROM ops.poll_circuits WHERE source_id=%s", (SOURCE,)) == (0,)
        assert (
            row(
                "SELECT status,reason,checked_at FROM ops.collector_health WHERE series_id=%s",
                (SID,),
            )
            == health
        )
        count_versions(3)

        # 429 and retry deadline survive separate process restart. No request
        # is dispatched while the durable source circuit remains active.
        retry_job = enqueue("retry-429")
        assert run("429") == {"scheduled": 0, "processed": 1}
        circuit = row(
            "SELECT permission_version,blocked,retry_at,reason FROM ops.poll_circuits "
            "WHERE source_id=%s",
            (SOURCE,),
        )
        assert circuit[1] is False and circuit[3] == "http_429"
        assert row("SELECT status,attempt FROM ops.jobs WHERE id=%s", (retry_job,)) == ("queued", 1)
        assert run("forbid") == {"scheduled": 0, "processed": 0}
        assert (
            row(
                "SELECT permission_version,blocked,retry_at,reason FROM ops.poll_circuits "
                "WHERE source_id=%s",
                (SOURCE,),
            )
            == circuit
        )
        count_versions(3)
        with admin_market() as conn:
            conn.execute(
                "UPDATE ops.poll_circuits SET retry_at=clock_timestamp() WHERE source_id=%s",
                (SOURCE,),
            )
            conn.execute(
                "UPDATE ops.jobs SET available_at=clock_timestamp() WHERE id=%s", (retry_job,)
            )
        assert run("direct", key="recovery-4", value="2") == "succeeded"
        count_versions(4)

        # Dedicated PizzINT at-most-once reservation survives process death
        # before I/O completes; the current five-minute slot is not replayed.
        with child(market, stamp, "pizza-hold") as (proc, receive):
            receive("held")
            assert run("pizza-forbid") == "busy"
            proc.kill()
            assert proc.wait(timeout=5) != 0
        until(lambda: run("pizza-forbid") == "not_due", "PizzINT slot was not durable", 10)
        assert row("SELECT count(*) FROM market.observations WHERE series_id=%s", (PIZZA,)) == (0,)
        with admin_market() as conn:
            conn.execute(
                "UPDATE ops.poll_slots SET last_enqueued_at=clock_timestamp()"
                "-interval '301 seconds' WHERE series_id=%s",
                (PIZZA,),
            )
        assert run("pizza-normal") == "stored"
        assert run("pizza-forbid") == "not_due"
        assert row("SELECT count(*) FROM market.observations WHERE series_id=%s", (PIZZA,)) == (1,)

        # Scheduled scrape has a distinct policy: uncertain work is failed,
        # not retried until the next permitted start slot. Test actual expiry.
        with psycopg.connect(market) as conn:
            assert schedule_due(conn, "toss") == "scheduled"
        with child(market, stamp, "scrape-hold") as (proc, receive):
            abandoned = receive("held")
            proc.kill()
            assert proc.wait(timeout=5) != 0
        until(
            lambda: row(
                "SELECT lease_expires_at<=clock_timestamp() FROM ops.scrape_jobs WHERE id=%s",
                (abandoned["job"],),
            )[0],
            "scrape lease did not expire",
        )
        with psycopg.connect(market) as conn:
            assert schedule_due(conn, "toss") == "not_due"
            assert claim(conn, source="toss", scheduled_only=True) is None
            assert not heartbeat(conn, abandoned["job"], abandoned["token"], abandoned["nonce"])
            with pytest.raises(PermissionDenied):
                complete(
                    conn,
                    abandoned["job"],
                    "toss",
                    abandoned["token"],
                    abandoned["nonce"],
                    [TOSS_CANDIDATE],
                )
        assert row(
            "SELECT status,attempt FROM ops.scrape_jobs WHERE id=%s", (abandoned["job"],)
        ) == ("failed", 1)
        with admin_market() as conn:
            conn.execute(
                "UPDATE ops.scrape_schedule SET next_due_at=clock_timestamp() "
                "WHERE source_id='toss'"
            )
        with psycopg.connect(market) as conn:
            assert schedule_due(conn, "toss") == "scheduled"
        with child(market, stamp, "scrape-commit") as (proc, receive):
            delivered = receive("held")
            assert row("SELECT status FROM ops.scrape_jobs WHERE id=%s", (delivered["job"],)) == (
                "quarantined",
            )
            proc.kill()
            assert proc.wait(timeout=5) != 0
        with psycopg.connect(market) as conn:
            assert (
                complete(
                    conn,
                    delivered["job"],
                    "toss",
                    delivered["token"],
                    delivered["nonce"],
                    [TOSS_CANDIDATE],
                )
                == "duplicate"
            )
            with pytest.raises(PermissionDenied):
                complete(
                    conn,
                    delivered["job"],
                    "toss",
                    delivered["token"],
                    delivered["nonce"],
                    [{**TOSS_CANDIDATE, "value": "4.3"}],
                )
            with pytest.raises(PermissionDenied):
                promote_reviewed(conn, delivered["job"])
            assert conn.execute("SELECT count(*) FROM ops.scrape_results").fetchone() == (1,)
            assert conn.execute(
                "SELECT count(*) FROM market.observations WHERE series_id=%s", (TOSS,)
            ).fetchone() == (0,)
        digest, submitted = row(
            "SELECT result_hash,submitted_at FROM ops.scrape_results WHERE job_id=%s",
            (delivered["job"],),
        )
        until(lambda: datetime.now(UTC) >= submitted, "fixture review clock not reached")
        with admin_market() as conn:
            conn.execute(
                """INSERT INTO ops.scrape_reviews
                (job_id,result_hash,decision,reviewer_ref,evidence_ref,units,reviewed_at)
                VALUES (%s,%s,'checked','fixture reviewer','synthetic',%s,%s)""",
                (delivered["job"], digest, Jsonb({TOSS: "percent"}), submitted),
            )
        with psycopg.connect(market) as conn:
            assert promote_reviewed(conn, delivered["job"]) == "promoted"
            assert promote_reviewed(conn, delivered["job"]) == "duplicate"
        assert row("SELECT count(*) FROM ops.scrape_promotions") == (1,)
        assert row("SELECT count(*) FROM market.observations WHERE series_id=%s", (TOSS,)) == (1,)
        count_versions(4)

        # An actual HTTP SSE subscriber disconnects before a new worker commits.
        # Its next connection must recover from fresh REST, not assume replay of
        # offline events, and continue at the next committed version.
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            origin = f"https://127.0.0.1:{sock.getsockname()[1]}"
            monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", origin)
            server = uvicorn.Server(
                uvicorn.Config(
                    create_app(),
                    log_level="error",
                    access_log=False,
                    lifespan="off",
                    timeout_graceful_shutdown=3,
                )
            )
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            path = "/api/v1/dashboard/authorized/"

            def event(lines, name):
                deadline = time.monotonic() + 15
                for line in lines:
                    assert time.monotonic() < deadline, f"SSE {name} deadline"
                    if line.startswith("event: "):
                        assert line != "event: resync"
                        data = next(lines)
                        assert data.startswith("data: ")
                        if line == "event: " + name:
                            return json.loads(data[6:])
                        assert line != "event: market.invalidate", "unexpected replay"
                pytest.fail("SSE stream ended")

            try:
                until(lambda: server.started, "loopback API not ready", 10)
                with httpx.Client(
                    base_url=origin.replace("https:", "http:", 1),
                    trust_env=False,
                    cookies={"__Host-autoaxe-sid": session},
                    timeout=12,
                ) as client:
                    with client.stream("GET", path + "stream") as response:
                        assert response.status_code == 200
                        event(response.iter_lines(), "ready")
                        assert client.get(path + "snapshot").json()["meta"]["versions"][SID] == 4
                    enqueue("offline-update")
                    assert run("direct", key="recovery-5", value="2.25") == "succeeded"
                    with client.stream("GET", path + "stream") as response:
                        assert response.status_code == 200
                        lines = response.iter_lines()
                        event(lines, "ready")
                        snapshot = client.get(path + "snapshot")
                        assert snapshot.status_code == 200
                        body = snapshot.json()
                        assert body["meta"]["versions"][SID] == 5
                        assert (
                            next(p for p in body["data"] if p["series_id"] == SID)["value"]
                            == "2.25"
                        )
                        event(lines, "heartbeat")
                        enqueue("online-update")
                        assert run("direct", key="recovery-6", value="2.5") == "succeeded"
                        delta = event(lines, "market.invalidate")
                        assert (delta["aggregate_id"], delta["aggregate_version"]) == (SID, 6)
                        event(lines, "heartbeat")
                        enqueue("online-duplicate")
                        assert run("direct", key="recovery-6", value="2.5") == "succeeded"
                        event(lines, "heartbeat")
                        assert client.get(path + "snapshot").json()["meta"]["versions"][SID] == 6
                count_versions(6)
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                assert not thread.is_alive()

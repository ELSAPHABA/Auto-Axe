"""Session88: independent OS processes contend on actual PG17 row locks after crash.

Isolated synthetic dates and source data, genuine application session/CSRF,
PostgreSQL runtime/read roles, real workers with independent PIDs, and DB
server-observed lock wait and kill recovery. No provider or order calls.
"""

import os
import queue
import secrets
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_workflow_core import edge, graph_data, node
from test_workflow_db import IMAGE, ISSUER, ORIGIN, OTHER, OWNER, ROOT, SCOPES
from test_workflow_intraday_market import group, price
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.equity_price import SOURCE
from autoaxe.domain.market import Candidate
from autoaxe.domain.stock_groups import GroupPolicy
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.workflow_mixed_clock_cli import run_once
from autoaxe.infrastructure import market_store
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session


@pytest.mark.integration
def test_process_lock_holder_crash_unblocks_competitor_and_isolates_runs_pg17(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", ORIGIN)

    # Use a fixed XNYS session regardless of the host or CI wall clock.
    # Only this disposable test simulates timestamps; DB writes/locks stay genuine.
    reference = datetime(2026, 12, 7, 20, 10, tzinfo=UTC)
    simulated = datetime(2026, 12, 7, 20, 15, tzinfo=UTC)
    actual_snapshot = ingress.market_snapshot

    def market_snapshot(conn):
        actual_snapshot(conn)
        return simulated

    class FixtureDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return (simulated + timedelta(minutes=10)).astimezone(tz or UTC)

    monkeypatch.setattr(ingress, "market_snapshot", market_snapshot)
    monkeypatch.setattr(market_store, "datetime", FixtureDatetime)
    # The original envelope must use the same clock BEFORE the real INSERT.
    # Keep the actual DB identity and immutable Journal digest computation.
    real_event_clock = market_store.event_clock
    monkeypatch.setattr(
        market_store, "event_clock", lambda conn: (real_event_clock(conn)[0], simulated)
    )
    # Genesis enrollment uses the DB clock through store.db_now whereas
    # receipt capture uses the Market snapshot. Their fixture times must
    # agree; no production clock or preexisting original is modified.
    monkeypatch.setattr(store, "db_now", lambda conn: simulated)

    definition = group()
    policy = GroupPolicy(
        as_of=simulated,
        reference_at=reference,
        session_id="2026-12-07",
        max_age_seconds=10,
        max_skew_seconds=5,
    )
    pin = {
        "group_id": definition.group_id,
        "group_version": definition.version,
        "group_checksum": definition.checksum(),
        "policy_checksum": policy.checksum(),
        "metric": "GROUP_AVG_RETURN",
    }
    # The group condition intentionally stays false, so no DRY_RUN Intent
    # is generated. An independent scalar crossing triggers terminal Stop.
    graph = Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "publisher-multi-run-recovery-e2e",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node("guarded-group", "group_condition", **pin, threshold="15"),
                node(
                    "action",
                    "intent",
                    instrument_id="XNAS:NVDA:equity",
                    price_series_id="NVDA_REGULAR_PRICE",
                    side="BUY",
                    quantity="1",
                ),
                node(
                    "halt-signal", "indicator", series_id="UST_10Y", unit="percent", threshold="4.6"
                ),
                node("halt", "stop"),
            ],
            "edges": [
                edge("guarded-group", "action"),
                edge("halt-signal", "halt"),
            ],
            "risk": {
                "instrument_ids": ["XNAS:NVDA:equity"],
                "max_quantity": "2",
                "max_notional_usd": "1000",
                "max_intents": 2,
                "refresh_timeout_seconds": 60,
            },
        }
    )

    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = {"host": pg.get_container_host_ip(), "port": pg.get_exposed_port(5432)}
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db: str, role: str = "runtime") -> str:
            identity = db + "_" + role
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=identity, password=passwords[identity]
            )

        app, dry, writer, reader = (
            dsn("autoaxe_app"),
            dsn("autoaxe_dry_run"),
            dsn("autoaxe_market"),
            dsn("autoaxe_market", "read"),
        )
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_DRY_RUN_RUNTIME_DSN", dry)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)

        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for who in (OWNER, OTHER):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'strategy_editor',%s::jsonb)",
                    (who, SCOPES.replace("]", ',"indicators:read"]')),
                )
        with psycopg.connect(app) as conn:
            store.save_definition(conn, OWNER, definition, 0)
            store.save_definition(conn, OWNER, graph, 0)
            sid, csrf = create_session(conn, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
            outsider_sid, outsider_csrf = create_session(
                conn, OTHER, ISSUER, datetime.now(UTC) + timedelta(hours=1)
            )
        owner = TestClient(create_app(), base_url=ORIGIN)
        owner.cookies.set("__Host-autoaxe-sid", sid)
        owner.cookies.set("__Host-autoaxe-csrf", csrf)
        owner.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})
        outsider = TestClient(create_app(), base_url=ORIGIN)
        outsider.cookies.set("__Host-autoaxe-sid", outsider_sid)
        outsider.cookies.set("__Host-autoaxe-csrf", outsider_csrf)
        outsider.headers.update({"Origin": ORIGIN, "X-CSRF-Token": outsider_csrf})
        unauthenticated = TestClient(create_app(), base_url=ORIGIN)
        unauthenticated.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})
        missing_csrf = TestClient(create_app(), base_url=ORIGIN)
        missing_csrf.cookies.set("__Host-autoaxe-sid", sid)
        missing_csrf.cookies.set("__Host-autoaxe-csrf", csrf)
        missing_csrf.headers.update({"Origin": ORIGIN})

        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                SOURCE,
                approved=True,
                evidence="Session88 private test",
                fetch=True,
                storage=True,
            )
            set_permission(
                conn,
                "yfinance",
                approved=True,
                evidence="Session88 private test",
                fetch=True,
                storage=True,
                trading=True,
            )

        def write(candidate: Candidate):
            with psycopg.connect(writer) as conn:
                observation_id, _, added = ingest(conn, candidate)
                assert added
                conn.execute(
                    "INSERT INTO ops.collector_health(series_id,status,reason,checked_at) "
                    "VALUES (%s,'healthy','disposable fixture',%s) "
                    "ON CONFLICT(series_id) DO UPDATE "
                    "SET status='healthy',reason='disposable fixture',"
                    "checked_at=excluded.checked_at",
                    (candidate.series_id, simulated),
                )
            # Ingestion time is controlled independently of physical container time.
            # Real production ingestion never uses this timestamp override.
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE market.observations SET ingested_at=%s WHERE observation_id=%s",
                    (candidate.available_at + timedelta(milliseconds=1), observation_id),
                )

        def regular(symbol, value, timestamp):
            candidate = price(symbol, value, timestamp)
            return replace(
                candidate,
                metadata={**candidate.metadata, "session_date": "2026-12-07"},
            )

        for symbol, value in (("NVDA", "100"), ("QLD", "50")):
            write(regular(symbol, value, reference - timedelta(seconds=2)))
        for symbol, value in (("NVDA", "102"), ("QLD", "51")):
            write(regular(symbol, value, simulated - timedelta(seconds=3)))
        write(
            Candidate(
                "UST_10Y",
                "session88-seed",
                "4.4",
                simulated - timedelta(seconds=2),
                simulated - timedelta(seconds=2),
                simulated - timedelta(seconds=2),
            )
        )
        run_ids = ("session88-owner-stop-a", "session88-owner-stop-b")
        for run_id in run_ids:
            request = {
                "run_id": run_id,
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "approval_hash": graph.approval_hash(),
            }
            assert unauthenticated.post(ROOT + "/dry-runs", json=request).status_code in (
                401,
                403,
            )
            assert outsider.post(ROOT + "/dry-runs", json=request).status_code in (
                401,
                403,
                404,
            )
            assert missing_csrf.post(ROOT + "/dry-runs", json=request).status_code in (
                401,
                403,
            )
            response = owner.post(ROOT + "/dry-runs", json=request)
            assert response.status_code == 200, response.text
            response = owner.post(
                ROOT + f"/dry-runs/{run_id}/mixed-sequence/seed",
                json={
                    "policies": [
                        {
                            "group_id": definition.group_id,
                            "version": definition.version,
                            "policy": policy.model_dump(mode="json"),
                        }
                    ]
                },
            )
            assert response.status_code == 200, response.text
            assert response.json()["source_quality_ok"]

        def args(run_id):
            return app, dry, reader, OWNER, run_id

        # Both fresh owner-authorized Runs anchor against the SAME immutable
        # Market Publisher head. Their row locks/ordinals remain Run-local.
        for run_id in run_ids:
            assert (
                run_once(
                    *args(run_id),
                    enroll=True,
                    publisher_fenced_enroll=True,
                    poll_scope="yahoo-treasury",
                    intent_enabled=True,
                )
                == "active"
            )
            with pytest.raises(store.Conflict, match="requires fenced receipt lane"):
                run_once(*args(run_id), capture_market_event=True)
        with psycopg.connect(dry) as conn:
            assert conn.execute(
                "SELECT count(*),count(DISTINCT run_id),"
                "count(DISTINCT start_publisher_ordinal) "
                "FROM workflow.publisher_capture_anchors WHERE run_id=ANY(%s)",
                (list(run_ids),),
            ).fetchone() == (2, 2, 1)

        # Every child runs the actual production one-shot operation with its
        # own DB clients and a unique PostgreSQL application_name. We do not
        # infer contention from Python thread timing or process start order:
        # pg_stat_activity must show the contender truly blocked on a DB Lock.
        worker_script = Path(__file__).with_name("_publisher_restart_worker.py")
        backend_root = Path(__file__).resolve().parents[1]
        dead_pids = set()

        def child_command(phase, run_id, *, tag, blocker=False, contender=False):
            env = os.environ.copy()
            env.update(
                {
                    "AUTOAXE_APP_RUNTIME_DSN": psycopg.conninfo.make_conninfo(
                        app, application_name=tag
                    ),
                    "AUTOAXE_DRY_RUN_RUNTIME_DSN": psycopg.conninfo.make_conninfo(
                        dry, application_name=tag
                    ),
                    "AUTOAXE_MARKET_READ_DSN": psycopg.conninfo.make_conninfo(
                        reader, application_name=tag
                    ),
                    "AUTOAXE_MARKET_RUNTIME_DSN": psycopg.conninfo.make_conninfo(
                        writer, application_name=tag
                    ),
                    "AUTOAXE_OWNER_SUBJECT_REF": OWNER,
                    "AUTOAXE_DISPOSABLE_DB": "true",
                    "AUTOAXE_TEST_XNYS_AT": simulated.isoformat(),
                    "PYTHONPATH": str(backend_root / "src")
                    + os.pathsep
                    + env.get("PYTHONPATH", ""),
                }
            )
            command = [
                sys.executable,
                "-u",
                str(worker_script),
                phase,
                "--run-id",
                run_id,
            ]
            if blocker:
                command.append("--kill-before-commit")
            if contender and phase in {"capture", "stop", "complete"}:
                command.append("--announce-lock-attempt")
            return command, env

        def start(phase, run_id, *, tag, blocker=False, contender=False):
            command, env = child_command(
                phase, run_id, tag=tag, blocker=blocker, contender=contender
            )
            return subprocess.Popen(
                command,
                cwd=backend_root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )

        def stop_test_tree(proc):
            if proc.poll() is not None:
                return
            if os.name == "nt":
                # The Windows venv launcher can have a different PID from its
                # Python interpreter child. Kill ONLY this test process tree.
                result = subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                assert result.returncode == 0, result.stderr
            else:
                proc.kill()

        def read_ready(proc, phase):
            assert proc.stdout is not None
            ready = queue.Queue()
            threading.Thread(target=lambda: ready.put(proc.stdout.readline()), daemon=True).start()
            line = ready.get(timeout=30)
            assert line.startswith(f"UNCOMMITTED:{phase}:pid="), (phase, line, proc.poll())
            real_pid = int(line.strip().split("pid=")[1])
            assert real_pid != os.getpid() and real_pid not in dead_pids
            if os.name != "nt":
                assert real_pid == proc.pid
            assert proc.poll() is None
            return real_pid

        def read_lock_attempt(proc, phase):
            assert proc.stdout is not None
            ready = queue.Queue()
            threading.Thread(target=lambda: ready.put(proc.stdout.readline()), daemon=True).start()
            line = ready.get(timeout=30)
            assert line.startswith(f"LOCK_ATTEMPT:{phase}:pid="), (phase, line, proc.poll())
            assert proc.poll() is None

        def wait_for_server_lock(tag, database, proc):
            # Only a genuine wait_event_type=Lock on the requested DB proves
            # the competing OS process has reached PostgreSQL's fencing path.
            # Bound this wait because the production CLI's statement_timeout
            # is 5 seconds and must remain unchanged.
            deadline = time.monotonic() + 3.5
            last_observed = []
            while time.monotonic() < deadline:
                assert proc.poll() is None, f"{tag} finished instead of waiting for Lock"
                with psycopg.connect(admin, dbname=database) as conn:
                    rows = conn.execute(
                        "SELECT wait_event_type,wait_event FROM pg_stat_activity "
                        "WHERE datname=%s AND application_name=%s",
                        (database, tag),
                    ).fetchall()
                last_observed = rows
                if any(wait_type == "Lock" for wait_type, _ in rows):
                    return
                time.sleep(0.07)
            pytest.fail(
                f"no PostgreSQL server-observed Lock wait: {tag} "
                f"({database}), last state={last_observed!r}"
            )

        def count(table, run_id=None, *, market=False):
            sql = f"SELECT count(*) FROM {table}"
            if run_id is not None:
                sql += " WHERE run_id=%s"
            with psycopg.connect(writer if market else dry) as conn:
                return conn.execute(sql, (run_id,) if run_id is not None else ()).fetchone()[0]

        def execute_new_process(phase, run_id, expected, *, timeout=12):
            command, env = child_command(phase, run_id, tag=f"s88_{phase}_independent")
            done = subprocess.run(
                command,
                cwd=backend_root,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            assert done.returncode == 0, (phase, done.stdout, done.stderr)
            assert done.stdout.startswith(f"RESULT:{phase}:pid="), done.stdout
            assert done.stdout.strip().endswith(expected), done.stdout

        def take_over(
            phase, *, lock_db, expected, check_uncommitted, check_committed, other_run=None
        ):
            holder = start(phase, run_ids[0], tag=f"s88_{phase}_holder", blocker=True)
            contender = None
            try:
                holder_pid = read_ready(holder, phase)
                check_uncommitted()
                # An independently enrolled Run must complete while the A
                # transaction is still uncommitted and holds its Run row lock.
                # Do this BEFORE starting the contender, to avoid spending
                # the CLI's 5s statement timeout on unrelated work.
                if other_run is not None:
                    execute_new_process(phase, run_ids[1], expected, timeout=12)
                    assert holder.poll() is None
                tag = f"s88_{phase}_contender"
                contender = start(phase, run_ids[0], tag=tag, contender=True)
                if phase in {"capture", "stop", "complete"}:
                    read_lock_attempt(contender, phase)
                wait_for_server_lock(tag, lock_db, contender)
                check_uncommitted()
                assert holder.poll() is None
                assert contender.poll() is None
                stop_test_tree(holder)
                _, holder_err = holder.communicate(timeout=30)
                assert holder.returncode != 0, holder_err
                dead_pids.add(holder_pid)
                finished, competitor_err = contender.communicate(timeout=40)
                assert contender.returncode == 0, (phase, finished, competitor_err)
                results = [
                    line
                    for line in finished.splitlines()
                    if line.startswith(f"RESULT:{phase}:pid=")
                ]
                assert len(results) == 1, finished
                contender_pid = int(results[0].split(":pid=")[1].split(":")[0])
                assert contender_pid != holder_pid
                assert results[0].endswith(expected), finished
                check_committed()
            finally:
                if contender is not None:
                    if contender.poll() is None:
                        stop_test_tree(contender)
                    contender.communicate(timeout=30)
                if holder.poll() is None:
                    stop_test_tree(holder)
                holder.communicate(timeout=30)

        simulated += timedelta(seconds=2)
        write(
            Candidate(
                "UST_10Y",
                "session88-stop-crossing",
                "4.7",
                simulated - timedelta(seconds=1),
                simulated - timedelta(seconds=1),
                simulated - timedelta(seconds=1),
            )
        )
        published_count = count("market.publisher_journal_events", market=True)
        assert published_count == 6

        def before_receive():
            assert count("workflow.publisher_reference_inbox") == 0
            assert count("market.publisher_reference_acks", market=True) == 0

        def after_receive():
            assert count("workflow.publisher_reference_inbox") == published_count
            with psycopg.connect(dry) as conn:
                assert conn.execute(
                    "SELECT received_ordinal FROM workflow.publisher_reference_checkpoint"
                ).fetchone() == (published_count,)
            assert count("market.publisher_reference_acks", market=True) == 0

        take_over(
            "receive",
            lock_db="autoaxe_dry_run",
            expected=f"received={published_count}",
            check_uncommitted=before_receive,
            check_committed=after_receive,
        )
        execute_new_process("receive", run_ids[0], f"received={published_count}")

        def before_ack():
            assert count("market.publisher_reference_acks", market=True) == 0

        def after_ack():
            assert count("market.publisher_reference_acks", market=True) == published_count
            with psycopg.connect(writer) as conn:
                assert conn.execute(
                    "SELECT acknowledged_ordinal FROM market.publisher_reference_ack_checkpoint"
                ).fetchone() == (published_count,)

        take_over(
            "ack",
            lock_db="autoaxe_market",
            expected=f"acknowledged={published_count}",
            check_uncommitted=before_ack,
            check_committed=after_ack,
        )
        execute_new_process("ack", run_ids[0], f"acknowledged={published_count}")

        def before_capture():
            assert count("workflow.committed_interrupt_receipts", run_ids[0]) == 0

        def after_capture():
            for run_id in run_ids:
                assert count("workflow.committed_interrupt_receipts", run_id) == 1
            with psycopg.connect(dry) as conn:
                saved = [
                    conn.execute(
                        "SELECT ordinal,receipt,receipt_hash "
                        "FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                        (run_id,),
                    ).fetchone()
                    for run_id in run_ids
                ]
            for run_id, (ordinal, payload, digest) in zip(run_ids, saved, strict=True):
                assert ordinal == 1 and payload["run_id"] == run_id
                assert canonical_sha256(payload) == digest
            assert (
                saved[0][1]["event_origin"]["event_id"] == (saved[1][1]["event_origin"]["event_id"])
            )
            assert saved[0][2] != saved[1][2]

        take_over(
            "capture",
            lock_db="autoaxe_dry_run",
            expected="received_interrupt",
            check_uncommitted=before_capture,
            check_committed=after_capture,
            other_run=run_ids[1],
        )
        for run_id in run_ids:
            execute_new_process("capture", run_id, "idle")

        def before_stop():
            assert count("workflow.committed_interrupt_receipt_outcomes", run_ids[0]) == 0
            assert count("workflow.committed_mixed_interrupts", run_ids[0]) == 0

        def after_stop():
            for run_id in run_ids:
                assert count("workflow.committed_interrupt_receipt_outcomes", run_id) == 1
                assert count("workflow.committed_mixed_interrupts", run_id) == 1
                assert count("workflow.committed_mixed_action_attempts", run_id) == 0
                with psycopg.connect(dry) as conn:
                    outcome, digest = conn.execute(
                        "SELECT outcome,outcome_hash "
                        "FROM workflow.committed_interrupt_receipt_outcomes "
                        "WHERE run_id=%s AND ordinal=1",
                        (run_id,),
                    ).fetchone()
                assert outcome["result"] == "stopped"
                assert canonical_sha256(outcome) == digest

        take_over(
            "stop",
            lock_db="autoaxe_dry_run",
            expected="stopped",
            check_uncommitted=before_stop,
            check_committed=after_stop,
            other_run=run_ids[1],
        )
        for run_id in run_ids:
            execute_new_process("stop", run_id, "stopped")
            execute_new_process(
                "audit",
                run_id,
                "publisher_chain_verified receipts=1 outcomes=1 terminal=True",
            )

        def before_complete():
            assert count("workflow.publisher_workflow_completions", run_ids[0]) == 0

        def after_complete():
            for run_id in run_ids:
                assert count("workflow.publisher_workflow_completions", run_id) == 1
                assert count("workflow.committed_mixed_action_attempts", run_id) == 0
                with psycopg.connect(dry) as conn:
                    assert conn.execute(
                        "SELECT receipt_ordinal,result "
                        "FROM workflow.publisher_workflow_completions WHERE run_id=%s",
                        (run_id,),
                    ).fetchall() == [(1, "stopped")]
                    assert conn.execute(
                        "SELECT processed_receipt_ordinal "
                        "FROM workflow.publisher_workflow_checkpoint WHERE run_id=%s",
                        (run_id,),
                    ).fetchone() == (1,)

        take_over(
            "complete",
            lock_db="autoaxe_dry_run",
            expected="completed=1",
            check_uncommitted=before_complete,
            check_committed=after_complete,
            other_run=run_ids[1],
        )
        for run_id in run_ids:
            execute_new_process("complete", run_id, "completed=1")
        assert count("workflow.publisher_reference_inbox") == published_count
        assert count("market.publisher_reference_acks", market=True) == published_count

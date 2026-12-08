"""Session90: PostgreSQL-side backend termination releases locks while Python lives.

Isolated synthetic dates and source data, genuine application session/CSRF,
PostgreSQL runtime/read roles, real workers with independent PIDs, and DB
server-terminated transactions, durable rollback, fresh-worker retry.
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
def test_postgres_backend_termination_rolls_back_live_writer_and_recovers_pg17(monkeypatch):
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
                evidence="Session90 private test",
                fetch=True,
                storage=True,
            )
            set_permission(
                conn,
                "yfinance",
                approved=True,
                evidence="Session90 private test",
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
                "session90-seed",
                "4.4",
                simulated - timedelta(seconds=2),
                simulated - timedelta(seconds=2),
                simulated - timedelta(seconds=2),
            )
        )
        run_ids = ("session90-owner-stop-a", "session90-owner-stop-b")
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

        # Unlike Session86 (OS process kill), this test revokes the actual
        # PostgreSQL backend from the SERVER SIDE while the test OS process
        # remains alive and paused after genuine uncommitted writes. Neither
        # the Python process nor any other application/container is killed at
        # the fault instant. PostgreSQL must release the lock and roll back
        # before an entirely new Python worker can commit the same original.
        worker_script = Path(__file__).with_name("_publisher_restart_worker.py")
        backend_root = Path(__file__).resolve().parents[1]
        child_pids = set()

        def command(phase, run_id, *, tag, holder=False):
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
            # No forced timeout or test-only SQL shortcut. The real precommit
            # helper is paused after writes with its DB context still open.
            env.pop("PGOPTIONS", None)
            args = [
                sys.executable,
                "-u",
                str(worker_script),
                phase,
                "--run-id",
                run_id,
            ]
            if holder:
                args.append("--kill-before-commit")
            return args, env

        def spawn(phase, run_id, *, tag, holder=False):
            args, env = command(phase, run_id, tag=tag, holder=holder)
            return subprocess.Popen(
                args,
                cwd=backend_root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )

        def kill_test_child_for_cleanup(proc):
            if proc.poll() is not None:
                return
            if os.name == "nt":
                # Only the launched disposable test process tree. The venv
                # launcher may have a distinct PID from its Python child.
                killed = subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                assert killed.returncode == 0, killed.stderr
            else:
                proc.kill()

        def await_uncommitted(proc, phase):
            assert proc.stdout is not None
            ready = queue.Queue()
            threading.Thread(target=lambda: ready.put(proc.stdout.readline()), daemon=True).start()
            line = ready.get(timeout=30)
            assert line.startswith(f"UNCOMMITTED:{phase}:pid="), (phase, line, proc.poll())
            pid = int(line.strip().split("pid=")[1])
            assert pid != os.getpid() and pid not in child_pids
            if os.name != "nt":
                assert pid == proc.pid
            child_pids.add(pid)
            assert proc.poll() is None
            return pid

        def count(table, run_id=None, *, market=False):
            sql = f"SELECT count(*) FROM {table}"
            if run_id is not None:
                sql += " WHERE run_id=%s"
            with psycopg.connect(writer if market else dry) as conn:
                return conn.execute(sql, (run_id,) if run_id is not None else ()).fetchone()[0]

        def server_side_terminate_writer(phase, *, tag, database, holder):
            # Select ONE exact disposable writer backend, never all sessions
            # with an application name (the child also has read connections).
            with psycopg.connect(admin, dbname=database) as control:
                rows = control.execute(
                    "SELECT pid,state,backend_type FROM pg_stat_activity "
                    "WHERE datname=%s AND application_name=%s",
                    (database, tag),
                ).fetchall()
                assert len(rows) == 1, (phase, database, rows)
                backend_pid, state, kind = rows[0]
                assert kind == "client backend"
                assert state == "idle in transaction", (phase, state)
                assert backend_pid != control.info.backend_pid
                # The server forcibly revokes the test connection before
                # the owning Python process is ended. This is not pg_cancel
                # or OS kill and operates only on the fresh Testcontainers DB.
                assert control.execute(
                    "SELECT pg_terminate_backend(%s)", (backend_pid,)
                ).fetchone() == (True,)
                # pg_stat_activity's statistics snapshot can be held for
                # the duration of this admin transaction. End it before
                # polling, or we'd repeatedly observe one stale backend row
                # even after it has truly been terminated.
                control.commit()
                # pg_terminate_backend(pid) reports that termination was
                # signalled, not that the server-side backend is already
                # absent. Poll the actual server to prove lock release.
                deadline = time.monotonic() + 8
                while True:
                    remaining = control.execute(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname=%s AND application_name=%s AND pid=%s",
                        (database, tag, backend_pid),
                    ).fetchone()
                    control.commit()  # force a fresh statistics snapshot
                    if remaining == (0,):
                        break
                    assert time.monotonic() < deadline, (
                        phase,
                        "terminated backend did not exit",
                        backend_pid,
                    )
                    time.sleep(0.05)
            assert holder.poll() is None, "DB backend termination killed Python process"

        def new_process(phase, run_id, *, expected):
            args, env = command(phase, run_id, tag=f"s90_{phase}_retry")
            finished = subprocess.run(
                args,
                cwd=backend_root,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            assert finished.returncode == 0, (phase, finished.stdout, finished.stderr)
            lines = [
                line
                for line in finished.stdout.splitlines()
                if line.startswith(f"RESULT:{phase}:pid=")
            ]
            assert len(lines) == 1 and lines[0].endswith(expected), finished.stdout
            pid = int(lines[0].split(":pid=")[1].split(":")[0])
            assert pid != os.getpid() and pid not in child_pids
            child_pids.add(pid)

        def disconnect_and_resume(
            phase,
            *,
            database,
            expected,
            before,
            after,
            other_run=False,
        ):
            tag = f"s90_{phase}_holder"
            holder = spawn(phase, run_ids[0], tag=tag, holder=True)
            try:
                holder_pid = await_uncommitted(holder, phase)
                before()
                if other_run:
                    # Even with A holding its uncommitted Run row lock, the
                    # independently enrolled B Run must complete normally.
                    new_process(phase, run_ids[1], expected=expected)
                    assert holder.poll() is None
                    before()
                server_side_terminate_writer(phase, tag=tag, database=database, holder=holder)
                before()  # PostgreSQL rolled back; no ghost committed rows
                assert holder.poll() is None
                # New OS worker succeeds while the original Python child is
                # STILL ALIVE, because the server has released its row locks.
                new_process(phase, run_ids[0], expected=expected)
                assert holder.poll() is None
                after()
                again = {"capture": "idle", "stop": "stopped"}.get(phase, expected)
                new_process(phase, run_ids[0], expected=again)
                after()
                assert holder.poll() is None
                assert holder_pid in child_pids
            finally:
                # Clean up the now-disconnected test child only after proving
                # the PostgreSQL rollback and the new worker's committed data.
                if holder.poll() is None:
                    kill_test_child_for_cleanup(holder)
                holder.communicate(timeout=30)

        simulated += timedelta(seconds=2)
        write(
            Candidate(
                "UST_10Y",
                "session90-stop-crossing",
                "4.7",
                simulated - timedelta(seconds=1),
                simulated - timedelta(seconds=1),
                simulated - timedelta(seconds=1),
            )
        )
        publisher_count = count("market.publisher_journal_events", market=True)
        assert publisher_count == 6

        def before_receive():
            assert count("workflow.publisher_reference_inbox") == 0
            assert count("market.publisher_reference_acks", market=True) == 0

        def after_receive():
            assert count("workflow.publisher_reference_inbox") == publisher_count
            with psycopg.connect(dry) as conn:
                assert conn.execute(
                    "SELECT received_ordinal FROM workflow.publisher_reference_checkpoint"
                ).fetchone() == (publisher_count,)
            assert count("market.publisher_reference_acks", market=True) == 0

        disconnect_and_resume(
            "receive",
            database="autoaxe_dry_run",
            expected=f"received={publisher_count}",
            before=before_receive,
            after=after_receive,
        )

        def before_ack():
            assert count("market.publisher_reference_acks", market=True) == 0

        def after_ack():
            assert count("market.publisher_reference_acks", market=True) == publisher_count
            with psycopg.connect(writer) as conn:
                assert conn.execute(
                    "SELECT acknowledged_ordinal FROM market.publisher_reference_ack_checkpoint"
                ).fetchone() == (publisher_count,)

        disconnect_and_resume(
            "ack",
            database="autoaxe_market",
            expected=f"acknowledged={publisher_count}",
            before=before_ack,
            after=after_ack,
        )

        def before_capture():
            assert count("workflow.committed_interrupt_receipts", run_ids[0]) == 0

        def after_capture():
            with psycopg.connect(dry) as conn:
                rows = []
                for run_id in run_ids:
                    saved = conn.execute(
                        "SELECT ordinal,receipt,receipt_hash "
                        "FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                        (run_id,),
                    ).fetchall()
                    assert len(saved) == 1 and saved[0][0] == 1
                    assert saved[0][1]["run_id"] == run_id
                    assert canonical_sha256(saved[0][1]) == saved[0][2]
                    rows.append(saved[0])
                assert (
                    rows[0][1]["event_origin"]["event_id"]
                    == (rows[1][1]["event_origin"]["event_id"])
                )
                assert rows[0][2] != rows[1][2]

        disconnect_and_resume(
            "capture",
            database="autoaxe_dry_run",
            expected="received_interrupt",
            before=before_capture,
            after=after_capture,
            other_run=True,
        )
        for run_id in run_ids:
            new_process("capture", run_id, expected="idle")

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

        disconnect_and_resume(
            "stop",
            database="autoaxe_dry_run",
            expected="stopped",
            before=before_stop,
            after=after_stop,
            other_run=True,
        )
        for run_id in run_ids:
            new_process(
                "audit",
                run_id,
                expected="publisher_chain_verified receipts=1 outcomes=1 terminal=True",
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

        disconnect_and_resume(
            "complete",
            database="autoaxe_dry_run",
            expected="completed=1",
            before=before_complete,
            after=after_complete,
            other_run=True,
        )
        assert count("workflow.publisher_reference_inbox") == publisher_count
        assert count("market.publisher_reference_acks", market=True) == publisher_count

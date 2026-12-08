"""Session87: acknowledged commits lost to real OS crash, fresh-process exact-once.

Isolated synthetic dates and source data, genuine application session/CSRF,
PostgreSQL runtime/read roles, real workers with independent PIDs, and DB
committed state proven before kill. No provider, daemon or order call.
"""

import os
import queue
import secrets
import subprocess
import sys
import threading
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
def test_real_postcommit_response_loss_is_idempotent_across_new_processes_pg17(monkeypatch):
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
                evidence="Session87 private test",
                fetch=True,
                storage=True,
            )
            set_permission(
                conn,
                "yfinance",
                approved=True,
                evidence="Session87 private test",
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
                "session87-seed",
                "4.4",
                simulated - timedelta(seconds=2),
                simulated - timedelta(seconds=2),
                simulated - timedelta(seconds=2),
            )
        )
        run_ids = ("session87-owner-stop-a", "session87-owner-stop-b")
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

        # Session86 proved that killing the child BEFORE COMMIT rewinds each
        # transaction. This test examines the opposite ambiguity: the SQL
        # COMMIT succeeded, but the invoking parent did not receive its result.
        # The parent inspects the durable database BEFORE killing the child,
        # not after it, so this is a real post-commit fault boundary.
        worker_script = Path(__file__).with_name("_publisher_restart_worker.py")
        backend_root = Path(__file__).resolve().parents[1]
        dead_child_pids = set()

        def child_command(phase, run_id, *, postcommit=False):
            env = os.environ.copy()
            env.update(
                {
                    "AUTOAXE_APP_RUNTIME_DSN": app,
                    "AUTOAXE_DRY_RUN_RUNTIME_DSN": dry,
                    "AUTOAXE_MARKET_READ_DSN": reader,
                    "AUTOAXE_MARKET_RUNTIME_DSN": writer,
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
            if postcommit:
                command.append("--kill-after-commit")
            return command, env

        def count(table, run_id=None, *, market=False):
            sql = f"SELECT count(*) FROM {table}"
            if run_id is not None:
                sql += " WHERE run_id=%s"
            with psycopg.connect(writer if market else dry) as conn:
                return conn.execute(sql, (run_id,) if run_id is not None else ()).fetchone()[0]

        def assert_checkpoint(phase, expected):
            if phase == "receive":
                dsn, sql = (
                    dry,
                    ("SELECT received_ordinal FROM workflow.publisher_reference_checkpoint"),
                )
            elif phase == "ack":
                dsn, sql = (
                    writer,
                    ("SELECT acknowledged_ordinal FROM market.publisher_reference_ack_checkpoint"),
                )
            else:
                return
            with psycopg.connect(dsn) as conn:
                assert conn.execute(sql).fetchone() == (expected,)

        def restart(phase, run_id=run_ids[0], *, expected):
            cmd, env = child_command(phase, run_id)
            done = subprocess.run(
                cmd,
                cwd=backend_root,
                env=env,
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            assert done.returncode == 0, (phase, done.stdout, done.stderr)
            assert done.stdout.startswith(f"RESULT:{phase}:pid="), done.stdout
            pid = int(done.stdout.split(":pid=")[1].split(":")[0])
            assert pid != os.getpid()
            assert pid not in dead_child_pids
            assert done.stdout.strip().endswith(expected), done.stdout

        def postcommit_crash(phase, run_id, check_committed):
            cmd, env = child_command(phase, run_id, postcommit=True)
            proc = subprocess.Popen(
                cmd,
                cwd=backend_root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            assert proc.stdout is not None
            signals = queue.Queue()
            threading.Thread(
                target=lambda: signals.put(proc.stdout.readline()), daemon=True
            ).start()

            def kill_test_child_tree():
                if proc.poll() is not None:
                    return
                if os.name == "nt":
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

            try:
                line = signals.get(timeout=90)
                assert line.startswith(f"COMMITTED:{phase}:pid="), (phase, line, proc.poll())
                actual_pid = int(line.strip().split("pid=")[1])
                assert actual_pid != os.getpid() and actual_pid not in dead_child_pids
                if os.name != "nt":
                    assert actual_pid == proc.pid
                # The committed rows must be independently visible while the
                # worker is still alive and before the OS kill occurs.
                assert proc.poll() is None
                check_committed()
                assert proc.poll() is None
                kill_test_child_tree()
                stdout, stderr = proc.communicate(timeout=30)
                assert proc.returncode != 0, stderr
                assert "RESULT:" not in line + stdout
                dead_child_pids.add(actual_pid)
            finally:
                if proc.poll() is None:
                    kill_test_child_tree()
                proc.communicate(timeout=30)

        simulated += timedelta(seconds=2)
        write(
            Candidate(
                "UST_10Y",
                "session87-stop-crossing",
                "4.7",
                simulated - timedelta(seconds=1),
                simulated - timedelta(seconds=1),
                simulated - timedelta(seconds=1),
            )
        )
        published_count = count("market.publisher_journal_events", market=True)
        assert published_count == 6
        for run_id in run_ids:
            with pytest.raises(store.Conflict, match="consumer checkpoint missing"):
                run_once(*args(run_id), capture_publisher_event=True)

        def received_is_committed():
            assert count("workflow.publisher_reference_inbox") == published_count
            assert_checkpoint("receive", published_count)
            assert count("market.publisher_reference_acks", market=True) == 0

        postcommit_crash("receive", run_ids[0], received_is_committed)
        received_is_committed()
        for run_id in run_ids:
            with pytest.raises(store.Conflict, match="acknowledgement pending"):
                run_once(*args(run_id), capture_publisher_event=True)
        restart("receive", expected=f"received={published_count}")
        received_is_committed()

        def ack_is_committed():
            assert count("market.publisher_reference_acks", market=True) == published_count
            assert_checkpoint("ack", published_count)
            assert count("workflow.committed_interrupt_receipts", run_ids[0]) == 0

        postcommit_crash("ack", run_ids[0], ack_is_committed)
        restart("ack", expected=f"acknowledged={published_count}")
        ack_is_committed()

        for run_id in run_ids:

            def captured_is_committed(run_id=run_id):
                assert count("workflow.committed_interrupt_receipts", run_id) == 1
                assert count("workflow.committed_interrupt_receipt_outcomes", run_id) == 0
                with psycopg.connect(dry) as conn:
                    ordinal, receipt, digest = conn.execute(
                        "SELECT ordinal,receipt,receipt_hash "
                        "FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                        (run_id,),
                    ).fetchone()
                    assert ordinal == 1 and canonical_sha256(receipt) == digest

            postcommit_crash("capture", run_id, captured_is_committed)
            restart("capture", run_id, expected="idle")
            captured_is_committed()

        with psycopg.connect(dry) as conn:
            rows = [
                conn.execute(
                    "SELECT receipt,receipt_hash "
                    "FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                    (run_id,),
                ).fetchone()
                for run_id in run_ids
            ]
            assert (
                rows[0][0]["event_origin"]["event_id"] == (rows[1][0]["event_origin"]["event_id"])
            )
            assert rows[0][1] != rows[1][1]

        # A shared reference tamper after the durable acknowledgement must
        # still refuse a fresh-process Stop; restoring it is test-admin only.
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            original = conn.execute(
                "SELECT ordinal,receipt_hash FROM workflow.publisher_reference_inbox "
                "ORDER BY ordinal DESC LIMIT 1"
            ).fetchone()
            assert original is not None
            conn.execute(
                "UPDATE workflow.publisher_reference_inbox SET receipt_hash=%s WHERE ordinal=%s",
                ("0" * 64, original[0]),
            )
        cmd, env = child_command("stop", run_ids[0])
        denied = subprocess.run(
            cmd,
            cwd=backend_root,
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        assert denied.returncode != 0
        assert "TEST_WORKER_FAILED:Conflict" in denied.stderr
        assert count("workflow.committed_interrupt_receipt_outcomes", run_ids[0]) == 0
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.publisher_reference_inbox SET receipt_hash=%s WHERE ordinal=%s",
                (original[1], original[0]),
            )

        for run_id in run_ids:

            def stop_is_committed(run_id=run_id):
                assert count("workflow.committed_interrupt_receipt_outcomes", run_id) == 1
                assert count("workflow.committed_mixed_interrupts", run_id) == 1
                assert count("workflow.committed_mixed_action_attempts", run_id) == 0
                with psycopg.connect(dry) as conn:
                    (outcome, digest) = conn.execute(
                        "SELECT outcome,outcome_hash "
                        "FROM workflow.committed_interrupt_receipt_outcomes "
                        "WHERE run_id=%s AND ordinal=1",
                        (run_id,),
                    ).fetchone()
                    assert outcome["result"] == "stopped"
                    assert canonical_sha256(outcome) == digest

            postcommit_crash("stop", run_id, stop_is_committed)
            restart("stop", run_id, expected="stopped")
            stop_is_committed()
            restart(
                "audit",
                run_id,
                expected="publisher_chain_verified receipts=1 outcomes=1 terminal=True",
            )

        for run_id in run_ids:

            def completion_is_committed(run_id=run_id):
                assert count("workflow.publisher_workflow_completions", run_id) == 1
                assert count("workflow.committed_mixed_action_attempts", run_id) == 0
                with psycopg.connect(dry) as conn:
                    assert conn.execute(
                        "SELECT processed_receipt_ordinal "
                        "FROM workflow.publisher_workflow_checkpoint WHERE run_id=%s",
                        (run_id,),
                    ).fetchone() == (1,)
                    assert conn.execute(
                        "SELECT receipt_ordinal,result "
                        "FROM workflow.publisher_workflow_completions WHERE run_id=%s",
                        (run_id,),
                    ).fetchall() == [(1, "stopped")]

            postcommit_crash("complete", run_id, completion_is_committed)
            restart("complete", run_id, expected="completed=1")
            completion_is_committed()

        assert count("workflow.publisher_reference_inbox") == published_count
        assert count("market.publisher_reference_acks", market=True) == published_count

"""Session93: simultaneous full recovery one-shots with genuine PG17 Lock waits.

Isolated synthetic dates and source data, genuine application session/CSRF,
PostgreSQL runtime/read roles, real workers with independent PIDs, and DB
two simultaneous OS coordinators, shared Inbox/Ack and Run-isolated Stop.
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
def test_simultaneous_independent_one_shots_release_locked_inbox_pg17(monkeypatch):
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
                evidence="Session93 private test",
                fetch=True,
                storage=True,
            )
            set_permission(
                conn,
                "yfinance",
                approved=True,
                evidence="Session93 private test",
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
                "session93-seed",
                "4.4",
                simulated - timedelta(seconds=2),
                simulated - timedelta(seconds=2),
                simulated - timedelta(seconds=2),
            )
        )
        run_ids = ("session93-owner-stop-a", "session93-owner-stop-b")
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

        # One current, genuinely witnessed post-Genesis original is enough.
        # The uncommitted holder acts ONLY on the global DRY_RUN Inbox, while
        # both full one-shots must independently obtain Owner permission.
        simulated += timedelta(seconds=2)
        write(
            Candidate(
                "UST_10Y",
                "session93-stop-crossing",
                "4.7",
                simulated - timedelta(seconds=1),
                simulated - timedelta(seconds=1),
                simulated - timedelta(seconds=1),
            )
        )
        with psycopg.connect(writer) as market:
            assert market.execute(
                "SELECT count(*),max(ordinal) FROM market.publisher_journal_events"
            ).fetchone() == (6, 6)

        backend_root = Path(__file__).resolve().parents[1]
        holder_script = Path(__file__).with_name("_publisher_restart_worker.py")
        coordinator_script = Path(__file__).with_name("_publisher_recovery_once_worker.py")
        child_ids = set()

        def child_env(tag, run_id):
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
                    "AUTOAXE_TEST_RUN_ID": run_id,
                    "PYTHONPATH": str(backend_root / "src")
                    + os.pathsep
                    + env.get("PYTHONPATH", ""),
                }
            )
            env.pop("PGOPTIONS", None)
            return env

        def launch(script, tag, run_id, *options):
            return subprocess.Popen(
                [sys.executable, "-u", str(script), *options],
                cwd=backend_root,
                env=child_env(tag, run_id),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )

        def kill_test_tree(proc):
            if proc.poll() is not None:
                return
            if os.name == "nt":
                # On Windows the venv Python launcher may not be the PID
                # of its Python child. Terminate THIS test tree only.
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

        def holder_uncommitted(proc):
            assert proc.stdout is not None
            ready = queue.Queue()
            threading.Thread(target=lambda: ready.put(proc.stdout.readline()), daemon=True).start()
            line = ready.get(timeout=30)
            assert line.startswith("UNCOMMITTED:receive:pid="), (line, proc.poll())
            pid = int(line.strip().split("pid=")[1])
            assert pid != os.getpid() and pid not in child_ids
            if os.name != "nt":
                assert pid == proc.pid
            assert proc.poll() is None
            child_ids.add(pid)

        def wait_for_both_actual_locks(procs):
            # Popen or a preflight marker is never evidence of PostgreSQL
            # contention. Wait for the *server* to report both separate
            # client backends currently waiting on a Lock in DRY_RUN.
            targets = {"s93_recovery_a", "s93_recovery_b"}
            observed = {}
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                assert all(proc.poll() is None for proc in procs), (
                    "one-shot exited before both real PG Lock waits",
                    [proc.poll() for proc in procs],
                )
                with psycopg.connect(admin, dbname="autoaxe_dry_run") as control:
                    rows = control.execute(
                        "SELECT application_name,pid,wait_event_type,wait_event "
                        "FROM pg_stat_activity "
                        "WHERE datname=%s AND application_name=ANY(%s)",
                        ("autoaxe_dry_run", list(targets)),
                    ).fetchall()
                observed = {
                    tag: (pid, wait_type, wait_event) for tag, pid, wait_type, wait_event in rows
                }
                if all(tag in observed and observed[tag][1] == "Lock" for tag in targets):
                    assert observed["s93_recovery_a"][0] != (observed["s93_recovery_b"][0])
                    return observed
                time.sleep(0.08)
            pytest.fail(f"two real PostgreSQL Lock waits not observed: {observed!r}")

        holder = launch(
            holder_script,
            "s93_reference_holder",
            run_ids[0],
            "receive",
            "--run-id",
            run_ids[0],
            "--kill-before-commit",
        )
        one_shots = []
        try:
            holder_uncommitted(holder)
            with psycopg.connect(dry) as local:
                assert local.execute(
                    "SELECT count(*) FROM workflow.publisher_reference_inbox"
                ).fetchone() == (0,)
                assert local.execute(
                    "SELECT count(*) FROM workflow.committed_interrupt_receipts"
                ).fetchone() == (0,)
            one_shots = [
                launch(coordinator_script, tag, run_id)
                for tag, run_id in zip(("s93_recovery_a", "s93_recovery_b"), run_ids, strict=True)
            ]
            waits = wait_for_both_actual_locks(one_shots)
            assert len(waits) == 2 and holder.poll() is None
            # Both new full coordinators are blocked on the uncommitted
            # single global Inbox checkpoint. No global inbox/acks can be
            # visible from the first holder's uncommitted transaction.
            with psycopg.connect(dry) as local:
                assert local.execute(
                    "SELECT count(*) FROM workflow.publisher_reference_inbox"
                ).fetchone() == (0,)
            with psycopg.connect(writer) as market:
                assert market.execute(
                    "SELECT count(*) FROM market.publisher_reference_acks"
                ).fetchone() == (0,)

            kill_test_tree(holder)
            _, holder_stderr = holder.communicate(timeout=30)
            assert holder.returncode != 0, holder_stderr
            results = []
            for proc in one_shots:
                out, err = proc.communicate(timeout=90)
                assert proc.returncode == 0, (proc.pid, out, err)
                lines = [
                    line for line in out.splitlines() if line.startswith("RESULT:recovery:pid=")
                ]
                assert len(lines) == 1, (out, err)
                child_pid = int(lines[0].split(":pid=")[1].split(":")[0])
                assert child_pid != os.getpid() and child_pid not in child_ids
                child_ids.add(child_pid)
                assert lines[0].count(":stopped:") == 1
                assert "capture:1,stop:1,audit:1,complete:1,verify:1" in lines[0]
                results.append(lines[0])
            for run_id in run_ids:
                assert sum(f"run={run_id}:stopped:" in row for row in results) == 1
        finally:
            for proc in one_shots:
                if proc.poll() is None:
                    kill_test_tree(proc)
                proc.communicate(timeout=30)
            if holder.poll() is None:
                kill_test_tree(holder)
            holder.communicate(timeout=30)

        # Actual PostgreSQL ledger proves that two concurrent *full* calls
        # serialized one global Inbox/Ack while they independently committed
        # their own stop-only Receipt, Outcome and Completion exactly once.
        with psycopg.connect(dry) as local:
            assert local.execute(
                "SELECT count(*),max(ordinal) FROM workflow.publisher_reference_inbox"
            ).fetchone() == (6, 6)
            assert local.execute(
                "SELECT received_ordinal FROM workflow.publisher_reference_checkpoint"
            ).fetchone() == (6,)
            saved = []
            for run_id in run_ids:
                rows = local.execute(
                    "SELECT ordinal,receipt,receipt_hash "
                    "FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                    (run_id,),
                ).fetchall()
                assert len(rows) == 1 and rows[0][0] == 1
                assert canonical_sha256(rows[0][1]) == rows[0][2]
                assert rows[0][1]["run_id"] == run_id
                saved.append(rows[0])
                assert local.execute(
                    "SELECT count(*) FROM workflow.committed_interrupt_receipt_outcomes "
                    "WHERE run_id=%s",
                    (run_id,),
                ).fetchone() == (1,)
                assert local.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_interrupts WHERE run_id=%s",
                    (run_id,),
                ).fetchone() == (1,)
                assert local.execute(
                    "SELECT receipt_ordinal,result "
                    "FROM workflow.publisher_workflow_completions WHERE run_id=%s",
                    (run_id,),
                ).fetchall() == [(1, "stopped")]
                assert local.execute(
                    "SELECT processed_receipt_ordinal "
                    "FROM workflow.publisher_workflow_checkpoint WHERE run_id=%s",
                    (run_id,),
                ).fetchone() == (1,)
                assert local.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_action_attempts WHERE run_id=%s",
                    (run_id,),
                ).fetchone() == (0,)
            assert (
                saved[0][1]["event_origin"]["event_id"] == (saved[1][1]["event_origin"]["event_id"])
            )
            assert saved[0][2] != saved[1][2]
        with psycopg.connect(writer) as market:
            assert market.execute(
                "SELECT count(*),max(ordinal) FROM market.publisher_journal_events"
            ).fetchone() == (6, 6)
            assert market.execute(
                "SELECT count(*),max(ordinal) FROM market.publisher_reference_acks"
            ).fetchone() == (6, 6)
            assert market.execute(
                "SELECT acknowledged_ordinal FROM market.publisher_reference_ack_checkpoint"
            ).fetchone() == (6,)

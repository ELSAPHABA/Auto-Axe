"""Session72 isolated PG17: multiple Group frames can share an original event."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from test_workflow_core import edge, graph_data, node
from test_workflow_db import IMAGE, ISSUER, ORIGIN, OWNER, ROOT, SCOPES
from test_workflow_intraday_market import NOW, REFERENCE, group, price
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.equity_price import SOURCE
from autoaxe.domain.market import Candidate
from autoaxe.domain.stock_groups import GroupPolicy
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.workflow_mixed_clock_cli import run_once as mixed_clock_once
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session


@pytest.mark.integration
def test_multi_group_shared_source_and_serial_workers_pg17(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    simulated = NOW
    real_market_snapshot = ingress.market_snapshot

    def snapshot(conn):
        real_market_snapshot(conn)
        return simulated

    monkeypatch.setattr(ingress, "market_snapshot", snapshot)
    definition = group()
    other_group = definition.model_copy(
        update={"group_id": "regular-prices-secondary", "name": "Secondary regular prices"}
    )
    policy = GroupPolicy(
        as_of=NOW,
        reference_at=REFERENCE,
        session_id="2026-11-25",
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
    other_pin = {
        "group_id": other_group.group_id,
        "group_version": other_group.version,
        "group_checksum": other_group.checksum(),
        "policy_checksum": policy.checksum(),
        "metric": "GROUP_AVG_RETURN",
    }
    graph = Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "isolated-multi-group-serial-outbox",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node("c", "indicator", series_id="UST_10Y", unit="percent", threshold="6"),
                node(
                    "order",
                    "intent",
                    instrument_id="XNAS:NVDA:equity",
                    price_series_id="NVDA_REGULAR_PRICE",
                    side="BUY",
                    quantity="1",
                ),
                node("halt", "group_condition", **pin, threshold="15"),
                node("second-group", "group_condition", **other_pin, threshold="999"),
                node("interrupt", "stop"),
            ],
            "edges": [edge("c", "order"), edge("halt", "interrupt")],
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

        def dsn(db, role="runtime"):
            user = db + "_" + role
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app, dry = dsn("autoaxe_app"), dsn("autoaxe_dry_run")
        writer, reader = dsn("autoaxe_market"), dsn("autoaxe_market", "read")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_DRY_RUN_RUNTIME_DSN", dry)
        monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", ORIGIN)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES.replace("]", ',"indicators:read"]')),
            )
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, definition, 0)
            store.save_definition(c, OWNER, other_group, 0)
            store.save_definition(c, OWNER, graph, 0)
            sid, csrf = create_session(c, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
        owner = TestClient(create_app(), base_url=ORIGIN)
        owner.cookies.set("__Host-autoaxe-sid", sid)
        owner.cookies.set("__Host-autoaxe-csrf", csrf)
        owner.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})

        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c,
                SOURCE,
                approved=True,
                evidence="isolated-mixed-fixture",
                fetch=True,
                storage=True,
            )
            # Treasury signal is already governed by its catalog grants.
            # Price sources remain informational; only the existing
            # disposable instrument gate may be enabled for DRY_RUN intent.
            set_permission(
                c,
                "yfinance",
                approved=True,
                evidence="isolated-mixed-fixture",
                fetch=True,
                storage=True,
                trading=True,
            )

        def write(candidate):
            with psycopg.connect(writer) as c:
                oid, _, _ = ingest(c, candidate)
                c.execute(
                    "INSERT INTO ops.collector_health(series_id,status,reason,checked_at) "
                    "VALUES (%s,'healthy','fixture',%s) ON CONFLICT(series_id) "
                    "DO UPDATE SET status='healthy',checked_at=excluded.checked_at",
                    (candidate.series_id, simulated),
                )
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                c.execute(
                    "UPDATE market.observations SET ingested_at=%s WHERE observation_id=%s",
                    (candidate.available_at + timedelta(milliseconds=1), oid),
                )
                c.execute(
                    "UPDATE ops.outbox SET envelope=jsonb_set(envelope,"
                    "'{committed_at}',to_jsonb(%s::text)) "
                    "WHERE aggregate_id=%s AND aggregate_version=("
                    "SELECT version FROM market.series_versions WHERE series_id=%s)",
                    (simulated.isoformat(), candidate.series_id, candidate.series_id),
                )

        write(price("NVDA", "100", REFERENCE - timedelta(seconds=2)))
        write(price("QLD", "50", REFERENCE - timedelta(seconds=2)))

        def next_group_price(symbol, value):
            nonlocal simulated
            simulated += timedelta(milliseconds=20)
            write(price(symbol, value, simulated - timedelta(milliseconds=5)))

        def next_scalar(key, value):
            nonlocal simulated
            simulated += timedelta(milliseconds=20)
            stamp = simulated - timedelta(milliseconds=5)
            write(Candidate("UST_10Y", key, value, stamp, stamp, stamp))

        policies = {
            "policies": [
                {
                    "group_id": definition.group_id,
                    "version": definition.version,
                    "policy": policy.model_dump(mode="json"),
                },
                {
                    "group_id": other_group.group_id,
                    "version": other_group.version,
                    "policy": policy.model_dump(mode="json"),
                },
            ]
        }

        def make_run(run_id):
            next_scalar(run_id + "-seed-scalar", "4.4")
            next_group_price("NVDA", "102")
            next_group_price("QLD", "51")
            response = owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": run_id,
                    "workflow_id": graph.workflow_id,
                    "workflow_version": 1,
                    "approval_hash": graph.approval_hash(),
                },
            )
            assert response.status_code == 200, response.text
            response = owner.post(ROOT + f"/dry-runs/{run_id}/mixed-sequence/seed", json=policies)
            assert response.status_code == 200, response.text
            assert response.json()["source_quality_ok"]
            args = (app, dry, reader, OWNER, run_id)
            assert (
                mixed_clock_once(
                    *args, enroll=True, poll_scope="yahoo-treasury", intent_enabled=True
                )
                == "active"
            )
            return args

        serial_id = "multi-group-original-serial-stop"
        serial = make_run(serial_id)
        assert (
            mixed_clock_once(*serial, audit_multi_group_recovery=True) == "receipt_chain_verified"
        )
        assert mixed_clock_once(*serial, capture_multi_group_event=True) == "idle"
        next_scalar("serial-scalar-one", "4.41")
        # Same run row FOR UPDATE lock: one receipt, the second worker idles
        # after observing the first worker's committed original.
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(
                    lambda _: mixed_clock_once(*serial, capture_multi_group_event=True),
                    range(2),
                )
            )
        assert sorted(results) == ["idle", "received_interrupt"]
        assert mixed_clock_once(*serial, capture_multi_group_event=True) == "idle"
        next_group_price("NVDA", "103")
        assert mixed_clock_once(*serial, capture_multi_group_event=True) == "received_interrupt"
        next_scalar("serial-scalar-two", "4.5")
        assert mixed_clock_once(*serial, capture_multi_group_event=True) == "received_interrupt"
        next_group_price("NVDA", "145")
        terminal_at = simulated
        assert mixed_clock_once(*serial, capture_multi_group_event=True) == "received_interrupt"
        next_group_price("NVDA", "105")
        assert mixed_clock_once(*serial, capture_multi_group_event=True) == "received_interrupt"
        with psycopg.connect(dry) as c:
            rows = c.execute(
                "SELECT ordinal,receipt,receipt_hash "
                "FROM workflow.committed_interrupt_receipts "
                "WHERE run_id=%s ORDER BY ordinal",
                (serial_id,),
            ).fetchall()
            assert len(rows) == 5
            assert all(
                row[1]["multi_group_event_witness"]
                and set(row[1]["scalars"]) == {"UST_10Y"}
                and len(row[1]["groups"]) == 2
                and len({g["group_checksum"] for g in row[1]["groups"]}) == 2
                and canonical_sha256(row[1]) == row[2]
                for row in rows
            )
            assert ["scalar" if row[1].get("event_origin") else "group" for row in rows] == [
                "scalar",
                "group",
                "scalar",
                "group",
                "group",
            ]
            assert all(
                bool(row[1].get("event_origin")) != bool(row[1].get("group_event_origin"))
                for row in rows
            )
        # Session73 restart preflight reopens independent connections; it
        # never consumes or modifies an unprocessed receipt.
        assert (
            mixed_clock_once(*serial, audit_multi_group_recovery=True) == "receipt_chain_verified"
        )
        with psycopg.connect(dry) as c:
            assert c.execute(
                "SELECT count(*) FROM workflow.committed_interrupt_receipt_outcomes "
                "WHERE run_id=%s",
                (serial_id,),
            ).fetchone() == (0,)
        assert mixed_clock_once(*serial, capture_multi_group_event=True) == "idle"
        # Tamper an early, no-longer-latest immutable original. The latest
        # source head remains unchanged, but historical audit must fail.
        first_origin = rows[0][1]["event_origin"]["event_id"]
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            original_envelope = c.execute(
                "SELECT envelope FROM ops.outbox WHERE event_id=%s",
                (first_origin,),
            ).fetchone()[0]
            c.execute(
                "UPDATE ops.outbox SET envelope=jsonb_set(envelope,'{payload,revision}',"
                "to_jsonb(999::integer)) WHERE event_id=%s",
                (first_origin,),
            )
        with pytest.raises(store.Conflict, match="scalar original mismatch"):
            mixed_clock_once(*serial, audit_multi_group_recovery=True)
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute(
                "UPDATE ops.outbox SET envelope=%s WHERE event_id=%s",
                (Jsonb(original_envelope), first_origin),
            )
        # Also reject altered DRY_RUN history even if it retains its ordinal.
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
            c.execute(
                "UPDATE workflow.committed_interrupt_receipts "
                "SET receipt=jsonb_set(receipt,'{ordinal}',to_jsonb(99::integer)) "
                "WHERE run_id=%s AND ordinal=2",
                (serial_id,),
            )
        with pytest.raises(store.Conflict, match="receipt integrity"):
            mixed_clock_once(*serial, audit_multi_group_recovery=True)
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
            c.execute(
                "UPDATE workflow.committed_interrupt_receipts SET receipt=%s "
                "WHERE run_id=%s AND ordinal=2",
                (Jsonb(rows[1][1]), serial_id),
            )
        assert (
            mixed_clock_once(*serial, audit_multi_group_recovery=True) == "receipt_chain_verified"
        )
        assert mixed_clock_once(*serial, interrupt_only=True) == "stopped"
        with psycopg.connect(dry) as c:
            stop_at, evidence = c.execute(
                "SELECT as_of,evidence FROM workflow.committed_mixed_interrupts WHERE run_id=%s",
                (serial_id,),
            ).fetchone()
            assert stop_at == terminal_at
            assert evidence["interrupt_receipt_hash"] == rows[3][2]
            assert c.execute(
                "SELECT ordinal,outcome->>'result' "
                "FROM workflow.committed_interrupt_receipt_outcomes "
                "WHERE run_id=%s ORDER BY ordinal",
                (serial_id,),
            ).fetchall() == [(1, "clear"), (2, "clear"), (3, "clear"), (4, "stopped")]
            assert c.execute(
                "SELECT count(*) FROM workflow.committed_mixed_action_attempts WHERE run_id=%s",
                (serial_id,),
            ).fetchone() == (0,)

        # A different run with one consumed clear receipt is still auditable
        # after process restart, including its immutable outcome hash.
        clear_id = "multi-group-recovery-consumed-clear"
        clear = make_run(clear_id)
        next_scalar("recovery-clear-scalar-one", "4.41")
        assert mixed_clock_once(*clear, capture_multi_group_event=True) == "received_interrupt"
        assert mixed_clock_once(*clear, interrupt_only=True) == "observed"
        assert mixed_clock_once(*clear, audit_multi_group_recovery=True) == "receipt_chain_verified"
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
            old_outcome_hash = c.execute(
                "SELECT outcome_hash FROM workflow.committed_interrupt_receipt_outcomes "
                "WHERE run_id=%s AND ordinal=1",
                (clear_id,),
            ).fetchone()[0]
            c.execute(
                "UPDATE workflow.committed_interrupt_receipt_outcomes "
                "SET outcome_hash=%s WHERE run_id=%s AND ordinal=1",
                ("0" * 64, clear_id),
            )
        with pytest.raises(store.Conflict, match="outcome"):
            mixed_clock_once(*clear, audit_multi_group_recovery=True)
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
            c.execute(
                "UPDATE workflow.committed_interrupt_receipt_outcomes "
                "SET outcome_hash=%s WHERE run_id=%s AND ordinal=1",
                (old_outcome_hash, clear_id),
            )
        assert mixed_clock_once(*clear, audit_multi_group_recovery=True) == "receipt_chain_verified"

        collision_id = "multi-group-original-unordered"
        collision = make_run(collision_id)
        next_scalar("mixed-collision-scalar", "4.45")
        next_group_price("NVDA", "103")
        with pytest.raises(store.Conflict, match="unordered simultaneous"):
            mixed_clock_once(*collision, capture_multi_group_event=True)
        with pytest.raises(store.Conflict, match="unordered simultaneous"):
            mixed_clock_once(*collision, audit_multi_group_recovery=True)
        with psycopg.connect(dry) as c:
            assert c.execute(
                "SELECT count(*) FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                (collision_id,),
            ).fetchone() == (0,)

        gap_id = "multi-group-original-gap"
        gap = make_run(gap_id)
        next_scalar("mixed-gap-scalar-1", "4.45")
        next_scalar("mixed-gap-scalar-2", "4.46")
        with pytest.raises(store.Conflict, match="skipped source event"):
            mixed_clock_once(*gap, capture_multi_group_event=True)
        with pytest.raises(store.Conflict, match="skipped source event"):
            mixed_clock_once(*gap, audit_multi_group_recovery=True)
        with psycopg.connect(dry) as c:
            assert c.execute(
                "SELECT count(*) FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                (gap_id,),
            ).fetchone() == (0,)

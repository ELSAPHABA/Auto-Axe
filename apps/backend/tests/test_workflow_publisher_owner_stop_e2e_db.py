"""Session84: owner HTTP -> real Run enrollment -> Publisher -> Stop-first PG17.

Isolated synthetic dates and source data, genuine application session/CSRF,
PostgreSQL runtime/read roles and the production one-shot entrypoints. No
external source, autonomous worker, broker or actual order is contacted.
"""

import secrets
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
from autoaxe.infrastructure import workflow_publisher_delivery as delivery
from autoaxe.infrastructure import workflow_publisher_processing as processing
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session


@pytest.mark.integration
def test_owner_session_to_publisher_genesis_captured_stop_and_completion_pg17(monkeypatch):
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
            "workflow_id": "publisher-owner-stop-e2e",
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
                evidence="Session84 private test",
                fetch=True,
                storage=True,
            )
            set_permission(
                conn,
                "yfinance",
                approved=True,
                evidence="Session84 private test",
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
                "session84-seed",
                "4.4",
                simulated - timedelta(seconds=2),
                simulated - timedelta(seconds=2),
                simulated - timedelta(seconds=2),
            )
        )
        run_id = "session84-checked-owner-stop"
        request = {
            "run_id": run_id,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": graph.approval_hash(),
        }
        assert unauthenticated.post(ROOT + "/dry-runs", json=request).status_code in (401, 403)
        # Owner-only APIs may hide another user's workflow with a 404
        # rather than disclosing its existence; rejection is the invariant.
        assert outsider.post(ROOT + "/dry-runs", json=request).status_code in (401, 403, 404)
        assert missing_csrf.post(ROOT + "/dry-runs", json=request).status_code in (401, 403)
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

        args = (app, dry, reader, OWNER, run_id)
        assert (
            run_once(
                *args,
                enroll=True,
                publisher_fenced_enroll=True,
                poll_scope="yahoo-treasury",
                intent_enabled=True,
            )
            == "active"
        )
        with psycopg.connect(dry) as conn:
            assert conn.execute(
                "SELECT count(*) FROM workflow.publisher_capture_anchors WHERE run_id=%s",
                (run_id,),
            ).fetchone() == (1,)
        with pytest.raises(store.Conflict, match="requires fenced receipt lane"):
            run_once(*args, capture_market_event=True)
        with pytest.raises(PermissionError, match="configured owner"):
            run_once(app, dry, reader, OTHER, run_id, capture_publisher_event=True)

        simulated += timedelta(seconds=2)
        write(
            Candidate(
                "UST_10Y",
                "session84-stop-crossing",
                "4.7",
                simulated - timedelta(seconds=1),
                simulated - timedelta(seconds=1),
                simulated - timedelta(seconds=1),
            )
        )
        with pytest.raises(store.Conflict, match="consumer checkpoint missing"):
            run_once(*args, capture_publisher_event=True)
        with psycopg.connect(reader) as market, psycopg.connect(dry) as conn:
            delivery.receive(market, conn)
        with pytest.raises(store.Conflict, match="acknowledgement pending"):
            run_once(*args, capture_publisher_event=True)
        with psycopg.connect(dry) as conn, psycopg.connect(writer) as market:
            delivery.acknowledge(conn, market)
        assert run_once(*args, capture_publisher_event=True) == "received_interrupt"
        assert run_once(*args, capture_publisher_event=True) == "idle"
        assert run_once(*args, audit_publisher_recovery=True) == (
            "publisher_chain_verified receipts=1 outcomes=0 terminal=False"
        )
        with psycopg.connect(dry) as conn:
            stored = conn.execute(
                "SELECT ordinal,receipt,receipt_hash FROM workflow.committed_interrupt_receipts "
                "WHERE run_id=%s",
                (run_id,),
            ).fetchone()
            assert stored is not None
            assert stored[0] == 1
            assert stored[1]["event_origin"]["series_id"] == "UST_10Y"
            assert canonical_sha256(stored[1]) == stored[2]
            assert conn.execute(
                "SELECT count(*) FROM workflow.committed_interrupt_receipt_outcomes "
                "WHERE run_id=%s",
                (run_id,),
            ).fetchone() == (0,)

        # A valid committed Receipt does not give Stop clearance when its
        # independently received reference proof is subsequently altered.
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            last_reference = conn.execute(
                "SELECT ordinal,receipt_hash FROM workflow.publisher_reference_inbox "
                "WHERE consumer=%s ORDER BY ordinal DESC LIMIT 1",
                (delivery.CONSUMER,),
            ).fetchone()
            assert last_reference is not None
            conn.execute(
                "UPDATE workflow.publisher_reference_inbox SET receipt_hash=%s "
                "WHERE consumer=%s AND ordinal=%s",
                ("0" * 64, delivery.CONSUMER, last_reference[0]),
            )
        with pytest.raises(store.Conflict, match="durable Inbox/Ack binding"):
            run_once(*args, interrupt_only=True)
        with psycopg.connect(dry) as conn:
            assert conn.execute(
                "SELECT count(*) FROM workflow.committed_interrupt_receipt_outcomes "
                "WHERE run_id=%s",
                (run_id,),
            ).fetchone() == (0,)
            assert conn.execute(
                "SELECT count(*) FROM workflow.committed_mixed_interrupts WHERE run_id=%s",
                (run_id,),
            ).fetchone() == (0,)
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.publisher_reference_inbox SET receipt_hash=%s "
                "WHERE consumer=%s AND ordinal=%s",
                (last_reference[1], delivery.CONSUMER, last_reference[0]),
            )

        assert run_once(*args, interrupt_only=True) == "stopped"
        assert run_once(*args, audit_publisher_recovery=True) == (
            "publisher_chain_verified receipts=1 outcomes=1 terminal=True"
        )
        with psycopg.connect(dry) as conn:
            saved_stop = conn.execute(
                "SELECT as_of,evidence,evidence_hash FROM workflow.committed_mixed_interrupts "
                "WHERE run_id=%s",
                (run_id,),
            ).fetchone()
            assert saved_stop is not None
            assert canonical_sha256(saved_stop[1]) == saved_stop[2]
            assert saved_stop[1]["interrupt_receipt_hash"] == stored[2]
            outcome = conn.execute(
                "SELECT outcome,outcome_hash FROM workflow.committed_interrupt_receipt_outcomes "
                "WHERE run_id=%s AND ordinal=1",
                (run_id,),
            ).fetchone()
            assert outcome is not None
            assert outcome[0]["result"] == "stopped"
            assert canonical_sha256(outcome[0]) == outcome[1]
            assert conn.execute(
                "SELECT count(*) FROM workflow.committed_mixed_action_attempts WHERE run_id=%s",
                (run_id,),
            ).fetchone() == (0,)
        with psycopg.connect(dry) as conn, psycopg.connect(reader) as market:
            result = processing.reconcile(conn, market, owner=OWNER, run_id=run_id)
            assert (result.before, result.after) == (0, 1)
        with psycopg.connect(dry) as conn:
            assert conn.execute(
                "SELECT receipt_ordinal,result FROM workflow.publisher_workflow_completions "
                "WHERE run_id=%s",
                (run_id,),
            ).fetchall() == [(1, "stopped")]
        assert run_once(*args, interrupt_only=True) == "stopped"

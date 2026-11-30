"""PG17 reset-anchor rollover, retained history and original segment audit."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from psycopg.errors import InsufficientPrivilege
from test_workflow_db import IMAGE, OWNER, SCOPES
from test_workflow_market_ingress import market_graph
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.market import Candidate
from autoaxe.domain.workflow_calendar import XNYS_VERSION, new_cycle
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.workflow_market_ingress_cli import run_once
from autoaxe.infrastructure import market_store
from autoaxe.infrastructure import workflow_ingress_evaluation as evaluation
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission


@pytest.mark.integration
def test_committed_reset_anchor_rotation_and_original_audit(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    monkeypatch.setattr(evaluation, "MAX_FRAMES", 1)
    monkeypatch.setattr(evaluation, "MAX_CLOCK_FRAMES", 1)
    real_snapshot = ingress.market_snapshot
    simulated = None

    def snapshot(market):
        nonlocal simulated
        actual = real_snapshot(market)
        if simulated is None:
            return actual
        simulated += timedelta(milliseconds=1)
        return max(actual, simulated)

    monkeypatch.setattr(ingress, "market_snapshot", snapshot)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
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
        reader, writer = dsn("autoaxe_market", "read"), dsn("autoaxe_market")
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES.replace("]", ',"indicators:read"]')),
            )
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c,
                "yfinance",
                approved=True,
                evidence="disposable-anchor-fixture",
                fetch=True,
                storage=True,
                trading=True,
            )
        raw = market_graph().model_dump(mode="json")
        raw["reset_policy"]["calendar_version"] = XNYS_VERSION
        graph = Graph.model_validate(raw)
        run_id = "anchor-run"
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, graph, 0)
            payload = store.reserve_run(
                c, OWNER, run_id, graph.workflow_id, 1, graph.approval_hash()
            )
        with psycopg.connect(dry) as c:
            store.import_run(c, OWNER, run_id, payload)
        with psycopg.connect(app) as c:
            store.acknowledge_run(c, OWNER, run_id, payload)
        args = (app, dry, reader, OWNER, run_id)
        assert run_once(*args, enroll=True) == "active"

        def write(key):
            stamp = datetime.now(UTC) - timedelta(seconds=1)
            with psycopg.connect(writer) as c:
                ingest(c, Candidate("UST_10Y", key, "4.2", stamp, stamp, stamp))
                c.execute(
                    "INSERT INTO ops.collector_health(series_id,status,reason) "
                    "VALUES ('UST_10Y','healthy','fixture') ON CONFLICT(series_id) "
                    "DO UPDATE SET checked_at=clock_timestamp()"
                )
            assert run_once(*args) == "received"

        write("initial")
        assert run_once(*args, clock=True) == "idle"
        assert run_once(*args, evaluate=True) == "evaluated"
        write("pending-before-reset")
        assert run_once(*args, evaluate=True) == "waiting_checkpoint"
        assert run_once(*args, audit_through=1) == "audit_not_found"
        with psycopg.connect(dry) as c:
            first_at = c.execute(
                "SELECT as_of FROM workflow.market_ingress_evaluations WHERE ordinal=1"
            ).fetchone()[0]
            assert c.execute(
                "SELECT result FROM workflow.market_ingress_polls WHERE kind='event'"
            ).fetchone() == ("waiting_checkpoint",)
        assert run_once(*args, clock=True) == "clocked"
        simulated = new_cycle(first_at, 1, XNYS_VERSION).last_close
        # Reset is allowed after clock budget exhaustion, with atomic rollback.
        with (
            psycopg.connect(app) as a,
            psycopg.connect(dry) as m,
            psycopg.connect(reader) as r,
        ):
            digest = store.check_import(a, OWNER, run_id)
            assert evaluation.consume(a, m, r, OWNER, run_id, digest, clock_only=True) == "clocked"
            m.rollback()
        with psycopg.connect(dry) as c:
            assert c.execute("SELECT count(*) FROM workflow.market_ingress_anchors").fetchone() == (
                0,
            )
            assert c.execute(
                "SELECT count(*) FROM workflow.market_ingress_evaluations"
            ).fetchone() == (2,)
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: run_once(*args, clock=True), range(2)))
        assert sorted(replies) == ["clocked", "idle"]
        assert run_once(*args, audit_through=3) == "audited"
        assert run_once(*args, evaluate=True) == "evaluated"
        assert run_once(*args, evaluate=True) == "idle"
        # Cross the old total ordinal limit using a controlled calendar clock.
        # Real disposable rows may become UNKNOWN, never invented.
        for i in range(32):
            simulated = new_cycle(simulated, 1, XNYS_VERSION).last_close
            assert run_once(*args, clock=True) == "clocked"
            write(f"event-{i}")
            assert run_once(*args, evaluate=True) == "evaluated"
        with psycopg.connect(dry) as c:
            count, maximum = c.execute(
                "SELECT count(*),max(ordinal) FROM workflow.market_ingress_evaluations"
            ).fetchone()
            assert count == maximum == 68
            assert c.execute("SELECT count(*) FROM workflow.market_ingress_anchors").fetchone() == (
                33,
            )
            ordinal, anchor, anchor_hash = c.execute(
                "SELECT ordinal,anchor,anchor_hash FROM workflow.market_ingress_anchors "
                "ORDER BY ordinal DESC LIMIT 1"
            ).fetchone()
            assert ordinal == 67 and anchor["previous_ordinal"] == 65
            assert anchor["reset_epoch"] == 33
            assert set(anchor) == {
                "run_id",
                "ordinal",
                "reset_epoch",
                "cycle",
                "previous_ordinal",
                "previous_hash",
                "segment_hash",
                "frame_hash",
                "result_hash",
                "projection_hash",
            }
            assert len(anchor_hash) == 64
            assert c.execute("SELECT evaluation_seq FROM workflow.runs").fetchone() == (0,)
            assert c.execute("SELECT count(*) FROM workflow.intents").fetchone() == (0,)
            with pytest.raises(InsufficientPrivilege), c.transaction():
                c.execute("UPDATE workflow.market_ingress_anchors SET anchor=anchor WHERE false")
        assert run_once(*args, audit_through=67) == "audited"
        assert run_once(*args, evaluate=True) == "idle"
        # A past source event no longer in the suffix requires explicit audit.
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute("DELETE FROM ops.outbox WHERE aggregate_id='UST_10Y' AND aggregate_version=1")
        assert run_once(*args, evaluate=True) == "idle"
        assert run_once(*args, audit_through=3) == "blocked"
        with psycopg.connect(dry) as c:
            assert c.execute(
                "SELECT status,reason FROM workflow.market_ingress_runs WHERE run_id=%s", (run_id,)
            ).fetchone() == ("blocked", "consumer_reference_or_replay_integrity")
            assert c.execute(
                "SELECT count(*) FROM workflow.market_ingress_evaluations"
            ).fetchone() == (68,)

        # Exercise the actual production interval within a single regular
        # session, using disposable future-dated observations and a consistent
        # controlled clock for the market producer and consumer.
        monkeypatch.setattr(evaluation, "MAX_FRAMES", 32)
        monkeypatch.setattr(evaluation, "MAX_CLOCK_FRAMES", 32)
        state_run = "state-anchor-run"
        simulated = new_cycle(simulated, 1, XNYS_VERSION).first_open + timedelta(minutes=1)

        class FixtureTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return simulated.astimezone(tz)

        monkeypatch.setattr(market_store, "datetime", FixtureTime)
        real_event_clock = market_store.event_clock
        monkeypatch.setattr(
            market_store, "event_clock", lambda conn: (real_event_clock(conn)[0], simulated)
        )
        with psycopg.connect(app) as c:
            payload = store.reserve_run(
                c, OWNER, state_run, graph.workflow_id, 1, graph.approval_hash()
            )
        with psycopg.connect(dry) as c:
            store.import_run(c, OWNER, state_run, payload)
        with psycopg.connect(app) as c:
            store.acknowledge_run(c, OWNER, state_run, payload)
        state_args = (app, dry, reader, OWNER, state_run)
        assert run_once(*state_args, enroll=True) == "active"
        assert run_once(*state_args) == "idle"
        assert run_once(*state_args, clock=True) == "idle"
        for i in range(34):
            simulated += timedelta(seconds=1)
            with psycopg.connect(writer) as c:
                stamp = simulated - timedelta(milliseconds=1)
                ingest(c, Candidate("UST_10Y", f"state-{i}", str(4 + i), stamp, stamp, stamp))
                c.execute(
                    "UPDATE ops.collector_health SET checked_at=%s WHERE series_id='UST_10Y'",
                    (simulated,),
                )
            assert run_once(*state_args) == "received"
            if i == 31:
                with (
                    psycopg.connect(app) as a,
                    psycopg.connect(dry) as m,
                    psycopg.connect(reader) as r,
                ):
                    digest = store.check_import(a, OWNER, state_run)
                    assert evaluation.consume(a, m, r, OWNER, state_run, digest) == "evaluated"
                    m.rollback()
                with psycopg.connect(dry) as c:
                    assert c.execute(
                        "SELECT count(*) FROM workflow.market_ingress_anchors WHERE run_id=%s",
                        (state_run,),
                    ).fetchone() == (0,)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(
                        pool.map(lambda _: run_once(*state_args, evaluate=True), range(2))
                    )
                assert sorted(results) == ["evaluated", "idle"]
            else:
                assert run_once(*state_args, evaluate=True) == "evaluated"
        assert run_once(*state_args, audit_through=32) == "audited"
        with psycopg.connect(dry) as c:
            anchor = c.execute(
                "SELECT anchor FROM workflow.market_ingress_anchors WHERE run_id=%s",
                (state_run,),
            ).fetchone()[0]
            assert anchor["kind"] == "state" and anchor["ordinal"] == 32
            assert anchor["reset_epoch"] == 0
            packed = anchor["reference_state"]
            assert len(packed["values"]) == 3
            assert all(
                packed["control"]["memory"]["c"][k] is None
                for k in ("last_value", "baseline", "extreme")
            )
            assert {v["evidence"]["ordinal"] for v in packed["values"]} == {1, 32}
            result = c.execute(
                "SELECT projection FROM workflow.market_ingress_evaluations "
                "WHERE run_id=%s AND ordinal=34",
                (state_run,),
            ).fetchone()[0]
            assert result["source_quality_ok"] is True
            assert result["nodes"]["out"]["effective"] == "TRUE"
            assert c.execute("SELECT count(*) FROM workflow.intents").fetchone() == (0,)
        # The baseline from frame 1 remains necessary even after checkpoint.
        version = next(
            v["evidence"]["version"] for v in packed["values"] if v["field"] == "baseline"
        )
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute(
                "DELETE FROM ops.outbox WHERE aggregate_id='UST_10Y' AND aggregate_version=%s",
                (version,),
            )
        assert run_once(*state_args, evaluate=True) == "blocked"

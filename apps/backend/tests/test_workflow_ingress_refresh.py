"""Committed ingress refresh: real queue/ledger, no external transport."""

import secrets
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from psycopg.errors import InsufficientPrivilege
from test_workflow_core import edge, node
from test_workflow_db import IMAGE, OWNER, SCOPES
from test_workflow_intraday_market import NOW
from test_workflow_market_ingress import market_graph
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.market import Candidate
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.workflow_market_ingress_cli import run_once
from autoaxe.infrastructure import workflow_ingress_evaluation as evaluation
from autoaxe.infrastructure import workflow_ingress_refresh as refresh
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission


def refresh_graph():
    raw = market_graph().model_dump(mode="json")
    raw.update(
        workflow_id="ingress-refresh",
        risk={"refresh_timeout_seconds": 300},
        nodes=[
            node("c", "indicator", series_id="UST_10Y", unit="percent", threshold="4"),
            node("target", "indicator", series_id="UST_5Y", unit="percent", threshold="3"),
            node("other", "indicator", series_id="UST_3M", unit="percent", threshold="3"),
            node("other-target", "indicator", series_id="UST_5Y", unit="percent", threshold="3"),
            node("other-and", "logic", operator="AND"),
            node("and", "logic", operator="AND"),
            node("out", "condition_result"),
        ],
        edges=[
            edge("c", "and"),
            edge("target", "and"),
            edge("and", "out"),
            edge("other", "other-and"),
            edge("other-target", "other-and"),
        ],
    )
    return Graph.model_validate(raw)


@pytest.mark.integration
def test_ingress_refresh_journal_and_barrier(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    simulated = NOW
    original_snapshot = ingress.market_snapshot

    def snapshot(conn):
        original_snapshot(conn)
        return simulated

    monkeypatch.setattr(ingress, "market_snapshot", snapshot)
    monkeypatch.setattr(evaluation, "CHECKPOINT_INTERVAL", 4)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts,
            dbname="postgres",
            user="fixture_admin",
            password=pg.password,
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role="runtime"):
            user = db + "_" + role
            return psycopg.conninfo.make_conninfo(
                **opts,
                dbname=db,
                user=user,
                password=passwords[user],
            )

        app, dry = dsn("autoaxe_app"), dsn("autoaxe_dry_run")
        writer, reader = dsn("autoaxe_market"), dsn("autoaxe_market", "read")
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
                evidence="disposable-refresh",
                fetch=True,
                storage=True,
                trading=True,
            )
        graph = refresh_graph()
        run = "ingress-refresh-run"
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, graph, 0)
            payload = store.reserve_run(c, OWNER, run, graph.workflow_id, 1, graph.approval_hash())
        with psycopg.connect(dry) as c:
            store.import_run(c, OWNER, run, payload)
        with psycopg.connect(app) as c:
            store.acknowledge_run(c, OWNER, run, payload)
            digest = store.check_import(c, OWNER, run)
            auth = c.execute(
                "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s", (OWNER,)
            ).fetchone()[0]
        args = (app, dry, reader, OWNER, run)
        scope = "yahoo-treasury"
        evaluate = dict(evaluate=True, refresh_scope=scope, dispatch_dsn=writer)
        assert run_once(*args, enroll=True, refresh_scope=scope) == "active"
        with pytest.raises(store.Conflict, match="re-enroll"):
            run_once(*args, enroll=True)
        with pytest.raises(store.Conflict, match="scope mismatch"):
            run_once(*args, evaluate=True)

        def write(sid, key, value):
            nonlocal simulated
            simulated += timedelta(milliseconds=20)
            at = simulated - timedelta(milliseconds=5)
            with psycopg.connect(writer) as c:
                oid, _, _ = ingest(c, Candidate(sid, key, value, at, at, at))
                version = c.execute(
                    "SELECT version FROM market.series_versions WHERE series_id=%s",
                    (sid,),
                ).fetchone()[0]
                c.execute(
                    "INSERT INTO ops.collector_health(series_id,status,reason,checked_at) "
                    "VALUES (%s,'healthy','fixture',%s) ON CONFLICT(series_id) "
                    "DO UPDATE SET status='healthy',checked_at=excluded.checked_at",
                    (sid, simulated),
                )
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                c.execute(
                    "UPDATE market.observations SET ingested_at=%s WHERE observation_id=%s",
                    (at + timedelta(milliseconds=1), oid),
                )
                c.execute(
                    "UPDATE ops.outbox SET envelope=jsonb_set(envelope,'{committed_at}',"
                    "to_jsonb(%s::text)) WHERE aggregate_id=%s AND aggregate_version=%s",
                    (simulated.isoformat(), sid, version),
                )

        def tick():
            nonlocal simulated
            simulated += timedelta(milliseconds=10)
            return run_once(*args, **evaluate)

        def history():
            with psycopg.connect(dry) as c:
                return c.execute(
                    "SELECT ordinal,frame,projection FROM workflow.market_ingress_evaluations "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (run,),
                ).fetchall()

        def pending():
            with psycopg.connect(dry) as c:
                return refresh.pending(c, run)

        def audit(ordinal, run_id=run, run_digest=digest):
            with (
                psycopg.connect(app) as a,
                psycopg.connect(dry) as m,
                psycopg.connect(reader) as r,
            ):
                return evaluation.read_history(a, m, r, OWNER, run_id, run_digest, auth, ordinal)

        write("UST_10Y", "low", "3.9")
        write("UST_5Y", "target", "3.1")
        write("UST_3M", "other", "2.9")
        assert run_once(*args) == "received"
        assert run_once(*args, clock=True) == "idle"
        assert tick() == "evaluated"
        assert pending() is None
        write("UST_10Y", "high", "4.2")
        assert run_once(*args) == "received"
        assert tick() == "evaluated"
        gen = pending()
        assert gen and gen.targets == ("UST_5Y",) and gen.parent_ordinal == 2
        assert tick() == "waiting_refresh"
        assert tick() == "waiting_refresh"
        assert len(history()) == 2
        with psycopg.connect(writer) as c:
            jobs = c.execute("SELECT id FROM ops.jobs WHERE kind='collect'").fetchall()
            assert len(jobs) == 1
            assert c.execute("SELECT count(*) FROM ops.workflow_refresh_admissions").fetchone() == (
                1,
            )
        # Receive a newer target while evaluation remains fenced. No transport.
        write("UST_5Y", "new-target", "3.2")
        write("UST_3M", "independent-hit", "3.1")
        assert tick() == "waiting_ingress"
        assert run_once(*args) == "received"
        assert tick() == "waiting_refresh"
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute(
                "UPDATE ops.jobs SET status='succeeded',finished_at=%s WHERE id=%s",
                (simulated, jobs[0][0]),
            )
        assert tick() == "evaluated"
        next_gen = pending()
        assert next_gen and next_gen.generation != gen.generation
        assert next_gen.parent_ordinal == 3 and next_gen.targets == ("UST_5Y",)
        follow = history()[-1]
        assert follow[1]["refresh_generation"] == gen.generation
        assert follow[1]["points"]["UST_5Y"]["version"] == 2
        assert len(follow[1]["points"]["UST_5Y"]["advanced_hashes"]) == 1
        assert follow[2]["source_quality_ok"] and follow[2]["nodes"]["out"]["effective"] == "TRUE"
        assert tick() == "evaluated"
        assert history()[-1][1]["refresh_generation"] == next_gen.generation
        assert pending() is None
        assert tick() == "idle"
        # Re-arm, then cadence reuse is one successful no-advance followup.
        write("UST_10Y", "low2", "3.9")
        assert run_once(*args) == "received" and tick() == "evaluated"
        assert run_once(*args, audit_through=4) == "audited"
        prior_history = history()
        for ordinal in (1, 4, 5):
            verified = audit(ordinal)
            assert verified.ordinal == ordinal
            assert verified.nodes == {
                k: evaluation.NodeResult.model_validate(v)
                for k, v in prior_history[ordinal - 1][2]["nodes"].items()
            }
            assert all(n.value is None for p in verified.paths for n in p.nodes.values())
        assert history() == prior_history
        write("UST_10Y", "high2", "4.3")
        assert run_once(*args) == "received" and tick() == "evaluated"
        assert pending() is not None
        assert tick() == "evaluated"
        assert all(not p["advanced_hashes"] for p in history()[-1][1]["points"].values())
        assert pending() is None and tick() == "idle"
        # Deadline is tested using disposable admin clock manipulation only.
        write("UST_10Y", "low3", "3.9")
        assert run_once(*args) == "received" and tick() == "evaluated"
        write("UST_10Y", "high3", "4.4")
        assert run_once(*args) == "received" and tick() == "evaluated"
        assert pending() is not None
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
            c.execute(
                "UPDATE workflow.market_ingress_refresh SET "
                "created_at=clock_timestamp()-interval '2 seconds',"
                "deadline_at=clock_timestamp()-interval '1 second' "
                "WHERE run_id=%s AND parent_ordinal=9",
                (run,),
            )
        assert tick() == "evaluated"
        assert history()[-1][1]["refresh_rejected"] is True
        assert all(n["effective"] == "UNKNOWN" for n in history()[-1][2]["nodes"].values())
        assert not history()[-1][2]["source_quality_ok"]
        rejected = audit(history()[-1][0])
        assert len(rejected.paths) == 1
        assert not rejected.source_quality_ok
        assert all(e.status == "unevaluated" for e in rejected.paths[0].edges)
        assert pending() is None and tick() == "idle"
        # All inputs must be re-established after a rejected generation.
        write("UST_10Y", "recover-low", "3.8")
        write("UST_5Y", "recover-target", "3.3")
        write("UST_3M", "recover-other", "3.2")
        assert run_once(*args) == "received" and tick() == "evaluated"
        write("UST_10Y", "high4", "4.4")
        assert run_once(*args) == "received" and tick() == "evaluated"
        assert pending() is not None
        with psycopg.connect(dry) as c:
            store.stop_run(c, OWNER, run, digest)
            assert refresh.pending(c, run) is None
            assert c.execute(
                "SELECT status,reason FROM workflow.market_ingress_refresh_outcomes "
                "WHERE run_id=%s ORDER BY ordinal NULLS LAST",
                (run,),
            ).fetchall() == [
                ("applied", "one_followup_evaluation"),
                ("applied", "one_followup_evaluation"),
                ("applied", "one_followup_evaluation"),
                ("rejected", "deadline"),
                ("canceled", "operator_stop"),
            ]
            with pytest.raises(InsufficientPrivilege), c.transaction():
                c.execute("UPDATE workflow.market_ingress_refresh SET epoch=epoch WHERE false")
            assert c.execute("SELECT count(*) FROM workflow.intents").fetchone() == (0,)
        assert run_once(*args) == "stopped"
        assert audit(4).ordinal == 4  # Historical audit does not rearm a stopped run.
        # Independent deterministic regular-session nested graph, reusing the
        # disposable DB and clock; no fixture or source grant escalation.
        child = Graph.model_validate(
            {**market_graph().model_dump(mode="json"), "workflow_id": "audit-child"}
        )
        ref = dict(
            workflow_id=child.workflow_id, workflow_version=1, approval_hash=child.approval_hash()
        )
        parent = Graph.model_validate(
            {
                **market_graph().model_dump(mode="json"),
                "workflow_id": "audit-parent",
                "nodes": [
                    node("left", "workflow_condition", **ref),
                    node("right", "workflow_condition", **ref),
                    node("both", "logic", operator="AND"),
                    node("out", "condition_result"),
                ],
                "edges": [edge("left", "both"), edge("right", "both"), edge("both", "out")],
            }
        )
        nested = "audit-nested-run"
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, child, 0)
            store.save_definition(c, OWNER, parent, 0)
            imported = store.reserve_run(
                c, OWNER, nested, parent.workflow_id, 1, parent.approval_hash()
            )
        with psycopg.connect(dry) as c:
            store.import_run(c, OWNER, nested, imported)
        with psycopg.connect(app) as c:
            store.acknowledge_run(c, OWNER, nested, imported)
            nested_digest = store.check_import(c, OWNER, nested)
        nested_args = (app, dry, reader, OWNER, nested)
        assert run_once(*nested_args, enroll=True) == "active"
        write("UST_10Y", "audit-child-signal", "4.5")
        assert run_once(*nested_args) == "received"
        assert run_once(*nested_args, clock=True) == "idle"
        assert run_once(*nested_args, evaluate=True) == "evaluated"
        nested_audit = audit(1, nested, nested_digest)
        assert {p.path for p in nested_audit.paths} == {(), ("left",), ("right",)}
        assert nested_audit.nodes["out"].effective == "TRUE"
        assert all(p.approval_hash == child.approval_hash() for p in nested_audit.paths if p.path)
        assert all(n.value is None for p in nested_audit.paths for n in p.nodes.values())
        assert all(e.status == "evaluated" for p in nested_audit.paths for e in p.edges)

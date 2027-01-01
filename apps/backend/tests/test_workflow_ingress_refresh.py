"""Committed ingress refresh: real queue/ledger, no external transport."""

import secrets
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import psycopg
import pytest
from psycopg.errors import InsufficientPrivilege
from test_equity_calendar_runtime_fixture import install_runtime_calendar_fixture
from test_workflow_core import edge, node
from test_workflow_db import IMAGE, OWNER, SCOPES
from test_workflow_intraday_market import NOW, group, price
from test_workflow_market_ingress import market_graph
from testcontainers.postgres import PostgresContainer

from autoaxe.application.market_worker import record_health, run_one, submit_collection
from autoaxe.domain import equity_price, workflow_calendar, workflow_committed_clock
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.market import Candidate
from autoaxe.domain.stock_groups import GroupPolicy
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.market_poll_cli import SCOPES as POLL_SCOPES
from autoaxe.entrypoints.workflow_market_ingress_cli import run_once
from autoaxe.entrypoints.workflow_mixed_clock_cli import run_once as mixed_once
from autoaxe.infrastructure import workflow_group_sequence as group_sequence
from autoaxe.infrastructure import workflow_ingress_evaluation as evaluation
from autoaxe.infrastructure import workflow_ingress_refresh as refresh
from autoaxe.infrastructure import workflow_intraday_market as intraday
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_mixed_refresh as mixed_refresh
from autoaxe.infrastructure import workflow_mixed_sequence as mixed_sequence
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.workflow_mixed_preview import MixedPreviewInput, PinnedPolicy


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
def test_ingress_refresh_journal_and_barrier(monkeypatch, tmp_path):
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

        # An already admitted Refresh fences evaluation while independently
        # witnessed originals accumulate. The historical prefix is not a
        # separate refresh outcome and must not dispatch another job.
        batch_run = "refresh-receipt-batch"
        batch_args = (app, dry, reader, OWNER, batch_run)
        with psycopg.connect(app) as c:
            imported = store.reserve_run(
                c, OWNER, batch_run, graph.workflow_id, 1, graph.approval_hash()
            )
        with psycopg.connect(dry) as c:
            store.import_run(c, OWNER, batch_run, imported)
        with psycopg.connect(app) as c:
            store.acknowledge_run(c, OWNER, batch_run, imported)
            batch_digest = store.check_import(c, OWNER, batch_run)
        assert run_once(*batch_args, enroll=True, refresh_scope=scope) == "active"

        def drain_batch():
            assert run_once(*batch_args) == "received"
            # Only this disposable test has a simulated market clock. Keep
            # its durable receipt stamps on that same fixture timeline.
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                c.execute(
                    "UPDATE workflow.market_ingress_refs SET received_at=%s "
                    "WHERE run_id=%s AND received_at>%s",
                    (simulated, batch_run, simulated),
                )

        def batch_tick():
            nonlocal simulated
            simulated += timedelta(milliseconds=10)
            return run_once(*batch_args, **evaluate)

        def batch_history():
            with psycopg.connect(dry) as c:
                return c.execute(
                    "SELECT ordinal,frame,projection FROM workflow.market_ingress_evaluations "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (batch_run,),
                ).fetchall()

        write("UST_10Y", "batch-low", "3.8")
        write("UST_5Y", "batch-target-low", "2.8")
        write("UST_3M", "batch-other-low", "2.8")
        drain_batch()
        assert run_once(*batch_args, clock=True) == "idle"
        assert batch_tick() == "evaluated"
        write("UST_10Y", "batch-trigger", "4.2")
        drain_batch()
        assert batch_tick() == "evaluated"
        with psycopg.connect(dry) as c:
            batch_gen = refresh.pending(c, batch_run)
            assert batch_gen and batch_gen.targets == ("UST_5Y",)
            assert batch_gen.parent_ordinal == 2
        # Reuse the existing disposable collection job to prove the real
        # admission/waiting barrier, without invoking a provider.
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute(
                "UPDATE ops.jobs SET status='queued',finished_at=NULL WHERE id=%s", (jobs[0][0],)
            )
        assert batch_tick() == "waiting_refresh"
        write("UST_5Y", "batch-target-response", "3.2")
        drain_batch()
        for key, value in (
            ("batch-independent-hit1", "3.2"),
            ("batch-independent-low1", "2.8"),
            ("batch-independent-hit2", "3.3"),
            ("batch-independent-low2", "2.7"),
        ):
            write("UST_3M", key, value)
            drain_batch()
        assert batch_tick() == "waiting_refresh"
        assert len(batch_history()) == 2
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute(
                "UPDATE ops.jobs SET status='succeeded',finished_at=%s WHERE id=%s",
                (simulated, jobs[0][0]),
            )
        simulated += timedelta(milliseconds=10)
        with (
            psycopg.connect(app) as a,
            psycopg.connect(dry) as m,
            psycopg.connect(reader) as r,
            psycopg.connect(writer) as w,
        ):
            assert (
                evaluation.consume(
                    a,
                    m,
                    r,
                    OWNER,
                    batch_run,
                    batch_digest,
                    refresh_scope=scope,
                    dispatch_writer=w,
                    refresh_series=frozenset(POLL_SCOPES[scope]),
                )
                == "evaluated"
            )
            trial = m.execute(
                "SELECT ordinal,frame,projection FROM workflow.market_ingress_evaluations "
                "WHERE run_id=%s ORDER BY ordinal",
                (batch_run,),
            ).fetchall()
            assert len(trial) == 8
            m.rollback()
        assert len(batch_history()) == 2
        assert run_once(*batch_args, **evaluate) == "evaluated"
        committed = batch_history()
        assert committed == trial
        prefix = committed[2:7]
        assert all(
            f["pending_refresh"] == batch_gen.generation and f["receipt_merge"]
            for _, f, _ in prefix
        )
        assert [p["nodes"]["other"]["raw"] for _, _, p in prefix] == [
            "FALSE",
            "TRUE",
            "FALSE",
            "TRUE",
            "FALSE",
        ]
        assert all(
            sum(len(p["advanced_hashes"]) for p in f["points"].values()) == 1 for _, f, _ in prefix
        )
        follow = committed[-1][1]
        assert follow["refresh_generation"] == batch_gen.generation
        assert "pending_refresh" not in follow and "receipt_merge" not in follow
        assert all(not p["advanced_hashes"] for p in follow["points"].values())
        assert [g["ordinal"] for g in follow["deferred_refresh"]] == [4, 6]
        assert all(
            g["frame_hash"] == canonical_sha256(committed[g["ordinal"] - 1][1])
            and g["targets"] == ["UST_5Y"]
            for g in follow["deferred_refresh"]
        )
        assert committed[-1][2]["nodes"]["other"]["effective"] == "FALSE"
        with psycopg.connect(dry) as c:
            next_batch = refresh.pending(c, batch_run)
            assert (
                next_batch and next_batch.parent_ordinal == 8 and next_batch.targets == ("UST_5Y",)
            )
            expected = {
                canonical_sha256(
                    [
                        "ingress-refresh-hit-v1",
                        batch_run,
                        batch_gen.epoch,
                        ("other",),
                        p["nodes"]["other"]["input_refs"],
                    ]
                )
                for _, _, p in prefix
                if p["nodes"]["other"]["raw"] == "TRUE"
            }
            assert len(expected) == 2
            assert {key for g in follow["deferred_refresh"] for key in g["keys"]} == expected
            assert {
                r[0]
                for r in c.execute(
                    "SELECT trigger_key FROM workflow.market_ingress_refresh_hits "
                    "WHERE run_id=%s AND generation=%s",
                    (batch_run, next_batch.generation),
                ).fetchall()
            } == expected
            assert c.execute(
                "SELECT status,ordinal FROM workflow.market_ingress_refresh_outcomes "
                "WHERE run_id=%s",
                (batch_run,),
            ).fetchall() == [("applied", 8)]
            assert c.execute(
                "SELECT ordinal FROM workflow.market_ingress_anchors "
                "WHERE run_id=%s ORDER BY ordinal",
                (batch_run,),
            ).fetchall() == [(4,), (8,)]
            assert c.execute("SELECT count(*) FROM workflow.intents").fetchone() == (0,)
            frame = evaluation.Frame.model_validate(prefix[0][1])
            with pytest.raises(ValueError, match="pending receipt merge outcome binding"):
                refresh.verify_outcome(c, frame.model_copy(update={"pending_refresh": "0" * 64}))
        assert run_once(*batch_args, audit_through=4) == "audited"
        assert run_once(*batch_args, audit_through=8) == "audited"
        for ordinal in range(3, 9):
            assert audit(ordinal, batch_run, batch_digest).ordinal == ordinal
        # The selected hit index must remain bound to the exact originating
        # frame groups, not merely to an otherwise valid next generation ID.
        corrupt = sorted(expected)[0]
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
            c.execute(
                "UPDATE workflow.market_ingress_refresh_hits SET trigger_key=%s "
                "WHERE run_id=%s AND trigger_key=%s",
                ("0" * 64, batch_run, corrupt),
            )
        try:
            with pytest.raises(ValueError, match="deferred refresh hit index binding"):
                audit(4, batch_run, batch_digest)
        finally:
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                c.execute(
                    "UPDATE workflow.market_ingress_refresh_hits SET trigger_key=%s "
                    "WHERE run_id=%s AND trigger_key=%s",
                    (corrupt, batch_run, "0" * 64),
                )
        assert audit(4, batch_run, batch_digest).ordinal == 4
        assert batch_tick() == "evaluated"
        assert batch_tick() == "idle"
        assert len(batch_history()) == 9

        # A backlog can already contain the first refresh achievement and
        # subsequent originals before any generation has been created.
        # Stop at that exact receipt and leave the suffix behind the barrier.
        prefix_run = "refresh-first-hit-prefix"
        prefix_args = (app, dry, reader, OWNER, prefix_run)
        with psycopg.connect(app) as c:
            imported = store.reserve_run(
                c, OWNER, prefix_run, graph.workflow_id, 1, graph.approval_hash()
            )
        with psycopg.connect(dry) as c:
            store.import_run(c, OWNER, prefix_run, imported)
        with psycopg.connect(app) as c:
            store.acknowledge_run(c, OWNER, prefix_run, imported)
            prefix_digest = store.check_import(c, OWNER, prefix_run)
        assert run_once(*prefix_args, enroll=True, refresh_scope=scope) == "active"

        def prefix_drain():
            assert run_once(*prefix_args) == "received"
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                c.execute(
                    "UPDATE workflow.market_ingress_refs SET received_at=%s "
                    "WHERE run_id=%s AND received_at>%s",
                    (simulated, prefix_run, simulated),
                )

        def prefix_tick():
            nonlocal simulated
            simulated += timedelta(milliseconds=10)
            return run_once(*prefix_args, **evaluate)

        def prefix_history():
            with psycopg.connect(dry) as c:
                return c.execute(
                    "SELECT ordinal,frame,projection FROM workflow.market_ingress_evaluations "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (prefix_run,),
                ).fetchall()

        write("UST_10Y", "prefix-base-10", "3.8")
        write("UST_5Y", "prefix-base-5", "2.8")
        write("UST_3M", "prefix-base-3", "2.8")
        prefix_drain()
        assert run_once(*prefix_args, clock=True) == "idle"
        assert prefix_tick() == "evaluated"
        for sid, key, value in (
            ("UST_10Y", "prefix-low-10", "3.85"),
            ("UST_3M", "prefix-low-3", "2.85"),
            ("UST_10Y", "prefix-first-hit", "4.2"),
            ("UST_10Y", "prefix-after-hit", "3.8"),
            ("UST_3M", "prefix-independent-hit", "3.2"),
            ("UST_3M", "prefix-independent-low", "2.8"),
        ):
            write(sid, key, value)
            prefix_drain()
        assert run_once(*prefix_args, clock=True) == "idle"
        assert len(prefix_history()) == 1
        simulated += timedelta(milliseconds=10)
        with (
            psycopg.connect(app) as a,
            psycopg.connect(dry) as m,
            psycopg.connect(reader) as r,
            psycopg.connect(writer) as w,
        ):
            assert (
                evaluation.consume(
                    a,
                    m,
                    r,
                    OWNER,
                    prefix_run,
                    prefix_digest,
                    refresh_scope=scope,
                    dispatch_writer=w,
                    refresh_series=frozenset(POLL_SCOPES[scope]),
                )
                == "evaluated"
            )
            trial_prefix = m.execute(
                "SELECT ordinal,frame,projection FROM workflow.market_ingress_evaluations "
                "WHERE run_id=%s ORDER BY ordinal",
                (prefix_run,),
            ).fetchall()
            trial_gen = refresh.pending(m, prefix_run)
            assert trial_gen and trial_gen.parent_ordinal == 4
            assert len(trial_prefix) == 4
            m.rollback()
        assert len(prefix_history()) == 1
        assert run_once(*prefix_args, **evaluate) == "evaluated"
        committed_prefix = prefix_history()
        assert committed_prefix == trial_prefix
        assert all(f["refresh_prefix"] for _, f, _ in committed_prefix[1:])
        assert all("refresh_start" not in f for _, f, _ in committed_prefix[:-1])
        start_frame = committed_prefix[-1][1]
        assert start_frame["refresh_start"]["targets"] == ["UST_5Y"]
        assert committed_prefix[-1][2]["nodes"]["c"]["raw"] == "TRUE"
        with psycopg.connect(dry) as c:
            first_gen = refresh.pending(c, prefix_run)
            assert first_gen and first_gen.generation == trial_gen.generation
            assert first_gen.created_at >= evaluation.Frame.model_validate(start_frame).as_of
            assert c.execute(
                "SELECT count(*) FROM workflow.market_ingress_refresh_outcomes WHERE run_id=%s",
                (prefix_run,),
            ).fetchone() == (0,)
        assert run_once(*prefix_args, audit_through=4) == "audited"
        assert audit(4, prefix_run, prefix_digest).ordinal == 4
        start_key = start_frame["refresh_start"]["keys"][0]
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
            c.execute(
                "UPDATE workflow.market_ingress_refresh_hits SET trigger_key=%s "
                "WHERE run_id=%s AND trigger_key=%s",
                ("0" * 64, prefix_run, start_key),
            )
        try:
            with pytest.raises(ValueError, match="refresh start hit index binding"):
                audit(4, prefix_run, prefix_digest)
        finally:
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                c.execute(
                    "UPDATE workflow.market_ingress_refresh_hits SET trigger_key=%s "
                    "WHERE run_id=%s AND trigger_key=%s",
                    (start_key, prefix_run, "0" * 64),
                )
        assert run_once(*prefix_args, clock=True) == "idle"
        assert len(prefix_history()) == 4
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute(
                "UPDATE ops.jobs SET status='queued',finished_at=NULL WHERE id=%s", (jobs[0][0],)
            )
        assert prefix_tick() == "waiting_refresh"
        write("UST_5Y", "prefix-target-response", "3.2")
        prefix_drain()
        assert run_once(*prefix_args, clock=True) == "idle"
        assert prefix_tick() == "waiting_refresh"
        assert len(prefix_history()) == 4
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute(
                "UPDATE ops.jobs SET status='succeeded',finished_at=%s WHERE id=%s",
                (simulated, jobs[0][0]),
            )
        assert prefix_tick() == "evaluated"
        complete = prefix_history()
        assert len(complete) == 9
        assert complete[:4] == committed_prefix
        assert all(f["pending_refresh"] == first_gen.generation for _, f, _ in complete[4:8])
        assert complete[5][2]["nodes"]["other"]["raw"] == "TRUE"
        assert complete[6][2]["nodes"]["other"]["raw"] == "FALSE"
        assert complete[-1][1]["refresh_generation"] == first_gen.generation
        assert [g["ordinal"] for g in complete[-1][1]["deferred_refresh"]] == [6]
        assert complete[-1][2]["nodes"]["c"]["raw"] == "FALSE"
        with psycopg.connect(dry) as c:
            later = refresh.pending(c, prefix_run)
            assert later and later.parent_ordinal == 9 and later.targets == ("UST_5Y",)
        for ordinal in range(2, 10):
            assert audit(ordinal, prefix_run, prefix_digest).ordinal == ordinal
        assert prefix_tick() == "evaluated"
        assert prefix_tick() == "idle"
        assert len(prefix_history()) == 10
        # A no-hit prefix consumes every ready receipt without a generation.
        write("UST_10Y", "prefix-no-hit1", "3.7")
        prefix_drain()
        write("UST_10Y", "prefix-no-hit2", "3.6")
        prefix_drain()
        assert prefix_tick() == "evaluated"
        no_hit = prefix_history()
        assert len(no_hit) == 12
        assert all(f["refresh_prefix"] and "refresh_start" not in f for _, f, _ in no_hit[-2:])
        with psycopg.connect(dry) as c:
            assert refresh.pending(c, prefix_run) is None
        assert run_once(*prefix_args, audit_through=12) == "audited"
        # An unreceived source head must not be treated as a witnessed backlog.
        write("UST_10Y", "prefix-unreceived", "3.5")
        simulated += timedelta(milliseconds=10)
        assert run_once(*prefix_args, clock=True) == "clocked"
        assert prefix_history()[-1][1]["points"]["UST_10Y"]["reason"] == "await_new_event"

        # A target receipt already witnessed before generation creation is
        # independent of that generation's future collection response.
        prefix_run = "refresh-preexisting-target"
        prefix_args = (app, dry, reader, OWNER, prefix_run)
        with psycopg.connect(app) as c:
            imported = store.reserve_run(
                c, OWNER, prefix_run, graph.workflow_id, 1, graph.approval_hash()
            )
        with psycopg.connect(dry) as c:
            store.import_run(c, OWNER, prefix_run, imported)
        with psycopg.connect(app) as c:
            store.acknowledge_run(c, OWNER, prefix_run, imported)
            prefix_digest = store.check_import(c, OWNER, prefix_run)
        assert run_once(*prefix_args, enroll=True, refresh_scope=scope) == "active"
        for sid, key, value in (
            ("UST_10Y", "witness-base-10", "3.8"),
            ("UST_5Y", "witness-base-5", "2.8"),
            ("UST_3M", "witness-base-3", "2.8"),
        ):
            write(sid, key, value)
        prefix_drain()
        assert run_once(*prefix_args, clock=True) == "idle"
        assert prefix_tick() == "evaluated"
        for sid, key, value in (
            ("UST_10Y", "witness-trigger", "4.2"),
            ("UST_5Y", "witness-independent", "3.2"),
            ("UST_5Y", "witness-low", "2.8"),
        ):
            write(sid, key, value)
            prefix_drain()
        assert prefix_tick() == "evaluated"
        initial = prefix_history()
        assert len(initial) == 2
        parent = evaluation.Frame.model_validate(initial[-1][1])
        with psycopg.connect(dry) as c:
            gen = refresh.pending(c, prefix_run)
            assert gen and gen.targets == ("UST_5Y",)
            witness = refresh.preexisting_receipts(c, prefix_run, gen)
            assert list(witness) == [
                ("UST_5Y", parent.points["UST_5Y"].version + i) for i in (1, 2)
            ]
            assert all(w.received_at < gen.created_at for w in witness.values())
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute(
                "UPDATE ops.jobs SET status='queued',finished_at=NULL WHERE id=%s", (jobs[0][0],)
            )
        assert prefix_tick() == "waiting_refresh"
        write("UST_5Y", "witness-own-response", "3.3")
        prefix_drain()
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute(
                "UPDATE ops.jobs SET status='succeeded',finished_at=%s WHERE id=%s",
                (simulated, jobs[0][0]),
            )
        assert prefix_tick() == "evaluated"
        result = prefix_history()
        assert len(result) == 6
        assert result[:2] == initial
        assert [p["nodes"]["target"]["raw"] for _, _, p in result[2:5]] == [
            "TRUE",
            "FALSE",
            "TRUE",
        ]
        followup = result[-1][1]
        assert [g["ordinal"] for g in followup["deferred_refresh"]] == [3]
        assert followup["deferred_refresh"][0]["frame_hash"] == canonical_sha256(result[2][1])
        with psycopg.connect(dry) as c:
            next_gen = refresh.pending(c, prefix_run)
            assert next_gen and next_gen.parent_ordinal == 6
            assert set(next_gen.targets) == {"UST_10Y", "UST_3M"}
            for _, raw, _ in result[2:5]:
                part = evaluation.Frame.model_validate(raw)
                assert refresh.preexisting_advance(part, "UST_5Y", witness) == (part.ordinal < 5)
        for ordinal in range(2, 7):
            assert audit(ordinal, prefix_run, prefix_digest).ordinal == ordinal
        # A changed receipt timestamp invalidates the creation witness even
        # if the legacy receipt hash (which omits received_at) still matches.
        first = next(iter(witness.values()))
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
            c.execute(
                "UPDATE workflow.market_ingress_refs "
                "SET received_at=received_at+interval '1 microsecond' "
                "WHERE run_id=%s AND series_id=%s AND series_version=%s",
                (prefix_run, first.series_id, first.version),
            )
        try:
            with pytest.raises(ValueError, match="preexisting refresh receipt binding"):
                audit(2, prefix_run, prefix_digest)
        finally:
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                c.execute(
                    "UPDATE workflow.market_ingress_refs SET received_at=%s "
                    "WHERE run_id=%s AND series_id=%s AND series_version=%s",
                    (first.received_at, prefix_run, first.series_id, first.version),
                )
        assert audit(6, prefix_run, prefix_digest).ordinal == 6

        # Real job, receipt, admission and database timestamps. Only the
        # trading-session calendar is replaced for this disposable scenario
        # so it also runs outside regular US trading hours.
        with monkeypatch.context() as live_clock:
            # Only the actual-clock branch can see this synthetic 2027 review.
            # The preceding historical simulations intentionally predate it.
            calendar = install_runtime_calendar_fixture(tmp_path, live_clock)
            live_clock.setattr(ingress, "market_snapshot", original_snapshot)

            def session(day, _version):
                start = datetime.combine(day, time.min, tzinfo=workflow_calendar.NY)
                return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)

            live_clock.setattr(workflow_calendar, "bounds", session)
            live_clock.setattr(workflow_committed_clock, "bounds", session)
            prefix_run = "refresh-admitted-job-originals"
            prefix_args = (app, dry, reader, OWNER, prefix_run)
            with psycopg.connect(app) as c:
                imported = store.reserve_run(
                    c, OWNER, prefix_run, graph.workflow_id, 1, graph.approval_hash()
                )
            with psycopg.connect(dry) as c:
                store.import_run(c, OWNER, prefix_run, imported)
            with psycopg.connect(app) as c:
                store.acknowledge_run(c, OWNER, prefix_run, imported)
                prefix_digest = store.check_import(c, OWNER, prefix_run)
            assert run_once(*prefix_args, enroll=True, refresh_scope=scope) == "active"

            def candidate(sid, key, value):
                # Ingest compares candidate availability against the host
                # Python clock; readers compare with the market DB clock.
                # Bound to the earlier clock with a small safety margin to
                # prevent host/container skew from creating a future event.
                with psycopg.connect(writer) as source_clock:
                    market_now = source_clock.execute("SELECT clock_timestamp()").fetchone()[0]
                at = min(market_now, datetime.now(UTC)) - timedelta(seconds=1)
                return Candidate(sid, key, value, at, at, at)

            def write_real(sid, key, value):
                with psycopg.connect(writer) as c:
                    ingest(c, candidate(sid, key, value))
                    record_health(c, sid, "healthy", "disposable-real-time")

            def drain_real():
                assert run_once(*prefix_args) == "received"
                assert run_once(*prefix_args, clock=True) == "idle"

            for sid, value in (("UST_10Y", "3.8"), ("UST_5Y", "2.8"), ("UST_3M", "2.8")):
                write_real(sid, "real-base-" + sid, value)
            drain_real()
            assert run_once(*prefix_args, **evaluate) == "evaluated"
            write_real("UST_10Y", "real-trigger", "4.2")
            drain_real()
            assert run_once(*prefix_args, **evaluate) == "evaluated"
            with psycopg.connect(dry) as c:
                gen = refresh.pending(c, prefix_run)
                assert gen and gen.targets == ("UST_5Y",)
                parent = gen.parent_ordinal
                assert parent == len(prefix_history())
            with psycopg.connect(writer) as c:
                job_id = submit_collection(
                    c, "UST_5Y", "poll:yfinance", "real-attribution-disposable"
                )
            assert run_once(*prefix_args, **evaluate) == "waiting_refresh"
            # These are received after generation creation, not part of
            # the already admitted job's eventual original set.
            write_real("UST_5Y", "real-independent-high", "3.2")
            drain_real()
            write_real("UST_5Y", "real-independent-low", "2.8")
            drain_real()
            assert (
                run_one(
                    writer,
                    lambda sid: [candidate(sid, "real-job-high", "3.3")],
                    owner="poll:yfinance",
                    series=["UST_5Y"],
                )
                == "succeeded"
            )
            drain_real()
            assert run_once(*prefix_args, **evaluate) == "evaluated"
            rows = prefix_history()
            assert len(rows) == parent + 4
            origins = rows[parent:-1]
            assert [f["collection_origin"]["classification"] for _, f, _ in origins] == [
                "independent",
                "independent",
                "response",
            ]
            assert all(f["collection_origin"]["job_id"] == job_id for _, f, _ in origins)
            assert [g["ordinal"] for g in rows[-1][1]["deferred_refresh"]] == [parent + 1]
            assert [p["nodes"]["target"]["raw"] for _, _, p in origins] == [
                "TRUE",
                "FALSE",
                "TRUE",
            ]
            with psycopg.connect(dry) as c:
                next_gen = refresh.pending(c, prefix_run)
                assert next_gen and next_gen.parent_ordinal == parent + 4
                assert set(next_gen.targets) == {"UST_10Y", "UST_3M"}
            for ordinal in range(parent + 1, parent + 5):
                assert audit(ordinal, prefix_run, prefix_digest).ordinal == ordinal
            assert run_once(*prefix_args, audit_through=(parent // 4 + 1) * 4) == "audited"
            # Admission proof is part of the origin frame, including its
            # original DB timestamp. Reader cannot alter the admission.
            request_hash = canonical_sha256(
                ["mixed-refresh-admission-v1", gen.generation, "UST_5Y"]
            )
            with psycopg.connect(reader) as c:
                with pytest.raises(InsufficientPrivilege), c.transaction():
                    c.execute(
                        "UPDATE ops.workflow_refresh_admissions SET receipt=receipt WHERE false"
                    )
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                old_stamp = c.execute(
                    "SELECT created_at FROM ops.workflow_refresh_admissions WHERE request_hash=%s",
                    (request_hash,),
                ).fetchone()[0]
                c.execute(
                    "UPDATE ops.workflow_refresh_admissions "
                    "SET created_at=created_at+interval '1 microsecond' WHERE request_hash=%s",
                    (request_hash,),
                )
            try:
                with pytest.raises(ValueError, match="collection origin proof binding"):
                    audit(parent + 2, prefix_run, prefix_digest)
            finally:
                with psycopg.connect(admin, dbname="autoaxe_market") as c:
                    c.execute(
                        "UPDATE ops.workflow_refresh_admissions SET created_at=%s "
                        "WHERE request_hash=%s",
                        (old_stamp, request_hash),
                    )
            assert audit(parent + 4, prefix_run, prefix_digest).ordinal == parent + 4

            # Mixed replay uses the same admitted job proof for contiguous
            # scalar advances, while real group pairs remain fully resolved.
            def price_session(_symbol, at, _calendar):
                return session(at.astimezone(workflow_calendar.NY).date(), None)

            live_clock.setattr(equity_price, "session", price_session)
            live_clock.setattr(intraday, "session", price_session)
            live_clock.setattr(group_sequence, "session", price_session)
            live_clock.setattr(mixed_sequence, "CHECKPOINT_INTERVAL", 2)
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                set_permission(
                    c,
                    equity_price.SOURCE,
                    approved=True,
                    evidence="disposable-mixed-attribution",
                    fetch=True,
                    storage=True,
                )

            quote_batches = 0

            def quotes():
                nonlocal quote_batches
                with psycopg.connect(writer) as c:
                    market_now = c.execute("SELECT clock_timestamp()").fetchone()[0]
                    # The initial batch must precede the pinned reference;
                    # subsequent batches must follow it. All timestamps
                    # remain no later than both clocks for ingest validation.
                    at = min(market_now, datetime.now(UTC)) - timedelta(
                        seconds=3 if quote_batches == 0 else 1
                    )
                    day = at.astimezone(workflow_calendar.NY).date()
                    for symbol, value in (("NVDA", "100"), ("QLD", "50")):
                        item = price(symbol, value, at)
                        ingest(
                            c,
                            replace(
                                item,
                                metadata={
                                    **item.metadata,
                                    "session_date": day.isoformat(),
                                    "calendar_version": calendar.year(
                                        symbol, day, as_of=day
                                    ).version,
                                },
                            ),
                        )
                        record_health(c, item.series_id, "healthy", "disposable-mixed")
                if quote_batches == 0:
                    # This disposable fixture constructs a historical
                    # baseline that must have been committed by reference_at.
                    # Real ingest writes DB ingested_at=clock_timestamp(),
                    # which can be after the host-aligned synthetic baseline
                    # even when available_at is correctly in the past.
                    with psycopg.connect(admin, dbname="autoaxe_market") as history:
                        history.execute(
                            "UPDATE market.observations "
                            "SET ingested_at=%s WHERE series_id IN "
                            "('NVDA_REGULAR_PRICE','QLD_REGULAR_PRICE') "
                            "AND source_event_at=%s",
                            (at + timedelta(milliseconds=1), at),
                        )
                quote_batches += 1

            quotes()
            with psycopg.connect(reader) as c:
                reference = min(ingress.market_snapshot(c), datetime.now(UTC)) - timedelta(
                    seconds=2
                )
            definition = group()
            policy = GroupPolicy(
                as_of=reference + timedelta(milliseconds=1),
                reference_at=reference,
                session_id=reference.astimezone(workflow_calendar.NY).date().isoformat(),
                max_age_seconds=10,
                max_skew_seconds=5,
            )
            raw = graph.model_dump(mode="json")
            raw.update(
                workflow_id="mixed-attribution",
                reset_policy={"calendar_version": workflow_calendar.XNYS_VERSION},
            )
            raw["nodes"].append(
                node(
                    "group",
                    "group_condition",
                    group_id=definition.group_id,
                    group_version=definition.version,
                    group_checksum=definition.checksum(),
                    policy_checksum=policy.checksum(),
                    metric="GROUP_AVG_RETURN",
                    threshold="99",
                )
            )
            mixed_graph = Graph.model_validate(raw)
            mixed_run = "mixed-admitted-job-originals"
            with psycopg.connect(app) as c:
                store.save_definition(c, OWNER, definition, 0)
                store.save_definition(c, OWNER, mixed_graph, 0)
                imported = store.reserve_run(
                    c, OWNER, mixed_run, mixed_graph.workflow_id, 1, mixed_graph.approval_hash()
                )
            with psycopg.connect(dry) as c:
                store.import_run(c, OWNER, mixed_run, imported)
            with psycopg.connect(app) as c:
                store.acknowledge_run(c, OWNER, mixed_run, imported)
                mixed_digest = store.check_import(c, OWNER, mixed_run)
            for sid, value in (("UST_10Y", "3.8"), ("UST_5Y", "2.8"), ("UST_3M", "2.8")):
                write_real(sid, "mixed-base-" + sid, value)
            quotes()
            with psycopg.connect(dry) as c, psycopg.connect(reader) as m:
                seed = mixed_sequence.replay(
                    c,
                    m,
                    OWNER,
                    mixed_run,
                    mixed_digest,
                    auth,
                    "seed",
                    body=MixedPreviewInput(
                        policies=(
                            PinnedPolicy(
                                group_id=definition.group_id,
                                version=definition.version,
                                policy=policy,
                            ),
                        )
                    ),
                )
                assert seed and seed.source_quality_ok, (
                    seed.reason if seed else None,
                    {key: value.reason for key, value in seed.nodes.items()} if seed else {},
                )
            mixed_args = (app, dry, reader, OWNER, mixed_run)
            mixed_opts = dict(evaluate=True, poll_scope=scope, dispatch_dsn=writer)
            assert mixed_once(*mixed_args, enroll=True, poll_scope=scope) == "active"
            assert mixed_once(*mixed_args) in {"clocked", "idle"}
            # The first managed clock may invalidate the preparatory seed.
            # Establish a real ready low frame before crossing the threshold.
            write_real("UST_10Y", "mixed-managed-low", "3.85")
            quotes()
            assert mixed_once(*mixed_args, **mixed_opts) == "evaluated"
            write_real("UST_10Y", "mixed-trigger", "4.2")
            quotes()
            assert mixed_once(*mixed_args, **mixed_opts) == "evaluated"
            with psycopg.connect(dry) as c:
                gen = mixed_refresh.pending(c, mixed_run)
                assert gen and gen.targets == ("UST_5Y",)
                parent = gen.parent_ordinal
            with psycopg.connect(writer) as c:
                job = submit_collection(c, "UST_5Y", "poll:yfinance", "mixed-real-attribution")
            assert mixed_once(*mixed_args, **mixed_opts) == "waiting_refresh"
            write_real("UST_5Y", "mixed-independent-high", "3.2")
            quotes()
            assert mixed_once(*mixed_args, **mixed_opts) == "waiting_refresh"
            write_real("UST_5Y", "mixed-independent-low", "2.8")
            quotes()
            assert mixed_once(*mixed_args, **mixed_opts) == "waiting_refresh"
            assert (
                run_one(
                    writer,
                    lambda sid: [candidate(sid, "mixed-response-high", "3.3")],
                    owner="poll:yfinance",
                    series=["UST_5Y"],
                )
                == "succeeded"
            )
            quotes()
            assert mixed_once(*mixed_args, **mixed_opts) == "evaluated"
            with psycopg.connect(dry) as c:
                merged = c.execute(
                    "SELECT request_id,frame FROM workflow.committed_mixed_history "
                    "WHERE run_id=%s AND ordinal>%s ORDER BY ordinal",
                    (mixed_run, parent),
                ).fetchall()
                assert len(merged) == 3
                assert [
                    [o["classification"] for o in f["collection_origins"]] for _, f in merged
                ] == [["independent"], ["independent"], ["response"]]
                assert all(o["job_id"] == job for _, f in merged for o in f["collection_origins"])
                assert [len(f["witness_selection"]["hits"]) for _, f in merged] == [2, 0, 0]
                next_gen = mixed_refresh.pending(c, mixed_run)
                assert next_gen and next_gen.parent_ordinal == parent + 3
                assert set(next_gen.targets) == {"UST_10Y", "UST_3M"}

            def mixed_audit(request):
                with psycopg.connect(dry) as c, psycopg.connect(reader) as m:
                    return mixed_sequence.replay(
                        c, m, OWNER, mixed_run, mixed_digest, auth, request
                    )

            for (request, _), expected in zip(merged, ["TRUE", "FALSE", "TRUE"], strict=True):
                audited = mixed_audit(request)
                assert audited and audited.nodes["target"].raw == expected
            request_hash = canonical_sha256(
                ["mixed-refresh-admission-v1", gen.generation, "UST_5Y"]
            )
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                old_stamp = c.execute(
                    "SELECT created_at FROM ops.workflow_refresh_admissions WHERE request_hash=%s",
                    (request_hash,),
                ).fetchone()[0]
                c.execute(
                    "UPDATE ops.workflow_refresh_admissions SET created_at=created_at+"
                    "interval '1 microsecond' WHERE request_hash=%s",
                    (request_hash,),
                )
            try:
                with pytest.raises(store.Conflict, match="mixed collection origin proof binding"):
                    mixed_audit(merged[-1][0])
            finally:
                with psycopg.connect(admin, dbname="autoaxe_market") as c:
                    c.execute(
                        "UPDATE ops.workflow_refresh_admissions SET created_at=%s "
                        "WHERE request_hash=%s",
                        (old_stamp, request_hash),
                    )
            assert mixed_audit(merged[-1][0]).ordinal == parent + 3

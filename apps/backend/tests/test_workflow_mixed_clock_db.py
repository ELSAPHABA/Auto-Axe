"""Real PostgreSQL proof of committed Mixed Clock/ordinary ordering and Refresh fencing."""

import secrets
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from test_workflow_db import IMAGE, OWNER, SCOPES
from test_workflow_intraday_market import NOW, REFERENCE, price
from test_workflow_mixed_preview import definitions, mixed_graph, policy
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.equity_price import SOURCE
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.workflow_mixed_clock_cli import run_once
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_mixed_refresh as refresh
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.workflow_mixed_preview import MixedPreviewInput, PinnedPolicy


@pytest.mark.integration
def test_mixed_clock_order_preserves_checkpoint_and_fences_pending_refresh_pg17(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    monkeypatch.setattr(sequence, "CHECKPOINT_INTERVAL", 4)
    simulated = NOW
    original_snapshot = ingress.market_snapshot

    def snapshot(conn):
        original_snapshot(conn)  # Keep the actual market role, snapshot and transaction limits.
        return simulated

    monkeypatch.setattr(ingress, "market_snapshot", snapshot)
    groups, group_policy = definitions(), policy()
    graph = mixed_graph(groups, group_policy, trigger="cross_up")
    graph = graph.model_copy(
        update={"risk": graph.risk.model_copy(update={"refresh_timeout_seconds": 60})}
    )
    body = MixedPreviewInput(
        policies=tuple(
            PinnedPolicy(group_id=g.group_id, version=g.version, policy=group_policy)
            for g in groups
        )
    )
    clock_first, market_first, pending = (
        "mixed-clock-first",
        "mixed-market-first",
        "mixed-pending",
    )
    runs = (clock_first, market_first, pending)
    scope = "yahoo-treasury"

    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role="runtime"):
            user = f"{db}_{role}"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app, dry = dsn("autoaxe_app"), dsn("autoaxe_dry_run")
        writer, reader = dsn("autoaxe_market"), dsn("autoaxe_market", "read")
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES.replace("]", ',"indicators:read"]')),
            )
            auth = c.execute(
                "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s", (OWNER,)
            ).fetchone()[0]
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            for source in (SOURCE, "yfinance"):
                set_permission(
                    c,
                    source,
                    approved=True,
                    evidence="disposable-mixed-clock-order",
                    fetch=True,
                    storage=True,
                    trading=source == "yfinance",
                )
        with psycopg.connect(app) as c:
            for group in groups:
                store.save_definition(c, OWNER, group, 0)
            store.save_definition(c, OWNER, graph, 0)

        def write(*candidates):
            originals = []
            with psycopg.connect(writer) as c:
                for item in candidates:
                    oid, _, inserted = ingest(c, item)
                    assert inserted
                    originals.append((item, oid))
                    c.execute(
                        "INSERT INTO ops.collector_health(series_id,status,reason,checked_at) "
                        "VALUES (%s,'healthy','fixture',%s) ON CONFLICT(series_id) "
                        "DO UPDATE SET status='healthy',checked_at=excluded.checked_at",
                        (item.series_id, simulated),
                    )
            # Keep disposable fixture receipt times within the simulated market clock;
            # subsequent replay uses the actual committed originals and hashes.
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                for item, oid in originals:
                    ingested_at = item.available_at + timedelta(milliseconds=1)
                    c.execute(
                        "UPDATE market.observations SET ingested_at=%s WHERE observation_id=%s",
                        (ingested_at, oid),
                    )
                    if item.series_id == "UST_10Y":
                        assert (
                            c.execute(
                                "UPDATE ops.outbox SET envelope=jsonb_set(envelope,"
                                "'{committed_at}',to_jsonb(%s::text)) WHERE aggregate_id=%s "
                                "AND envelope->'payload'->>'observation_id'=%s",
                                (ingested_at.isoformat(), item.series_id, oid),
                            ).rowcount
                            == 1
                        )

        def quotes(nvda, qld):
            nonlocal simulated
            simulated += timedelta(seconds=1)
            at = simulated - timedelta(milliseconds=100)
            write(price("NVDA", nvda, at), price("QLD", qld, at))

        digests = {}

        def task(run, **kwargs):
            return run_once(app, dry, reader, OWNER, run, **kwargs)

        def evaluate(run):
            if run == pending:
                return task(run, evaluate=True, poll_scope=scope, dispatch_dsn=writer)
            return task(run, evaluate=True)

        def rows(run):
            with psycopg.connect(dry) as c:
                return c.execute(
                    "SELECT request_id,frame,frame_hash,result_hash "
                    "FROM workflow.committed_mixed_history WHERE run_id=%s ORDER BY ordinal",
                    (run,),
                ).fetchall()

        def anchor(run):
            with psycopg.connect(dry) as c:
                return sequence.read_anchor(c, run, 4)

        def audit(run, request):
            with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                return sequence.replay(c, market, OWNER, run, digests[run], auth, request)

        earlier = REFERENCE - timedelta(seconds=2)
        scalar_at = NOW - timedelta(milliseconds=100)
        write(
            price("NVDA", "100", earlier),
            price("QLD", "50", earlier),
            Candidate("UST_10Y", "clock-order-scalar", "4.2", scalar_at, scalar_at, scalar_at),
        )
        quotes("100", "50.5")
        for run in runs:
            with psycopg.connect(app) as c:
                payload = store.reserve_run(
                    c, OWNER, run, graph.workflow_id, 1, graph.approval_hash()
                )
            with psycopg.connect(dry) as c:
                store.import_run(c, OWNER, run, payload)
            with psycopg.connect(app) as c:
                store.acknowledge_run(c, OWNER, run, payload)
                digests[run] = store.check_import(c, OWNER, run)
            with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                seed = sequence.replay(c, market, OWNER, run, digests[run], auth, "seed", body=body)
                assert seed and seed.source_quality_ok and seed.ordinal == 1
            assert task(run, enroll=True, poll_scope=scope if run == pending else None) == "active"

        simulated += timedelta(milliseconds=10)
        for run in runs:
            assert (
                task(run) == "clocked"
            )  # Required initial worker-poll fence, not this regression.
        quotes("100", "50.5")
        for run in runs:
            assert evaluate(run) == "evaluated"
        quotes("103", "50.5")
        for run in runs:
            assert evaluate(run) == "evaluated"

        prefix, sealed = {run: rows(run) for run in runs}, {run: anchor(run) for run in runs}
        for run in runs:
            assert len(prefix[run]) == 4
            saved = sealed[run]
            assert saved and saved[0].last_ready_ordinal == 4 and saved[0].state.links
            assert (saved[0].frame_hash, saved[0].result_hash) == prefix[run][-1][2:]
        with psycopg.connect(dry) as c:
            generation = refresh.pending(c, pending)
            assert generation and generation.parent_ordinal == 4
            assert generation.targets == ("UST_10Y",)
            assert generation.frame_hash == sealed[pending][0].frame_hash

        # Old prices expire, but both originals advance exactly once with new source times.
        # The scalar observation and every pinned Group baseline stay the same.
        simulated += timedelta(seconds=10)
        quotes("103", "50.5")
        assert evaluate(market_first) == "evaluated"
        assert task(clock_first) == "idle"
        assert (
            rows(clock_first) == prefix[clock_first] and anchor(clock_first) == sealed[clock_first]
        )
        assert task(pending) == "clocked"
        clock_request, clock_frame, _, clock_hash = rows(pending)[-1]
        assert clock_frame["ordinal"] == 5 and clock_frame["invalidate"] is True
        assert clock_frame["groups"] == [] and clock_frame["scalars"] == {}
        hard = audit(pending, clock_request)
        assert hard and hard.reason == "clock" and hard.result_hash == clock_hash
        assert not hard.source_quality_ok and not hard.execution_allowed
        assert all(n.effective == "UNKNOWN" and not n.input_refs for n in hard.nodes.values())
        with psycopg.connect(dry) as c:
            assert refresh.pending(c, pending) == generation

        simulated += timedelta(milliseconds=10)
        assert evaluate(clock_first) == "evaluated"
        assert task(market_first) == "idle"
        assert evaluate(pending) == "evaluated"
        assert evaluate(pending) == "idle"
        after = {run: rows(run) for run in runs}
        for run in runs:
            assert after[run][:4] == prefix[run] and anchor(run) == sealed[run]
        assert len(after[pending]) == 6
        rejected = after[pending][-1][1]
        assert rejected["reason"] == "unknown" and rejected["refresh_generation"] == (
            generation.generation
        )
        assert audit(pending, clock_request) == hard
        with psycopg.connect(dry) as c:
            assert refresh.pending(c, pending) is None
            # Strict old-original age takes precedence over the changed parent ordinal.
            assert c.execute(
                "SELECT generation,status,reason,ordinal "
                "FROM workflow.committed_mixed_refresh_outcomes WHERE run_id=%s",
                (pending,),
            ).fetchall() == [(generation.generation, "rejected", "input_discontinuity", 6)]
            assert c.execute(
                "SELECT count(*) FROM workflow.committed_mixed_refresh_witnesses"
            ).fetchone() == (0,)

        replacement_pairs = []
        for run in (clock_first, market_first):
            assert len(after[run]) == 5
            req, frame, _, result_hash = after[run][-1]
            previous = audit(run, prefix[run][-1][0])
            current = audit(run, req)
            assert (
                previous and current and current.source_quality_ok and not current.execution_allowed
            )
            assert previous.result_hash == prefix[run][-1][3] and current.result_hash == result_hash
            assert current.nodes["relative"].effective == "UNKNOWN"
            assert current.nodes["latch"].hits == previous.nodes["latch"].hits == 1
            assert current.nodes["out"].effective != "TRUE" and not frame["discontinuity"]
            original = prefix[run][-1][1]
            assert frame["scalars"] == original["scalars"]
            new_pairs = [g["pairs"] for g in frame["groups"]]
            replacement_pairs.append(new_pairs)
            for old_group, new_group in zip(original["groups"], new_pairs, strict=True):
                for name, old_pair in old_group["pairs"].items():
                    new_pair = new_group[name]
                    assert new_pair["baseline"] == old_pair["baseline"]
                    assert (
                        new_pair["current"]["observation_id"]
                        != old_pair["current"]["observation_id"]
                    )
                    assert new_pair["current"]["series_version"] == (
                        old_pair["current"]["series_version"] + 1
                    )
        assert replacement_pairs[0] == replacement_pairs[1]

        quotes("100", "50.5")
        for run in (clock_first, market_first):
            assert evaluate(run) == "evaluated"
            result = audit(run, rows(run)[-1][0])
            assert result and result.nodes["relative"].effective == "FALSE"
        quotes("104", "50.5")
        for run in (clock_first, market_first):
            assert evaluate(run) == "evaluated"
            result = audit(run, rows(run)[-1][0])
            assert result and result.nodes["latch"].hits == 2
            assert result.nodes["out"].effective == "TRUE" and not result.execution_allowed
        simulated += timedelta(milliseconds=10)
        for run in (clock_first, market_first):
            assert evaluate(run) == "idle"
            assert len(rows(run)) == 7

        with psycopg.connect(dry) as c:
            assert c.execute("SELECT count(*) FROM workflow.intents").fetchone() == (0,)
            assert c.execute(
                "SELECT count(*) FROM workflow.committed_mixed_action_attempts"
            ).fetchone() == (0,)
            assert c.execute(
                "SELECT count(*) FROM workflow.committed_mixed_refresh"
            ).fetchone() == (1,)
        with psycopg.connect(writer) as c:
            assert c.execute("SELECT count(*) FROM ops.workflow_refresh_admissions").fetchone() == (
                0,
            )
            assert c.execute("SELECT count(*) FROM ops.jobs").fetchone() == (0,)

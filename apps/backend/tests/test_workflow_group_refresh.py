"""Group refresh audit fails closed under the actual price source policy."""

import os
import secrets
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from psycopg.errors import InsufficientPrivilege
from test_workflow_db import IMAGE, ISSUER, OTHER, OWNER, ROOT, SCOPES
from test_workflow_group_sequence import pinned_graph
from test_workflow_group_speed import frame as group_frame
from test_workflow_intraday_market import NOW, REFERENCE, group, price
from test_workflow_mixed_clock_db import lifecycle_owner
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.equity_price import SOURCE
from autoaxe.domain.stock_groups import GroupPolicy
from autoaxe.domain.workflow_core import CommittedGroupSnapshot, Graph, RunState
from autoaxe.entrypoints.auth import SESSION_COOKIE
from autoaxe.entrypoints.workflow_group_clock_cli import run_once
from autoaxe.infrastructure import workflow_group_refresh as refresh
from autoaxe.infrastructure import workflow_group_sequence as sequence
from autoaxe.infrastructure import workflow_refresh_monitor
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, gate, ingest, set_permission
from autoaxe.infrastructure.sessions import create_session


@pytest.mark.parametrize(("age", "admitted"), [(10, True), (11, False)])
def test_group_refresh_requires_prior_original_freshness(age, admitted):
    definition = group()
    previous = group_frame(2, NOW + timedelta(seconds=8), stamp=NOW)
    current = group_frame(3, NOW + timedelta(seconds=age), stamp=NOW + timedelta(seconds=5))
    raw = pinned_graph(definition, previous.policy).model_dump(mode="json")
    next(n for n in raw["nodes"] if n["node_id"] == "cross")["config"]["trigger"] = "level"
    graph = Graph.model_validate(raw)
    payload = store.Imported(graph=graph, groups=(definition,))
    previous = previous.model_copy(
        update={
            "approval_hash": graph.approval_hash(),
            "ordinal": 1,
        }
    )
    current = current.model_copy(
        update={
            "approval_hash": graph.approval_hash(),
            "ordinal": 2,
        }
    )

    def snapshot(frame, value):
        return CommittedGroupSnapshot(
            group_id=definition.group_id,
            version=definition.version,
            group_checksum=definition.checksum(),
            policy=frame.policy,
            input_refs={
                k: (p.current.observation_id, p.baseline.observation_id)
                for k, p in frame.pairs.items()
            },
            source_times={k: p.current.source_event_at for k, p in frame.pairs.items()},
            returns={k: value for k in frame.pairs},
            metrics={"GROUP_AVG_RETURN": value},
        )

    before, old = sequence.step(
        payload,
        definition,
        RunState(run_id=previous.run_id),
        previous,
        snapshot(previous, "0"),
    )
    after, result = sequence.step(payload, definition, before, current, snapshot(current, "2"))
    assert result.nodes["cross"].effective == "TRUE"
    keys, targets = refresh.select(payload, before, after, previous, current, result, old)
    assert bool(keys) is admitted and bool(targets) is admitted


def assert_retained_group_history(
    monkeypatch, *, admin, app, dry, reader, graph, run, policy, expected, worker
):
    run_uri = ROOT + f"/dry-runs/{run}"
    history = run_uri + "/group-sequence"
    workflow_uri = ROOT + f"/workflows/{graph.workflow_id}"
    root = {
        "run_id": run,
        "workflow_id": graph.workflow_id,
        "workflow_version": graph.workflow_version,
        "approval_hash": graph.approval_hash(),
    }

    def ledger():
        with psycopg.connect(dry) as c:
            return [
                c.execute(query, (run,)).fetchall()
                for query in (
                    "SELECT * FROM workflow.committed_group_history "
                    "WHERE run_id=%s ORDER BY ordinal",
                    "SELECT * FROM workflow.committed_group_anchors "
                    "WHERE run_id=%s ORDER BY ordinal",
                    "SELECT * FROM workflow.committed_group_polls WHERE run_id=%s ORDER BY kind",
                    "SELECT * FROM workflow.committed_group_refresh_outcomes "
                    "WHERE run_id=%s ORDER BY ordinal NULLS LAST",
                    "SELECT * FROM workflow.runs WHERE run_id=%s",
                )
            ]

    with lifecycle_owner(monkeypatch, app=app, dry=dry, reader=reader) as owner:
        newer = graph.model_copy(update={"workflow_version": 2})
        saved = owner.put(
            workflow_uri, json={"expected_version": 1, "definition": newer.model_dump(mode="json")}
        )
        assert saved.status_code == 200 and saved.json()["approval_hash"] == newer.approval_hash()
        assert owner.delete(workflow_uri + "/versions/1").status_code == 409
        stopped = owner.post(run_uri + "/stop")
        assert stopped.status_code == 200 and stopped.json()["stopped"] is True
        assert worker() == "stopped"
        released = owner.post(ROOT + f"/run-reservations/{run}/release")
        assert released.status_code == 200 and released.json()["status"] == "released"
        assert owner.delete(workflow_uri + "/versions/1").status_code == 204
        assert owner.get(workflow_uri + "?version=1").status_code == 404
        assert owner.get(workflow_uri).json() == saved.json()
        tracked = owner.get(run_uri + "/detail")
        assert tracked.status_code == 200
        detail = tracked.json()
        assert detail["state"]["stopped"] is True
        assert detail["reservation_status"] == "released" and detail["definition_archived"] is True
        assert detail["definition"]["approval_hash"] == root["approval_hash"]
        denied = owner.post(history + "/extra", json=policy.model_dump(mode="json"))
        assert (
            denied.status_code == 409
            and denied.json()["error"]["reason"] == "run reference released"
        )
        assert owner.post(ROOT + "/dry-runs", json=root).status_code == 409
        assert (
            owner.post(ROOT + "/dry-runs", json={**root, "run_id": run + "-fresh"}).status_code
            == 404
        )

        old_ledger = ledger()

        def page(query):
            response = owner.get(history + query)
            assert response.status_code == 200, response.json()
            assert response.headers["Cache-Control"] == "no-store"
            return response.json()

        fields = {"ordinal", "request_id", "frame_hash", "reason", "as_of"}
        with monkeypatch.context() as metadata:
            metadata.setattr(sequence, "replay", lambda *a, **kw: pytest.fail("implicit replay"))
            metadata.setattr(
                sequence, "resolve", lambda *a, **kw: pytest.fail("implicit resolution")
            )
            complete = page("")
            assert complete == {**root, "data": complete["data"], "next_cursor": None}
            assert [row["ordinal"] for row in complete["data"]] == [7, 6, 5, 4, 3, 2, 1]
            assert all(row.keys() == fields for row in complete["data"])
            for result in expected:
                obj = result.model_dump(mode="json")
                assert complete["data"][7 - result.ordinal] == {name: obj[name] for name in fields}
            first = page("?limit=2")
            assert first == {**root, "data": complete["data"][:2], "next_cursor": 6}
            older = page("?before=6&limit=2")
            assert older == {**root, "data": complete["data"][2:4], "next_cursor": 4}
            assert page("?before=4") == {**root, "data": complete["data"][4:], "next_cursor": None}
            assert page("?before=1") == {**root, "data": [], "next_cursor": None}
            for query in ("limit=0", "limit=21", "before=0", "before=65537", "before=bad"):
                assert owner.get(history + "?" + query).status_code == 422
            assert owner.get(history + "?before=8").status_code == 404

        for result in expected:
            actual = owner.get(history + "/" + result.request_id)
            assert actual.status_code == 200 and actual.headers["Cache-Control"] == "no-store"
            assert actual.json() == result.model_dump(mode="json")
        # A stale outcome must deny even when #5 is the excluded cursor, not a returned row.
        rejected = expected[2]
        assert rejected.ordinal == 5 and rejected.refresh_reason == "unsupported_group_transport"

        def change_outcome(reason):
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                assert (
                    c.execute(
                        "UPDATE workflow.committed_group_refresh_outcomes SET reason=%s "
                        "WHERE run_id=%s AND ordinal=5",
                        (reason, run),
                    ).rowcount
                    == 1
                )

        change_outcome("deadline")
        try:
            for suffix in ("?before=6&limit=1", "?before=5", "/" + rejected.request_id):
                denied = owner.get(history + suffix)
                assert denied.status_code == 422 and denied.headers["Cache-Control"] == "no-store"
                assert "data" not in denied.json()
        finally:
            change_outcome(rejected.refresh_reason)
        assert page("") == complete and ledger() == old_ledger

        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OTHER, SCOPES.replace("]", ',"indicators:read"]')),
            )
        with psycopg.connect(app) as c:
            other_sid, _ = create_session(c, OTHER, ISSUER, store.db_now(c) + timedelta(hours=1))
        del owner.cookies[SESSION_COOKIE]
        for sid in (None, other_sid):
            if sid:
                owner.cookies.set(SESSION_COOKIE, sid)
            denied = owner.get(history + "?before=6")
            assert denied.status_code == 401 and denied.headers["Cache-Control"] == "no-store"
            assert "data" not in denied.json()


@pytest.mark.integration
def test_group_refresh_rejects_unapproved_transport(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    simulated = NOW
    original = sequence.market_snapshot

    def snapshot(conn):
        original(conn)
        return simulated

    monkeypatch.setattr(sequence, "market_snapshot", snapshot)
    monkeypatch.setattr(sequence, "CHECKPOINT_INTERVAL", 4)
    definition = group()
    policy = GroupPolicy(
        as_of=NOW,
        reference_at=REFERENCE,
        session_id="2026-11-25",
        max_age_seconds=10,
        max_skew_seconds=5,
    )
    graph = pinned_graph(definition, policy)
    with PostgresContainer(
        IMAGE,
        username="fixture_admin",
        password=secrets.token_urlsafe(32),
        dbname="postgres",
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
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c,
                SOURCE,
                approved=True,
                evidence="disposable-group-refresh",
                fetch=True,
                storage=True,
            )
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, definition, 0)
            store.save_definition(c, OWNER, graph, 0)
            run = "group-refresh-run"
            payload = store.reserve_run(c, OWNER, run, graph.workflow_id, 1, graph.approval_hash())
            auth = c.execute(
                "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s", (OWNER,)
            ).fetchone()[0]
        with psycopg.connect(dry) as c:
            store.import_run(c, OWNER, run, payload)
        with psycopg.connect(app) as c:
            store.acknowledge_run(c, OWNER, run, payload)
            digest = store.check_import(c, OWNER, run)

        def write(symbol, value, at):
            candidate = price(symbol, value, at)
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
                    (at + timedelta(milliseconds=1), oid),
                )

        def quotes(nvda, qld):
            nonlocal simulated
            simulated += timedelta(seconds=1)
            write("NVDA", nvda, simulated - timedelta(milliseconds=100))
            write("QLD", qld, simulated - timedelta(milliseconds=100))

        def pending():
            with psycopg.connect(dry) as c:
                return refresh.pending(c, run)

        def tick():
            return run_once(app, dry, reader, OWNER, run, evaluate=True, refresh_audit=True)

        def latest():
            with psycopg.connect(dry) as c:
                return c.execute(
                    "SELECT request_id,frame FROM workflow.committed_group_history "
                    "WHERE run_id=%s ORDER BY ordinal DESC LIMIT 1",
                    (run,),
                ).fetchone()

        def audit(request):
            with psycopg.connect(dry) as c, psycopg.connect(reader) as m:
                return sequence.replay(c, m, OWNER, run, digest, auth, request)

        write("NVDA", "100", REFERENCE - timedelta(seconds=2))
        write("QLD", "50", REFERENCE - timedelta(seconds=2))
        quotes("100", "50")
        with psycopg.connect(dry) as c, psycopg.connect(reader) as m:
            assert sequence.replay(c, m, OWNER, run, digest, auth, "seed", policy=policy)
        args = (app, dry, reader, OWNER, run)
        assert run_once(*args, enroll=True, refresh_audit=True) == "active"
        with pytest.raises(store.Conflict, match="enrollment"):
            run_once(*args, enroll=True)
        with pytest.raises(store.Conflict, match="enrollment"):
            run_once(*args, evaluate=True)
        simulated += timedelta(milliseconds=10)
        assert run_once(*args) == "clocked"
        quotes("100", "50")
        assert tick() == "evaluated"
        quotes("103", "51.5")
        assert tick() == "evaluated"
        gen = pending()
        assert gen and gen.parent_ordinal == 4
        assert gen.targets == ("NVDA_REGULAR_PRICE", "QLD_REGULAR_PRICE")
        with psycopg.connect(dry) as c:
            view = workflow_refresh_monitor.read(c, "group", run, 4, store.db_now(c))
            assert view and view.status == "pending" and view.target_count == 2
            assert view.execution_allowed is False
        assert audit(latest()[0]).nodes["cross"].effective == "TRUE"
        assert tick() == "idle"  # unchanged market time
        simulated += timedelta(milliseconds=10)
        # Rollback cannot consume the pending generation.
        with psycopg.connect(dry) as c, psycopg.connect(reader) as m:
            trial = sequence.replay(
                c, m, OWNER, run, digest, auth, "rollback", automatic=True, refresh_audit=True
            )
            assert trial and trial.refresh_reason == "unsupported_group_transport"
            c.rollback()
        assert pending() == gen
        assert tick() == "evaluated"
        request, raw = latest()
        assert raw["refresh_generation"] == gen.generation and raw["pairs"] == {}
        result = audit(request)
        assert result.refresh_reason == "unsupported_group_transport"
        assert result.execution_allowed is False and not result.source_quality_ok
        assert all(n.effective == "UNKNOWN" and not n.input_refs for n in result.nodes.values())
        assert pending() is None
        with psycopg.connect(dry) as c:
            view = workflow_refresh_monitor.read(c, "group", run, 5, store.db_now(c))
            assert view and view.status == "rejected" and view.followup_ordinal == 5
        simulated += timedelta(milliseconds=10)
        assert tick() == "idle"
        assert latest()[0] == request
        with psycopg.connect(reader) as c:
            with pytest.raises(PermissionDenied):
                gate(c, "NVDA_REGULAR_PRICE", "trading")
        with psycopg.connect(writer) as c:
            assert c.execute("SELECT count(*) FROM ops.workflow_refresh_admissions").fetchone() == (
                0,
            )
            assert c.execute("SELECT count(*) FROM ops.jobs").fetchone() == (0,)
        quotes("100", "50")
        assert tick() == "evaluated"
        quotes("104", "52")
        assert tick() == "evaluated"
        assert pending() is not None
        with psycopg.connect(dry) as c:
            requests = c.execute(
                "SELECT request_id FROM workflow.committed_group_history "
                "WHERE run_id=%s AND ordinal IN (2,4,5,7) ORDER BY ordinal",
                (run,),
            ).fetchall()
        historical = tuple(audit(request_id) for (request_id,) in requests)
        assert [(r.ordinal, r.reason) for r in historical] == [
            (2, "clock"),
            (4, "ready"),
            (5, "unknown"),
            (7, "ready"),
        ]
        assert historical[2] == result
        assert_retained_group_history(
            monkeypatch,
            admin=admin,
            app=app,
            dry=dry,
            reader=reader,
            graph=graph,
            run=run,
            policy=policy,
            expected=historical,
            worker=tick,
        )
        if os.getenv("AUTOAXE_PHASE3_BROWSER") == "1":
            from test_workflow_browser import assert_retained_history_browser

            assert_retained_history_browser(
                monkeypatch,
                tmp_path,
                app=app,
                dry=dry,
                reader=reader,
                expected=historical,
                lane="group",
            )
        with psycopg.connect(dry) as c:
            assert refresh.pending(c, run) is None
            view = workflow_refresh_monitor.read(c, "group", run, 7, store.db_now(c))
            assert view and view.status == "canceled" and view.reason == "operator_stop"
            assert c.execute(
                "SELECT status,reason FROM workflow.committed_group_refresh_outcomes "
                "WHERE run_id=%s ORDER BY ordinal NULLS LAST",
                (run,),
            ).fetchall() == [
                ("rejected", "unsupported_group_transport"),
                ("canceled", "operator_stop"),
            ]
            with pytest.raises(InsufficientPrivilege), c.transaction():
                c.execute("UPDATE workflow.committed_group_refresh SET epoch=epoch WHERE false")
        with pytest.raises(store.Conflict, match="^run reference released$"):
            tick()

        # Fresh contiguous input after old member expiry: test both orderings
        # with independent actual runs against the same committed price originals.
        scoped_graph = graph.model_copy(
            update={
                "workflow_id": "group-clock-order",
                "risk": graph.risk.model_copy(update={"refresh_timeout_seconds": 60}),
            }
        )
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, scoped_graph, 0)

        def create_trial(trial, *, refresh_audit):
            with psycopg.connect(app) as c:
                candidate = store.reserve_run(
                    c,
                    OWNER,
                    trial,
                    scoped_graph.workflow_id,
                    1,
                    scoped_graph.approval_hash(),
                )
            with psycopg.connect(dry) as c:
                store.import_run(c, OWNER, trial, candidate)
            with psycopg.connect(app) as c:
                store.acknowledge_run(c, OWNER, trial, candidate)
                imported = store.check_import(c, OWNER, trial)
            with psycopg.connect(dry) as c, psycopg.connect(reader) as m:
                assert sequence.replay(c, m, OWNER, trial, imported, auth, "seed", policy=policy)
            args = (app, dry, reader, OWNER, trial)
            assert run_once(*args, enroll=True, refresh_audit=refresh_audit) == "active"
            return args, imported

        def rows(trial):
            with psycopg.connect(dry) as c:
                return c.execute(
                    "SELECT request_id,frame,frame_hash,result_hash FROM "
                    "workflow.committed_group_history "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (trial,),
                ).fetchall()

        def old_anchor(trial):
            with psycopg.connect(dry) as c:
                return sequence.read_anchor(c, trial, 4)

        def lookup(trial, imported, request):
            with psycopg.connect(dry) as c, psycopg.connect(reader) as m:
                return sequence.replay(c, m, OWNER, trial, imported, auth, request)

        quotes("100", "50")
        clock_first, cd = create_trial("order-clock-first", refresh_audit=False)
        market_first, md = create_trial("order-market-first", refresh_audit=False)
        pending_case, pd = create_trial("order-pending", refresh_audit=True)
        trial_args = (clock_first, market_first, pending_case)
        simulated += timedelta(milliseconds=10)
        for trial_args_item in trial_args:
            assert run_once(*trial_args_item) == "clocked"
        quotes("100", "50")
        for trial_args_item in trial_args:
            assert (
                run_once(
                    *trial_args_item, evaluate=True, refresh_audit=trial_args_item == pending_case
                )
                == "evaluated"
            )
        quotes("103", "51.5")
        for trial_args_item in trial_args:
            assert (
                run_once(
                    *trial_args_item, evaluate=True, refresh_audit=trial_args_item == pending_case
                )
                == "evaluated"
            )
        prior = {args[-1]: rows(args[-1]) for args in trial_args}
        anchors = {args[-1]: old_anchor(args[-1]) for args in trial_args}
        assert all(len(prefix) == 4 for prefix in prior.values())
        assert all(a is not None for a in anchors.values())
        with psycopg.connect(dry) as c:
            generation = refresh.pending(c, pending_case[-1])
            assert generation and generation.parent_ordinal == 4
        simulated += timedelta(seconds=10)
        quotes("103", "51.5")
        assert run_once(*market_first, evaluate=True) == "evaluated"
        assert run_once(*clock_first) == "idle"
        assert rows(clock_first[-1]) == prior[clock_first[-1]]
        assert run_once(*pending_case) == "clocked"
        pending_rows = rows(pending_case[-1])
        assert pending_rows[-1][1]["invalidate"] is True and pending_rows[-1][1]["pairs"] == {}
        hard_clock = lookup(pending_case[-1], pd, pending_rows[-1][0])
        assert hard_clock and not hard_clock.source_quality_ok and not hard_clock.execution_allowed
        with psycopg.connect(dry) as c:
            assert refresh.pending(c, pending_case[-1]) == generation
        simulated += timedelta(milliseconds=10)
        assert run_once(*clock_first, evaluate=True) == "evaluated"
        assert run_once(*market_first) == "idle"
        assert run_once(*pending_case, evaluate=True, refresh_audit=True) == "evaluated"
        assert run_once(*pending_case, evaluate=True, refresh_audit=True) == "idle"
        with psycopg.connect(dry) as c:
            assert refresh.pending(c, pending_case[-1]) is None
            assert c.execute(
                "SELECT status,reason,ordinal FROM workflow.committed_group_refresh_outcomes "
                "WHERE run_id=%s",
                (pending_case[-1],),
            ).fetchall() == [("rejected", "clock_or_input_discontinuity", 6)]
        assert lookup(pending_case[-1], pd, pending_rows[-1][0]) == hard_clock
        for args, imported in ((clock_first, cd), (market_first, md)):
            name = args[-1]
            fresh = rows(name)
            assert fresh[:4] == prior[name] and len(fresh) == 5
            assert old_anchor(name) == anchors[name]
            before = lookup(name, imported, prior[name][-1][0])
            after = lookup(name, imported, fresh[-1][0])
            assert before and after
            assert before.result_hash == prior[name][-1][3]
            assert after.result_hash == fresh[-1][3]
            assert after.nodes["cross"].effective == "UNKNOWN"
            assert after.nodes["latch"].hits == before.nodes["latch"].hits == 1
            with psycopg.connect(dry) as c:
                assert refresh.pending(c, name) is None
        assert rows(clock_first[-1])[-1][1]["pairs"] == rows(market_first[-1])[-1][1]["pairs"]
        with psycopg.connect(writer) as c:
            assert c.execute("SELECT count(*) FROM ops.jobs").fetchone() == (0,)

        quotes("100", "50")
        for args in (clock_first, market_first):
            assert run_once(*args, evaluate=True) == "evaluated"
        quotes("104", "52")
        for args, imported in ((clock_first, cd), (market_first, md)):
            assert run_once(*args, evaluate=True) == "evaluated"
            newest = rows(args[-1])[-1]
            result = lookup(args[-1], imported, newest[0])
            assert result and result.nodes["latch"].hits == 2 and not result.execution_allowed
        simulated += timedelta(milliseconds=10)
        for args in (clock_first, market_first):
            assert run_once(*args, evaluate=True) == "idle"
            assert len(rows(args[-1])) == 7

        # A real deadline must still advance the Clock, but only the due
        # latch expires when the old Group TTL lapse has a proven replacement.
        raw = scoped_graph.model_dump(mode="json")
        raw["workflow_id"] = "group-due-clock-order"
        short_latch = next(n for n in raw["nodes"] if n["node_id"] == "latch").copy()
        short_latch["node_id"] = "short"
        short_latch["config"] = {"hits": 1, "expires_seconds": 11}
        raw["nodes"].append(short_latch)
        raw["edges"].append(
            {"edge_id": "cross-short", "source_node_id": "cross", "target_node_id": "short"}
        )
        scoped_graph = Graph.model_validate(raw)
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, scoped_graph, 0)
        quotes("100", "50")
        due_first, due_import = create_trial("due-clock-first", refresh_audit=False)
        ordinary_first, ordinary_import = create_trial("due-ordinary-first", refresh_audit=False)
        due_cases = ((due_first, due_import), (ordinary_first, ordinary_import))
        simulated += timedelta(milliseconds=10)
        for trial_args_item, _ in due_cases:
            assert run_once(*trial_args_item) == "clocked"
        quotes("100", "50")
        for trial_args_item, _ in due_cases:
            assert run_once(*trial_args_item, evaluate=True) == "evaluated"
        quotes("103", "51.5")
        for trial_args_item, _ in due_cases:
            assert run_once(*trial_args_item, evaluate=True) == "evaluated"
        prefix = {trial[-1]: rows(trial[-1]) for trial, _ in due_cases}
        sealed = {trial[-1]: old_anchor(trial[-1]) for trial, _ in due_cases}
        assert all(len(history) == 4 for history in prefix.values())
        assert all(a is not None for a in sealed.values())
        simulated += timedelta(seconds=10)
        quotes("103", "51.5")  # exactly 11 seconds after the original attainment
        assert run_once(*ordinary_first, evaluate=True) == "evaluated"
        assert run_once(*due_first) == "clocked"
        history = rows(due_first[-1])
        request, raw_clock, _, result_hash = history[-1]
        recorded = lookup(due_first[-1], due_import, request)
        assert recorded and recorded.reason == "clock"
        assert recorded.nodes["short"].reason == "group_clock_latch_expired"
        assert recorded.nodes["latch"].reason == "clock_only"
        assert raw_clock["pairs"] == {} and "invalidate" not in raw_clock
        evidence = raw_clock["clock_ttl_proof"]
        assert evidence["schema_version"] == 1
        assert evidence["prior_ordinal"] == 4
        assert evidence["prior_frame_hash"] == prefix[due_first[-1]][-1][2]
        assert evidence["pairs"] == rows(ordinary_first[-1])[-1][1]["pairs"]
        before_clock = sequence.Frame.model_validate(prefix[due_first[-1]][-1][1])
        proof_frame = sequence.Frame.model_validate(raw_clock)
        proof = proof_frame.clock_ttl_proof
        assert proof is not None
        key, pair = next(iter(proof.pairs.items()))
        wrong_original = pair.current.model_copy(update={"observation_id": "not-the-original"})
        forged_pairs = {**proof.pairs, key: pair.model_copy(update={"current": wrong_original})}
        wrong_proof = proof_frame.model_copy(
            update={"clock_ttl_proof": proof.model_copy(update={"pairs": forged_pairs})}
        )
        payload = store.Imported(graph=scoped_graph, groups=(definition,))
        with psycopg.connect(reader) as m:
            assert sequence.quiet_group_ttl_replacement(
                ((before_clock.pairs, forged_pairs, before_clock.policy),), simulated
            )
            with pytest.raises(store.Conflict, match="group original reference changed"):
                sequence.resolve_clock_ttl_proof(
                    m,
                    payload,
                    definition,
                    wrong_proof,
                    before_clock,
                    sequence.bindings(m, definition),
                    simulated,
                )
        assert recorded.result_hash == result_hash and not recorded.execution_allowed
        assert all(not n.input_refs and n.effective != "TRUE" for n in recorded.nodes.values())
        simulated += timedelta(milliseconds=10)
        assert run_once(*due_first) == "idle"  # fresh Clock request, same immutable replacement
        assert rows(due_first[-1]) == history
        assert run_once(*due_first, evaluate=True) == "evaluated"
        assert run_once(*ordinary_first, evaluate=True) == "idle"
        for trial, imported in due_cases:
            name = trial[-1]
            journal = rows(name)
            assert journal[:4] == prefix[name] and old_anchor(name) == sealed[name]
            after = lookup(name, imported, journal[-1][0])
            assert after and after.nodes["cross"].effective == "UNKNOWN"
            assert after.nodes["short"].hits == 0 and after.nodes["latch"].hits == 1
        quotes("100", "50")
        for trial, _ in due_cases:
            assert run_once(*trial, evaluate=True) == "evaluated"
        quotes("104", "52")
        for trial, imported in due_cases:
            assert run_once(*trial, evaluate=True) == "evaluated"
            name = trial[-1]
            final = lookup(name, imported, rows(name)[-1][0])
            assert final and final.nodes["latch"].hits == 2 and final.nodes["short"].hits == 1
            assert not final.execution_allowed
        with psycopg.connect(dry) as c:
            sealed_after_clock = sequence.read_anchor(c, due_first[-1], 8)
            assert sealed_after_clock and sealed_after_clock[0].ordinal == 8
        simulated += timedelta(milliseconds=10)
        assert run_once(*due_first, evaluate=True) == "idle"  # restore segment containing proof
        assert lookup(due_first[-1], due_import, request) == recorded
        final_due = rows(due_first[-1])
        released_ledger = rows(run)
        with lifecycle_owner(monkeypatch, app=app, dry=dry, reader=reader) as owner:
            due_uri = ROOT + f"/dry-runs/{due_first[-1]}/group-sequence"
            released_uri = ROOT + f"/dry-runs/{run}/group-sequence"
            listed = owner.get(due_uri + "?before=6&limit=1")
            assert listed.status_code == 200 and listed.headers["Cache-Control"] == "no-store"
            data = listed.json()
            assert data["approval_hash"] == scoped_graph.approval_hash()
            assert data["next_cursor"] == 5
            expected_due = recorded.model_dump(mode="json")
            assert data["data"] == [
                {
                    name: expected_due[name]
                    for name in ("ordinal", "request_id", "reason", "as_of", "frame_hash")
                }
            ]
            assert owner.get(due_uri + "/" + request).json() == expected_due
            for allowed in (True, False):
                # Even unchanged grants rotate the stored permission version.
                with psycopg.connect(admin, dbname="autoaxe_market") as c:
                    set_permission(
                        c,
                        SOURCE,
                        approved=allowed,
                        evidence="disposable-group-history-source-change",
                        fetch=allowed,
                        storage=allowed,
                    )
                for path in (
                    due_uri + "?before=6&limit=1",
                    due_uri + "/" + request,
                    released_uri + "?before=3&limit=1",
                    released_uri + "/" + historical[0].request_id,
                ):
                    denied = owner.get(path)
                    assert (
                        denied.status_code == 403 and denied.headers["Cache-Control"] == "no-store"
                    )
                    assert "data" not in denied.json()
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            assert (
                c.execute(
                    "UPDATE identity.user_grants SET scopes=%s::jsonb,auth_version=auth_version+1 "
                    "WHERE subject_ref=%s",
                    (SCOPES, OWNER),
                ).rowcount
                == 1
            )
        with lifecycle_owner(monkeypatch, app=app, dry=dry, reader=reader) as owner:
            assert owner.get(released_uri + "?before=6").status_code == 401
        assert rows(due_first[-1]) == final_due and rows(run) == released_ledger
        with psycopg.connect(writer) as c:
            assert c.execute("SELECT count(*) FROM ops.jobs").fetchone() == (0,)

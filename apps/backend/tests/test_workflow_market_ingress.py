"""Actual committed outbox ingress; only disposable PG17 data and grants."""

import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.errors import InsufficientPrivilege, LockNotAvailable
from test_workflow_core import child_graph, edge, event, graph_data, node
from test_workflow_db import IMAGE, ISSUER, ORIGIN, OTHER, OWNER, ROOT, SCOPES
from test_workflow_mixed_clock_db import lifecycle_owner
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.market import Candidate
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.workflow_market_ingress_cli import run_once
from autoaxe.infrastructure import market_store, workflow_capture, workflow_inbox
from autoaxe.infrastructure import workflow_ingress_evaluation as evaluation
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, ingest, set_permission
from autoaxe.infrastructure.sessions import create_session


def market_graph() -> Graph:
    return Graph.model_validate(
        {
            **child_graph().model_dump(mode="json"),
            "workflow_id": "ingress-wf",
            "nodes": [
                node(
                    "c",
                    "indicator",
                    series_id="UST_10Y",
                    unit="percent",
                    threshold="4",
                    freshness_seconds=300,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "out")],
        }
    )


def test_market_ingress_dependency_scope():
    graph = market_graph()
    assert ingress.dependencies(store.Imported(graph=graph, groups=())) == {
        "UST_10Y": ("percent", 300)
    }
    with pytest.raises(store.Conflict, match="condition-only"):
        ingress.dependencies(store.Imported(graph=Graph.model_validate(graph_data()), groups=()))


@pytest.mark.integration
def test_worker_readiness_gap_requires_clock_recovery(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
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
        writer, reader = dsn("autoaxe_market"), dsn("autoaxe_market", "read")
        run_id = "readiness-run"
        args = (app, dry, reader, OWNER, run_id)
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
                evidence="disposable-readiness-fixture",
                fetch=True,
                storage=True,
                trading=True,
            )
        graph = market_graph()
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, graph, 0)
            payload = store.reserve_run(
                c, OWNER, run_id, graph.workflow_id, 1, graph.approval_hash()
            )
        with psycopg.connect(dry) as c:
            store.import_run(c, OWNER, run_id, payload)
        with psycopg.connect(app) as c:
            store.acknowledge_run(c, OWNER, run_id, payload)
        assert run_once(*args, enroll=True) == "active"

        def write(key):
            at = datetime.now(UTC) - timedelta(seconds=1)
            with psycopg.connect(writer) as c:
                ingest(c, Candidate("UST_10Y", key, "4.2", at, at, at))
                c.execute(
                    "INSERT INTO ops.collector_health(series_id,status,reason) "
                    "VALUES ('UST_10Y','healthy','fixture') ON CONFLICT(series_id) "
                    "DO UPDATE SET checked_at=clock_timestamp()"
                )

        def expire(kind):
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                c.execute(
                    "UPDATE workflow.market_ingress_polls SET "
                    "checked_at=clock_timestamp()-interval '121 seconds', "
                    "continuity_since=clock_timestamp()-interval '122 seconds' "
                    "WHERE run_id=%s AND kind=%s",
                    (run_id, kind),
                )

        def history():
            with psycopg.connect(dry) as c:
                return c.execute(
                    "SELECT ordinal,frame,projection FROM workflow.market_ingress_evaluations "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (run_id,),
                ).fetchall()

        # A producer host clock ahead of PostgreSQL must not create a future
        # outbox commit timestamp that the database-clock consumer rejects.
        class AheadClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + timedelta(seconds=5)

        with monkeypatch.context() as host_clock:
            host_clock.setattr(market_store, "datetime", AheadClock)
            write("first")
        assert run_once(*args, evaluate=True) == "waiting_ingress"
        assert run_once(*args) == "received"
        assert run_once(*args, evaluate=True) == "waiting_clock_poll"
        assert history() == []
        assert run_once(*args, clock=True) == "idle"
        assert run_once(*args, evaluate=True) == "evaluated"
        assert history()[-1][1]["points"]["UST_10Y"]["reason"] == "ready"
        expire("ingress")
        assert run_once(*args, evaluate=True) == "waiting_ingress_poll"
        # An ingress restart alone must not mask the outage.
        assert run_once(*args) == "idle"
        assert run_once(*args, evaluate=True) == "waiting_clock_recovery"
        assert len(history()) == 1
        # The recovery clock and its successful poll must commit together.
        from autoaxe.infrastructure.workflow_ingress_monitor import record_poll

        with (
            psycopg.connect(app) as a,
            psycopg.connect(dry) as m,
            psycopg.connect(reader) as r,
        ):
            digest = store.check_import(a, OWNER, run_id)
            result = evaluation.consume(a, m, r, OWNER, run_id, digest, clock_only=True)
            assert result == "clocked"
            record_poll(m, r, run_id, "clock", result)
            m.rollback()
        assert run_once(*args, evaluate=True) == "waiting_clock_recovery"
        assert len(history()) == 1
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: run_once(*args, clock=True), range(2)))
        assert sorted(results) == ["clocked", "idle"]
        clock_frame = history()[-1][1]
        assert clock_frame["kind"] == "clock"
        assert clock_frame["points"]["UST_10Y"]["version"] == 1
        assert clock_frame["points"]["UST_10Y"]["reason"] == "await_new_event"
        assert clock_frame["points"]["UST_10Y"]["advanced_hashes"] == []
        assert not history()[-1][2]["source_quality_ok"]
        assert run_once(*args, evaluate=True) == "idle"
        write("second")
        assert run_once(*args) == "received"
        expire("clock")
        assert run_once(*args, evaluate=True) == "waiting_clock_poll"
        assert len(history()) == 2
        assert run_once(*args, clock=True) == "idle"
        # An inconsistent ingress snapshot cannot admit a new market frame.
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
            c.execute(
                "UPDATE workflow.market_ingress_polls SET source_heads='{}'::jsonb "
                "WHERE run_id=%s AND kind='ingress'",
                (run_id,),
            )
        assert run_once(*args, evaluate=True) == "waiting_ingress_snapshot"
        assert len(history()) == 2
        assert run_once(*args) == "idle"
        assert run_once(*args, evaluate=True) == "evaluated"
        assert history()[-1][1]["points"]["UST_10Y"]["version"] == 2
        # Each quote is accepted while it is the actual latest observation,
        # but the evaluator is deliberately delayed until three receipts exist.
        # This differs from the superseded-at-drain case tested below.
        with monkeypatch.context() as short:
            short.setattr(evaluation, "CHECKPOINT_INTERVAL", 4)
            for key in ("merge-1", "merge-2", "merge-3"):
                write(key)
                assert run_once(*args) == "received"
            with (
                psycopg.connect(app) as a,
                psycopg.connect(dry) as m,
                psycopg.connect(reader) as r,
            ):
                digest = store.check_import(a, OWNER, run_id)
                assert evaluation.consume(a, m, r, OWNER, run_id, digest) == "evaluated"
                trial = m.execute(
                    "SELECT frame,result_hash FROM workflow.market_ingress_evaluations "
                    "WHERE run_id=%s AND ordinal>3 ORDER BY ordinal",
                    (run_id,),
                ).fetchall()
                assert len(trial) == 3
                assert m.execute(
                    "SELECT ordinal FROM workflow.market_ingress_anchors WHERE run_id=%s",
                    (run_id,),
                ).fetchall() == [(4,)]
                m.rollback()
            assert len(history()) == 3
            with ThreadPoolExecutor(max_workers=2) as pool:
                replies = list(pool.map(lambda _: run_once(*args, evaluate=True), range(2)))
            assert sorted(replies) == ["evaluated", "idle"]
            with psycopg.connect(dry) as c:
                committed = c.execute(
                    "SELECT frame,result_hash FROM workflow.market_ingress_evaluations "
                    "WHERE run_id=%s AND ordinal>3 ORDER BY ordinal",
                    (run_id,),
                ).fetchall()
                assert committed == trial
                for index, (frame, _) in enumerate(committed, 3):
                    point = frame["points"]["UST_10Y"]
                    assert frame["receipt_merge"] is True
                    assert point["version"] == index and point["reason"] == "ready"
                    assert len(point["advanced_hashes"]) == 1
                    at = c.execute(
                        "SELECT received_at FROM workflow.market_ingress_refs "
                        "WHERE run_id=%s AND series_id='UST_10Y' AND series_version=%s",
                        (run_id, index),
                    ).fetchone()[0]
                    assert evaluation.Frame.model_validate(frame).as_of == at
            assert run_once(*args, audit_through=4) == "audited"
            assert run_once(*args, evaluate=True) == "idle"
            for ordinal in range(4, 7):
                with (
                    psycopg.connect(app) as a,
                    psycopg.connect(dry) as m,
                    psycopg.connect(reader) as r,
                ):
                    digest = store.check_import(a, OWNER, run_id)
                    version = a.execute(
                        "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s",
                        (OWNER,),
                    ).fetchone()[0]
                    audit = evaluation.read_history(
                        a, m, r, OWNER, run_id, digest, version, ordinal
                    )
                    assert audit.ordinal == ordinal and not audit.execution_allowed
            # A privileged corruption of the receipt's ordering witness is
            # detectable without changing the old receipt hash algorithm.
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                original_at = c.execute(
                    "SELECT received_at FROM workflow.market_ingress_refs "
                    "WHERE run_id=%s AND series_id='UST_10Y' AND series_version=4",
                    (run_id,),
                ).fetchone()[0]
                c.execute(
                    "UPDATE workflow.market_ingress_refs SET received_at="
                    "received_at+interval '1 microsecond' "
                    "WHERE run_id=%s AND series_id='UST_10Y' AND series_version=4",
                    (run_id,),
                )
            try:
                with (
                    psycopg.connect(app) as a,
                    psycopg.connect(dry) as m,
                    psycopg.connect(reader) as r,
                ):
                    digest = store.check_import(a, OWNER, run_id)
                    version = a.execute(
                        "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s",
                        (OWNER,),
                    ).fetchone()[0]
                    with pytest.raises(
                        store.Conflict, match="merged ingress receipt time mismatch"
                    ):
                        evaluation.read_history(a, m, r, OWNER, run_id, digest, version, 5)
            finally:
                with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                    c.execute(
                        "UPDATE workflow.market_ingress_refs SET received_at=%s "
                        "WHERE run_id=%s AND series_id='UST_10Y' AND series_version=4",
                        (original_at, run_id),
                    )
            assert run_once(*args, evaluate=True) == "idle"
        with psycopg.connect(dry) as c:
            assert c.execute("SELECT count(*) FROM workflow.intents").fetchone() == (0,)
            assert c.execute("SELECT evaluation_seq FROM workflow.runs").fetchone() == (0,)


def assert_archived_ingress_history(
    monkeypatch, *, admin, app, dry, reader, graph, child, run, history, worker
):
    run_uri = ROOT + f"/dry-runs/{run}"
    listing = run_uri + "/ingress-history"
    parent_uri = ROOT + f"/workflows/{graph.workflow_id}"
    child_uri = ROOT + f"/workflows/{child.workflow_id}"
    root = {
        "run_id": run,
        "workflow_id": graph.workflow_id,
        "workflow_version": 1,
        "approval_hash": graph.approval_hash(),
    }

    def ledger():
        with psycopg.connect(dry) as c:
            return [
                c.execute(query, (run,)).fetchall()
                for query in (
                    "SELECT * FROM workflow.market_ingress_runs WHERE run_id=%s",
                    "SELECT * FROM workflow.market_ingress_series WHERE run_id=%s",
                    "SELECT * FROM workflow.market_ingress_polls WHERE run_id=%s ORDER BY kind",
                    "SELECT * FROM workflow.market_ingress_refs "
                    "WHERE run_id=%s ORDER BY series_version",
                    "SELECT * FROM workflow.market_ingress_evaluations "
                    "WHERE run_id=%s ORDER BY ordinal",
                    "SELECT * FROM workflow.market_ingress_anchors "
                    "WHERE run_id=%s ORDER BY ordinal",
                    "SELECT * FROM workflow.runs WHERE run_id=%s",
                )
            ]

    with lifecycle_owner(monkeypatch, app=app, dry=dry, reader=reader) as owner:
        next_child = child.model_copy(update={"workflow_version": 2})
        response = owner.put(
            child_uri,
            json={"expected_version": 1, "definition": next_child.model_dump(mode="json")},
        )
        assert response.status_code == 200
        raw = graph.model_dump(mode="json")
        raw["workflow_version"] = 2
        for n in raw["nodes"]:
            if n["node_type"] == "workflow_condition":
                n["config"].update(workflow_version=2, approval_hash=next_child.approval_hash())
        response = owner.put(parent_uri, json={"expected_version": 1, "definition": raw})
        assert response.status_code == 200
        assert owner.delete(parent_uri + "/versions/1").status_code == 409
        stopped = owner.post(run_uri + "/stop")
        assert stopped.status_code == 200 and stopped.json()["stopped"] is True
        assert worker() == "stopped"
        release = owner.post(ROOT + f"/run-reservations/{run}/release")
        assert release.status_code == 200 and release.json()["status"] == "released"
        assert owner.delete(child_uri + "/versions/1").status_code == 409
        assert owner.delete(parent_uri + "/versions/1").status_code == 204
        assert owner.delete(child_uri + "/versions/1").status_code == 204
        assert owner.get(parent_uri + "?version=1").status_code == 404
        assert owner.get(child_uri + "?version=1").status_code == 404
        detail = owner.get(run_uri + "/detail")
        assert detail.status_code == 200
        assert detail.json()["reservation_status"] == "released"
        assert detail.json()["definition_archived"] is True
        assert detail.json()["definition"]["approval_hash"] == root["approval_hash"]
        assert owner.post(ROOT + "/dry-runs", json=root).status_code == 409
        fresh = owner.post(ROOT + "/dry-runs", json={**root, "run_id": run + "-archived"})
        assert fresh.status_code == 404
        with pytest.raises(store.Conflict, match="^run reference released$"):
            worker()

        def page(query=""):
            response = owner.get(listing + query)
            assert response.status_code == 200, response.json()
            assert response.headers["Cache-Control"] == "no-store"
            return response.json()

        old_ledger = ledger()
        fields = {"ordinal", "as_of", "frame_kind", "frame_hash"}
        pointers = [{key: row[key] for key in fields} for row in reversed(history)]
        snapshot_binding = ingress.binding

        def binding_with_lock(market, sid, unit):
            with psycopg.connect(admin, dbname="autoaxe_app", autocommit=True) as c:
                with pytest.raises(LockNotAvailable):
                    c.execute(
                        "SELECT 1 FROM identity.user_grants WHERE subject_ref=%s FOR UPDATE NOWAIT",
                        (OWNER,),
                    )
            return snapshot_binding(market, sid, unit)

        with monkeypatch.context() as metadata:
            metadata.setattr(evaluation, "resolve", lambda *a, **kw: pytest.fail("implicit replay"))
            metadata.setattr(ingress, "binding", binding_with_lock)
            assert page("?limit=2") == {**root, "data": pointers[:2], "next_cursor": 2}
            assert page("?before=2") == {**root, "data": pointers[2:], "next_cursor": None}
            assert page() == {**root, "data": pointers, "next_cursor": None}
            assert page("?before=1") == {**root, "data": [], "next_cursor": None}
            for query in ("limit=0", "limit=21", "before=0", "before=65537", "before=bad"):
                assert owner.get(listing + "?" + query).status_code == 422
            assert owner.get(listing + "?before=4").status_code == 404
        for row in history:
            response = owner.get(f"{listing}/{row['ordinal']}")
            assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
            assert response.json() == row
        assert ledger() == old_ledger


@pytest.mark.integration
@pytest.mark.parametrize("archive", [False, True], ids=["active-integrity", "archived-history"])
def test_committed_market_ingress_reference_checkpoint(monkeypatch, tmp_path, archive):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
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
        writer, reader = dsn("autoaxe_market"), dsn("autoaxe_market", "read")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_DRY_RUN_RUNTIME_DSN", dry)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", ORIGIN)
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES.replace("]", ',"indicators:read"]')),
            )
            c.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OTHER, SCOPES.replace("]", ',"indicators:read"]')),
            )
        with psycopg.connect(app) as c:
            sessions = {
                who: create_session(c, who, ISSUER, datetime.now(UTC) + timedelta(hours=1))
                for who in (OWNER, OTHER)
            }

        def client(who):
            c = TestClient(create_app(), base_url=ORIGIN)
            c.cookies.set("__Host-autoaxe-sid", sessions[who][0])
            return c

        owner_client, other_client = client(OWNER), client(OTHER)
        path = ROOT + "/dry-runs/ingress-run/live-view"

        def view():
            reply = owner_client.get(path)
            assert reply.status_code == 200, reply.text
            return reply.json()["committed"]

        child = Graph.model_validate(
            {**market_graph().model_dump(mode="json"), "workflow_id": "ingress-child"}
        )
        ref = dict(
            workflow_id=child.workflow_id, workflow_version=1, approval_hash=child.approval_hash()
        )
        graph = Graph.model_validate(
            {
                **market_graph().model_dump(mode="json"),
                "nodes": [
                    node("left", "workflow_condition", **ref),
                    node("right", "workflow_condition", **ref),
                    node("both", "logic", operator="AND"),
                    node("out", "condition_result"),
                ],
                "edges": [edge("left", "both"), edge("right", "both"), edge("both", "out")],
            }
        )
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, child, 0)
            store.save_definition(c, OWNER, graph, 0)

        def new_run(run_id):
            with psycopg.connect(app) as c:
                payload = store.reserve_run(
                    c, OWNER, run_id, graph.workflow_id, 1, graph.approval_hash()
                )
            with psycopg.connect(dry) as c:
                store.import_run(c, OWNER, run_id, payload)
            with psycopg.connect(app) as c:
                store.acknowledge_run(c, OWNER, run_id, payload)

        def tick(run_id, *, enroll=False, evaluate=False, clock=False):
            return run_once(
                app, dry, reader, OWNER, run_id, enroll=enroll, evaluate=evaluate, clock=clock
            )

        def write(key, value, *, age=1):
            stamp = datetime.now(UTC) - timedelta(seconds=age)
            with psycopg.connect(writer) as c:
                result = ingest(c, Candidate("UST_10Y", key, value, stamp, stamp, stamp))
                c.execute(
                    "INSERT INTO ops.collector_health(series_id,status,reason) "
                    "VALUES ('UST_10Y','healthy','fixture') "
                    "ON CONFLICT(series_id) DO UPDATE SET status='healthy',"
                    "checked_at=clock_timestamp()"
                )
                return result

        new_run("ingress-run")
        with pytest.raises(PermissionDenied):
            tick("ingress-run", enroll=True)
        with pytest.raises(PermissionError):
            run_once(app, dry, reader, OTHER, "ingress-run", enroll=True)
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c,
                "yfinance",
                approved=True,
                evidence="disposable-fixture-only",
                fetch=True,
                storage=True,
                trading=True,
            )
        write("baseline", "4.1")
        assert tick("ingress-run", enroll=True) == "active"
        assert view()["ordinal"] == 0
        assert all(not p["recent"] for p in view()["polls"])
        assert other_client.get(path).status_code == 404
        assert tick("ingress-run", enroll=True) == "active"
        assert tick("ingress-run", evaluate=True) == "waiting_ingress_poll"
        assert tick("ingress-run") == "idle"
        assert tick("ingress-run", evaluate=True) == "waiting_clock_poll"
        assert tick("ingress-run", clock=True) == "idle"
        assert tick("ingress-run", evaluate=True) == "idle"
        # A market-enrolled run must never accept the public synthetic lane.
        with psycopg.connect(app) as c:
            digest = store.check_import(c, OWNER, "ingress-run")
            auth = c.execute(
                "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s", (OWNER,)
            ).fetchone()[0]
        with psycopg.connect(dry) as c:
            with pytest.raises(store.Conflict, match="reserved for committed"):
                store.commit_evaluation(c, OWNER, "ingress-run", digest, event(0))
            with pytest.raises(store.Conflict, match="reserved for committed"):
                store.enable_clock(c, OWNER, "ingress-run", digest, auth)
            with pytest.raises(store.Conflict, match="reserved for committed"):
                workflow_inbox.enqueue(c, OWNER, "ingress-run", digest, auth, event(0))
            with pytest.raises(store.Conflict, match="reserved for committed"):
                workflow_capture.enqueue(c, OWNER, "ingress-run", digest, auth, "fixture-capture")
        # The unrelated existing-capture control retains a live pin, so it
        # belongs only to the unchanged active-integrity variant.
        if not archive:
            new_run("existing-capture")
            with psycopg.connect(app) as c:
                capture_digest = store.check_import(c, OWNER, "existing-capture")
            with psycopg.connect(dry) as c:
                workflow_capture.enqueue(
                    c, OWNER, "existing-capture", capture_digest, auth, "prior"
                )
            with pytest.raises(store.Conflict, match="fresh active"):
                tick("existing-capture", enroll=True)
        with psycopg.connect(writer) as c:
            stamp = datetime.now(UTC) - timedelta(seconds=1)
            ingest(c, Candidate("UST_10Y", "rolled-back", "4.2", stamp, stamp, stamp))
            c.rollback()
        assert tick("ingress-run") == "idle"
        first, _, _ = write("first", "4.3")
        assert tick("ingress-run", evaluate=True) == "waiting_ingress"
        # Simulate loss of the mode transaction after a successful read:
        # neither its cursor nor the reference may survive.
        with (
            psycopg.connect(app) as a,
            psycopg.connect(dry) as m,
            psycopg.connect(reader) as r,
        ):
            digest = store.check_import(a, OWNER, "ingress-run")
            assert ingress.drain(a, m, r, OWNER, "ingress-run", digest) == "received"
            m.rollback()
        with psycopg.connect(dry) as c:
            assert c.execute("SELECT count(*) FROM workflow.market_ingress_refs").fetchone() == (0,)
            assert c.execute(
                "SELECT last_version FROM workflow.market_ingress_series"
            ).fetchone() == (1,)
        # Independent consumers serialize on the same run row.
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: tick("ingress-run"), range(2)))
        assert sorted(replies) == ["idle", "received"]
        snapshot = view()
        assert snapshot["series"][0]["pending_evaluation"] == 1
        assert snapshot["series"][0]["source_head_at_poll"] == 2
        assert snapshot["ordinal"] == 0
        # A rolled-back condition evaluation must not consume the durable refs.
        with (
            psycopg.connect(app) as a,
            psycopg.connect(dry) as m,
            psycopg.connect(reader) as r,
        ):
            digest = store.check_import(a, OWNER, "ingress-run")
            assert evaluation.consume(a, m, r, OWNER, "ingress-run", digest) == "evaluated"
            m.rollback()
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: tick("ingress-run", evaluate=True), range(2)))
        assert sorted(replies) == ["evaluated", "idle"]
        snapshot = view()
        assert snapshot["frame_kind"] == "market" and snapshot["ordinal"] == 1
        assert snapshot["historical"]["execution_allowed"] is False
        assert snapshot["series"][0]["pending_evaluation"] == 0
        assert all(n["value"] is None for n in snapshot["historical"]["nodes"].values())
        history_path = ROOT + "/dry-runs/ingress-run/ingress-history/"
        response = owner_client.get(history_path + "1")
        assert response.status_code == 200, response.text
        audited = response.json()
        assert audited["execution_allowed"] is False
        assert audited["frame_hash"] == snapshot["frame_hash"]
        assert audited["approval_hash"] == graph.approval_hash()
        assert audited["nodes"] == snapshot["historical"]["nodes"]
        # This test retains the real DB clock. Outside the regular session
        # the evaluator must not invent a child invocation.
        outside = audited["nodes"]["left"]["reason"] == "outside_regular_session"
        expected_paths = {()} if outside else {(), ("left",), ("right",)}
        assert {tuple(p["path"]) for p in audited["paths"]} == expected_paths
        assert all(
            p["approval_hash"] == child.approval_hash() for p in audited["paths"] if p["path"]
        )
        assert all(n["value"] is None for p in audited["paths"] for n in p["nodes"].values())
        assert owner_client.get(history_path + "2").status_code == 404
        assert other_client.get(history_path + "1").status_code == 403
        late, _, _ = write("late", "4.4", age=400)
        assert tick("ingress-run", evaluate=True) == "waiting_ingress"
        # A separate clock worker can invalidate the old reference while ingress lags.
        with (
            psycopg.connect(app) as a,
            psycopg.connect(dry) as m,
            psycopg.connect(reader) as r,
        ):
            digest = store.check_import(a, OWNER, "ingress-run")
            assert (
                evaluation.consume(a, m, r, OWNER, "ingress-run", digest, clock_only=True)
                == "clocked"
            )
            m.rollback()
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: tick("ingress-run", clock=True), range(2)))
        assert sorted(replies) == ["clocked", "idle"]
        snapshot = view()
        assert snapshot["frame_kind"] == "clock" and snapshot["ordinal"] == 2
        response = owner_client.get(history_path + "2")
        assert response.status_code == 200, response.text
        clock_audit = response.json()
        assert clock_audit["frame_kind"] == "clock"
        assert len(clock_audit["paths"]) == 1
        assert all(e["status"] == "unevaluated" for e in response.json()["paths"][0]["edges"])
        assert owner_client.get(history_path + "1").json() == audited
        assert snapshot["series"][0]["evaluated_version"] == 2
        assert not snapshot["historical"]["source_quality_ok"]
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
            c.execute(
                "UPDATE workflow.market_ingress_polls SET "
                "checked_at=clock_timestamp()-interval '121 seconds', "
                "continuity_since=clock_timestamp()-interval '122 seconds' "
                "WHERE run_id='ingress-run' AND kind='clock'"
            )
        assert not next(p for p in view()["polls"] if p["kind"] == "clock")["recent"]
        assert tick("ingress-run", evaluate=True) == "waiting_ingress"
        assert tick("ingress-run") == "received"
        assert tick("ingress-run", evaluate=True) == "waiting_clock_poll"
        assert tick("ingress-run", clock=True) == "idle"
        assert tick("ingress-run", evaluate=True) == "evaluated"
        assert tick("ingress-run", evaluate=True) == "idle"
        with psycopg.connect(dry) as c:
            assert c.execute(
                "SELECT baseline_version,last_version FROM workflow.market_ingress_series"
            ).fetchone() == (1, 3)
            rows = c.execute(
                "SELECT series_version,observation_id::text,status,reason "
                "FROM workflow.market_ingress_refs ORDER BY series_version"
            ).fetchall()
            assert rows == [
                (2, first, "ready", "ready_reference"),
                (3, late, "unknown", "stale_or_future"),
            ]
            assert c.execute("SELECT evaluation_seq FROM workflow.runs").fetchone() == (0,)
            assert c.execute("SELECT count(*) FROM workflow.intents").fetchone() == (0,)
            frames = c.execute(
                "SELECT ordinal,frame,projection FROM workflow.market_ingress_evaluations "
                "ORDER BY ordinal"
            ).fetchall()
            assert [f[0] for f in frames] == [1, 2, 3]
            assert frames[0][1]["points"]["UST_10Y"]["reason"] == "ready"
            assert "kind" not in frames[0][1]  # Legacy canonical event frame.
            clock_frame = frames[1][1]
            assert clock_frame["kind"] == "clock"
            assert clock_frame["points"]["UST_10Y"]["version"] == 2
            assert clock_frame["points"]["UST_10Y"]["advanced_hashes"] == []
            assert clock_frame["points"]["UST_10Y"]["reason"] == "await_new_event"
            assert frames[2][1]["points"]["UST_10Y"]["reason"] == "unknown"
            assert not frames[1][2]["source_quality_ok"]
            assert all(not f[2]["execution_allowed"] for f in frames)
            assert all(n["value"] is None for f in frames for n in f[2]["nodes"].values())
            with pytest.raises(InsufficientPrivilege), c.transaction():
                c.execute("UPDATE workflow.market_ingress_evaluations SET frame=frame WHERE false")
            with pytest.raises(InsufficientPrivilege), c.transaction():
                c.execute("UPDATE workflow.market_ingress_refs SET reason='fake' WHERE false")
        with psycopg.connect(reader) as c, pytest.raises(InsufficientPrivilege):
            c.execute("SELECT envelope FROM ops.outbox LIMIT 1")
        if archive:
            listed = history_path.rstrip("/")
            third = owner_client.get(history_path + "3")
            assert third.status_code == 200 and third.json()["source_quality_ok"] is False
            historical = (audited, clock_audit, third.json())
            assert_archived_ingress_history(
                monkeypatch,
                admin=admin,
                app=app,
                dry=dry,
                reader=reader,
                graph=graph,
                child=child,
                run="ingress-run",
                history=historical,
                worker=lambda: tick("ingress-run", evaluate=True),
            )
            assert other_client.get(listed).status_code == 403
            with TestClient(create_app(), base_url=ORIGIN) as anonymous:
                assert anonymous.get(listed).status_code == 401
            if os.getenv("AUTOAXE_PHASE3_BROWSER") == "1":
                from test_workflow_browser import assert_retained_history_browser

                assert_retained_history_browser(
                    monkeypatch,
                    tmp_path,
                    app=app,
                    dry=dry,
                    reader=reader,
                    expected=historical,
                    lane="ingress",
                )
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                set_permission(
                    c,
                    "yfinance",
                    approved=True,
                    evidence="disposable-ingress-history-permission-rotation",
                    fetch=True,
                    storage=True,
                    trading=True,
                )
            # Source authorization remains currently enabled; the old binding is not.
            for endpoint in (listed + "?before=3&limit=1", history_path + "2"):
                denied = owner_client.get(endpoint)
                assert denied.status_code == 403 and denied.headers["Cache-Control"] == "no-store"
                assert "data" not in denied.json()
            with psycopg.connect(admin, dbname="autoaxe_app") as c:
                c.execute(
                    "UPDATE identity.user_grants SET auth_version=auth_version+1 "
                    "WHERE subject_ref=%s",
                    (OWNER,),
                )
            assert owner_client.get(listed).status_code == 401
            with lifecycle_owner(monkeypatch, app=app, dry=dry, reader=reader) as new_owner:
                assert new_owner.get(listed).status_code == 403
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT count(*) FROM workflow.market_ingress_evaluations"
                ).fetchone() == (3,)
                assert c.execute("SELECT count(*) FROM workflow.intents").fetchone() == (0,)
            with psycopg.connect(reader) as c:
                assert c.execute("SELECT count(*) FROM ops.jobs").fetchone() == (0,)
            return

        # Missing outbox version must not advance the cursor or commit later refs.
        new_run("gap-run")
        assert tick("gap-run", enroll=True) == "active"
        write("gap", "4.5")
        write("after-gap", "4.6")
        assert tick("ingress-run") == "received"
        assert tick("ingress-run", evaluate=True) == "evaluated"
        with psycopg.connect(dry) as c:
            frame = c.execute(
                "SELECT frame FROM workflow.market_ingress_evaluations WHERE ordinal=4"
            ).fetchone()[0]
            point = frame["points"]["UST_10Y"]
            assert point["reason"] == "coalesced_gap" and len(point["advanced_hashes"]) == 2
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute("DELETE FROM ops.outbox WHERE aggregate_id='UST_10Y' AND aggregate_version=4")
        # Pointer metadata does not claim the originals can still be replayed.
        pointer = owner_client.get(history_path.rstrip("/") + "?limit=1")
        assert pointer.status_code == 200 and pointer.headers["Cache-Control"] == "no-store"
        assert pointer.json()["data"][0]["ordinal"] == 4
        assert pointer.json()["data"][0]["frame_kind"] == "market"
        assert owner_client.get(history_path + "4").status_code == 409
        assert view()["status"] == "active"  # Read failure must not block the worker.
        assert tick("gap-run") == "blocked"
        # The coalesced intermediate event is part of the replay integrity chain.
        assert tick("ingress-run", evaluate=True) == "blocked"
        assert view()["status"] == "blocked"
        assert all(not p["recent"] for p in view()["polls"])
        with psycopg.connect(dry) as c:
            assert c.execute(
                "SELECT last_version FROM workflow.market_ingress_series WHERE run_id='gap-run'"
            ).fetchone() == (3,)
            assert c.execute(
                "SELECT reason FROM workflow.market_ingress_runs WHERE run_id='gap-run'"
            ).fetchone() == ("market_reference_integrity_or_gap",)
            assert c.execute(
                "SELECT count(*) FROM workflow.market_ingress_refs WHERE run_id='gap-run'"
            ).fetchone() == (0,)
        # Stop is serialized with receipt insertion; no new references afterward.
        new_run("stop-ingress")
        assert tick("stop-ingress", enroll=True) == "active"
        with psycopg.connect(app) as c:
            digest = store.check_import(c, OWNER, "stop-ingress")
        with psycopg.connect(dry) as c:
            store.stop_run(c, OWNER, "stop-ingress", digest)
        write("after-stop", "4.7")
        assert tick("stop-ingress") == "stopped"
        assert tick("stop-ingress", evaluate=True) == "stopped"
        assert tick("stop-ingress", clock=True) == "stopped"
        # A modified checkpoint cannot silently skip a committed reference.
        new_run("cursor-tamper")
        assert tick("cursor-tamper", enroll=True) == "active"
        with psycopg.connect(dry) as c:
            c.execute(
                "UPDATE workflow.market_ingress_series SET last_version=last_version+1 "
                "WHERE run_id='cursor-tamper'"
            )
        assert tick("cursor-tamper") == "blocked"
        new_run("grant-changed")
        assert tick("grant-changed", enroll=True) == "active"
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "UPDATE identity.user_grants SET auth_version=auth_version+1 WHERE subject_ref=%s",
                (OWNER,),
            )
        assert tick("grant-changed") == "blocked"
        new_run("revoked-ingress")
        assert tick("revoked-ingress", enroll=True) == "active"
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c,
                "yfinance",
                approved=True,
                evidence="disposable-revocation",
                fetch=True,
                storage=True,
                trading=False,
            )
        assert tick("revoked-ingress", evaluate=True) == "blocked"
        with psycopg.connect(dry) as c:
            assert c.execute(
                "SELECT reason FROM workflow.market_ingress_runs WHERE run_id='cursor-tamper'"
            ).fetchone() == ("checkpoint_integrity",)
            assert c.execute(
                "SELECT reason FROM workflow.market_ingress_runs WHERE run_id='grant-changed'"
            ).fetchone() == ("authority_changed_or_fixture_advanced",)
            assert c.execute(
                "SELECT reason FROM workflow.market_ingress_runs WHERE run_id='revoked-ingress'"
            ).fetchone() == ("consumer_source_authority_changed",)
            assert c.execute("SELECT count(*) FROM workflow.market_ingress_refs").fetchone() == (4,)
            assert c.execute(
                "SELECT count(*) FROM workflow.market_ingress_evaluations"
            ).fetchone() == (4,)
        # The old session cannot disclose history after a grant-version change.
        assert owner_client.get(path).status_code == 401
        with psycopg.connect(app) as c:
            new_sid, _ = create_session(c, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
        owner_client.cookies.set("__Host-autoaxe-sid", new_sid)
        redacted = view()
        assert redacted["status"] == "authority_changed"
        assert owner_client.get(history_path + "1").status_code == 403
        assert redacted["frame_hash"] is None and redacted["approval_hash"] is None
        assert (
            redacted["historical"] is None and redacted["series"] == [] and redacted["polls"] == []
        )
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "UPDATE identity.user_grants SET scopes=%s::jsonb,auth_version=auth_version+1 "
                "WHERE subject_ref=%s",
                (SCOPES, OWNER),
            )
        with psycopg.connect(app) as c:
            new_sid, _ = create_session(c, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
        owner_client.cookies.set("__Host-autoaxe-sid", new_sid)
        assert view() is None

"""Actual committed outbox ingress; only disposable PG17 data and grants."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from psycopg.errors import InsufficientPrivilege
from test_workflow_core import child_graph, edge, graph_data, node
from test_workflow_db import IMAGE, OTHER, OWNER, SCOPES
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.market import Candidate
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.workflow_market_ingress_cli import run_once
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, ingest, set_permission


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
def test_committed_market_ingress_reference_checkpoint(monkeypatch):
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
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES.replace("]", ',"indicators:read"]')),
            )
        graph = market_graph()
        with psycopg.connect(app) as c:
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

        def tick(run_id, *, enroll=False):
            return run_once(app, dry, reader, OWNER, run_id, enroll=enroll)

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
        assert tick("ingress-run", enroll=True) == "active"
        assert tick("ingress-run") == "idle"
        with psycopg.connect(writer) as c:
            stamp = datetime.now(UTC) - timedelta(seconds=1)
            ingest(c, Candidate("UST_10Y", "rolled-back", "4.2", stamp, stamp, stamp))
            c.rollback()
        assert tick("ingress-run") == "idle"
        first, _, _ = write("first", "4.3")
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
        late, _, _ = write("late", "4.4", age=400)
        assert tick("ingress-run") == "received"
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
            with pytest.raises(InsufficientPrivilege), c.transaction():
                c.execute("UPDATE workflow.market_ingress_refs SET reason='fake' WHERE false")
        with psycopg.connect(reader) as c, pytest.raises(InsufficientPrivilege):
            c.execute("SELECT envelope FROM ops.outbox LIMIT 1")
        # Missing outbox version must not advance the cursor or commit later refs.
        new_run("gap-run")
        assert tick("gap-run", enroll=True) == "active"
        write("gap", "4.5")
        write("after-gap", "4.6")
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute("DELETE FROM ops.outbox WHERE aggregate_id='UST_10Y' AND aggregate_version=4")
        assert tick("gap-run") == "blocked"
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
        assert tick("revoked-ingress") == "blocked"
        with psycopg.connect(dry) as c:
            assert c.execute(
                "SELECT reason FROM workflow.market_ingress_runs WHERE run_id='cursor-tamper'"
            ).fetchone() == ("checkpoint_integrity",)
            assert c.execute(
                "SELECT reason FROM workflow.market_ingress_runs WHERE run_id='grant-changed'"
            ).fetchone() == ("authority_changed_or_fixture_advanced",)
            assert c.execute(
                "SELECT reason FROM workflow.market_ingress_runs WHERE run_id='revoked-ingress'"
            ).fetchone() == ("source_authority_changed",)
            assert c.execute("SELECT count(*) FROM workflow.market_ingress_refs").fetchone() == (2,)

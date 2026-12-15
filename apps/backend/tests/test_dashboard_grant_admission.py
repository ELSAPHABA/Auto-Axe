"""Disposable PG proof of current grant parity across dashboard/SSE ledgers."""

import secrets
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import URL, create_engine
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.entrypoints.phase2_source_readiness import inspect
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session


@pytest.mark.integration
def test_all_snapshot_ledgers_deny_future_or_blank_grant_evidence(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    image = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
    with PostgresContainer(
        image, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user=pg.username, password=pg.password
        )
        migrations = Path(__file__).resolve().parents[1] / "alembic.ini"
        upgrade = command.upgrade

        def previous_market(config, revision):
            connection = config.attributes["connection"]
            if (
                connection.exec_driver_sql("SELECT current_database()").scalar_one()
                == "autoaxe_market"
            ):
                assert revision == "head"
                revision = "0076_document_revision_cursor"
            return upgrade(config, revision)

        with monkeypatch.context() as patch:
            patch.setattr(command, "upgrade", previous_market)
            passwords = provision(admin, migrations)

        def dsn(db, role):
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=role, password=passwords[role]
            )

        sources = ("binance_spot", "bls", "nvda_ir", "binance_options", "seibro")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            for source in (*sources, "cboe_expiry"):
                set_permission(
                    conn,
                    source,
                    approved=True,
                    evidence="synthetic fixture grant",
                    fetch=source != "cboe_expiry",
                    storage=True,
                )
            conn.execute(
                """INSERT INTO ops.seibro_adapter_grants
                   (permission_version,adapter_version,schema_version,interval_seconds,
                    reviewer_ref,evidence_ref)
                   SELECT permission_version,1,1,86400,'fixture reviewer',%s
                   FROM catalog.source_registry WHERE source_id='seibro'""",
                ("\t\n",),
            )
            adapter_before = conn.execute(
                """SELECT permission_version,adapter_version,schema_version,interval_seconds,
                          reviewer_ref,evidence_ref,verified_at FROM ops.seibro_adapter_grants"""
            ).fetchone()
            prior = conn.execute(
                "SELECT source_id,verified_at,evidence_ref FROM catalog.source_registry "
                "WHERE source_id=ANY(%s)",
                (list(sources),),
            ).fetchall()
            now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        assert len(prior) == len(sources)
        engine = create_engine(
            URL.create(
                "postgresql+psycopg",
                username="autoaxe_market_migration",
                password=passwords["autoaxe_market_migration"],
                host=opts["host"],
                port=int(opts["port"]),
                database="autoaxe_market",
            ),
            connect_args={"options": "-c role=autoaxe_market_owner"},
        )
        try:
            with engine.begin() as connection:
                config = Config(str(migrations))
                config.attributes["connection"] = connection
                command.upgrade(config, "0077_seibro_adapter_evidence")
        finally:
            engine.dispose()
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            assert (
                conn.execute(
                    """SELECT permission_version,adapter_version,schema_version,interval_seconds,
                          reviewer_ref,evidence_ref,verified_at FROM ops.seibro_adapter_grants"""
                ).fetchone()
                == adapter_before
            )
            assert conn.execute(
                "SELECT evidence_present FROM ops.seibro_adapter_grants"
            ).fetchone() == (False,)
            conn.execute("UPDATE ops.seibro_adapter_grants SET evidence_ref='fixture evidence'")
        owner = "https://idp.example.test/realms/fixture|snapshot-grant-owner"
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (owner,),
            )
        app_dsn = dsn("autoaxe_app", "autoaxe_app_runtime")
        with psycopg.connect(app_dsn) as conn:
            sid, _ = create_session(conn, owner, owner.split("|")[0], now + timedelta(hours=1))
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app_dsn)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", dsn("autoaxe_market", "autoaxe_market_read"))
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_BFF_POOL_ENABLED", "false")

        def visible(state):
            return (
                any(p.source_id == "binance_spot" for p in state.snapshot.data),
                "bls" in state.official_permissions,
                "nvda_ir" in state.guidance_permissions,
                state.options_permission is not None,
                state.seibro_permission is not None,
            )

        baseline = read_snapshot(sid, "fixture", touch=False)
        assert visible(baseline) == (True,) * len(sources)
        assert "cboe_expiry" in baseline.expiry_permissions
        assert baseline.seibro_state is not None and baseline.seibro_state[-1]
        failures = []
        for field, value in (
            ("verified_at", now + timedelta(days=1)),
            ("evidence_ref", "   "),
            ("evidence_ref", "\t\n"),
        ):
            # Fixed test-only SQL variants; never change an operating registry.
            statement = (
                "UPDATE catalog.source_registry SET verified_at=%s WHERE source_id=ANY(%s)"
                if field == "verified_at"
                else "UPDATE catalog.source_registry SET evidence_ref=%s WHERE source_id=ANY(%s)"
            )
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(statement, (value, list(sources)))
            try:
                hidden = read_snapshot(sid, "fixture", touch=False, previous=baseline)
                if any(visible(hidden)):
                    failures.append((field, visible(hidden)))
                assert hidden.expiry_permissions == baseline.expiry_permissions
                with psycopg.connect(dsn("autoaxe_market", "autoaxe_market_read")) as conn:
                    inventory = {s["source_id"]: s for s in inspect(conn)["sources"]}
                assert not any(
                    inventory[source]["fetch_storage_configuration_complete"] for source in sources
                )
                if field == "evidence_ref":
                    assert not any(
                        inventory[source]["evidence_reference_present"] for source in sources
                    )
                if not any(visible(hidden)):
                    assert any(
                        "authorization_changed" in event for event in changes(baseline, hidden)
                    )
            finally:
                with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                    for source, verified, evidence in prior:
                        conn.execute(
                            "UPDATE catalog.source_registry SET verified_at=%s,evidence_ref=%s "
                            "WHERE source_id=%s",
                            (verified, evidence, source),
                        )
            restored = read_snapshot(sid, "fixture", touch=False)
            assert visible(restored) == (True,) * len(sources)
        assert failures == []
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute("UPDATE ops.seibro_adapter_grants SET evidence_ref=%s", ("\t\n",))
        try:
            hidden = read_snapshot(sid, "fixture", touch=False, previous=baseline)
            assert visible(hidden) == (True,) * len(sources)
            assert hidden.seibro_state is not None and not hidden.seibro_state[-1]
            assert hidden.seibro_permission == baseline.seibro_permission
            assert any("market.refresh" in event for event in changes(baseline, hidden))
        finally:
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute("UPDATE ops.seibro_adapter_grants SET evidence_ref='fixture evidence'")
        restored = read_snapshot(sid, "fixture", touch=False)
        assert restored.seibro_state == baseline.seibro_state

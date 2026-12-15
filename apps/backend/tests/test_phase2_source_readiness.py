"""Source readiness is inventory, not an authorization or acceptance verdict."""

import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.market import Candidate, Quality
from autoaxe.entrypoints.phase2_source_readiness import inspect, summarize
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, ingest, set_permission

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
ROOT = Path(__file__).resolve().parents[1]


def source(report, name):
    return next(row for row in report["sources"] if row["source_id"] == name)


def test_report_never_claims_rights_from_registry_flags():
    cutoff = datetime(2026, 1, 1, tzinfo=UTC)
    row = dict(
        source_id="treasury",
        permission_status="approved",
        enabled=True,
        free_only=True,
        permission_version=2,
        allow_fetch=True,
        allow_storage=True,
        allow_redistribution=False,
        allow_trading=False,
        evidence_present=True,
        verified_at=cutoff - timedelta(seconds=1),
        registered_series=["UST_2Y_TREASURY", "unrelated"],
        current_heads=["UST_2Y_TREASURY", "unrelated"],
    )
    report = summarize([row], cutoff)
    assert report["phase2_acceptance"] == "VALIDATION_PENDING"
    result = source(report, "treasury")
    assert result["fetch_storage_configuration_complete"]
    assert (
        result["current_nonnull_market_heads"] == result["registered_expected_catalog_series"] == 1
    )
    assert not result["rights_independently_verified"]
    assert source(report, "cnn")["registry_status"] == "missing"
    row["verified_at"] = cutoff + timedelta(seconds=1)
    assert not source(summarize([row], cutoff), "treasury")["fetch_storage_configuration_complete"]


@pytest.mark.integration
def test_readiness_actual_read_role_and_grant_version(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **address, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, ROOT / "alembic.ini")

        def connect(role):
            return psycopg.connect(
                **address, dbname="autoaxe_market", user=role, password=passwords[role]
            )

        with connect("autoaxe_market_read") as conn:
            initial = source(inspect(conn), "treasury")
            assert initial["registered_expected_catalog_series"] == 5
            assert initial["current_nonnull_market_heads"] == 0
            assert not initial["fetch_storage_configuration_complete"]
            assert conn.execute("SHOW transaction_read_only").fetchone() == ("on",)
        with connect("autoaxe_market_runtime") as conn:
            with pytest.raises(PermissionDenied):
                inspect(conn)

        def grant(approved):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    "treasury",
                    approved=approved,
                    fetch=approved,
                    storage=approved,
                    redistribution=False,
                    trading=False,
                    evidence="disposable inventory test",
                )

        grant(True)
        with connect("autoaxe_market_runtime") as conn:
            # Synthetic historical observation, safely behind both fixture clocks.
            # The production future-availability guard remains unchanged.
            now = min(
                datetime.now(UTC), conn.execute("SELECT clock_timestamp()").fetchone()[0]
            ) - timedelta(days=1)
            ingest(
                conn,
                Candidate(
                    "UST_2Y_TREASURY",
                    now.date().isoformat(),
                    "3.25",
                    None,
                    now,
                    now,
                    Quality.UNKNOWN,
                    {
                        "official_daily": True,
                        "observation_date": now.date().isoformat(),
                        "field": "BC_2YEAR",
                        "unit": "percent",
                    },
                ),
            )
        with connect("autoaxe_market_read") as conn:
            current = source(inspect(conn), "treasury")
            assert current["current_nonnull_market_heads"] == 1
            assert current["fetch_storage_configuration_complete"]
            assert not current["rights_independently_verified"]
        grant(False)
        with connect("autoaxe_market_read") as conn:
            revoked = source(inspect(conn), "treasury")
            assert revoked["current_nonnull_market_heads"] == 0
            assert not revoked["fetch_storage_configuration_complete"]
        grant(True)
        with connect("autoaxe_market_read") as conn:
            rotated = source(inspect(conn), "treasury")
            assert rotated["current_nonnull_market_heads"] == 0
            assert rotated["fetch_storage_configuration_complete"]

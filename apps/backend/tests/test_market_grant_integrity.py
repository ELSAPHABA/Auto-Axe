"""Current source grants reject future verification and blank evidence everywhere."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from autoaxe.application import scrape_broker, seibro_review
from autoaxe.infrastructure import authorized_market, market_store
from autoaxe.infrastructure.market_store import PermissionDenied

NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)
FUTURE = NOW + timedelta(days=1)


class DictCursor:
    def __init__(self, *, evidence: str, future: bool):
        self.evidence = evidence
        self.future = future
        self.sql = ""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        self.sql = sql
        return self

    def fetchone(self):
        current_predicate = "verified_at<=clock_timestamp()" in self.sql
        row = {
            "source_id": "fixture",
            "series_id": "FIXTURE_PRICE",
            "mapping_version": 1,
            "permission_status": "approved",
            "enabled": True,
            "free_only": True,
            "allow_fetch": True,
            "allow_storage": True,
            "allow_redistribution": True,
            "allow_trading": True,
            "permission_version": 7,
            "evidence_ref": self.evidence,
        }
        if current_predicate:
            row["grant_current"] = not self.future
        else:
            row["verified_at"] = FUTURE if self.future else NOW
        return row


class GateConn:
    def __init__(self, *, evidence: str = "reviewed evidence", future: bool = False):
        self.evidence = evidence
        self.future = future

    def cursor(self, **kwargs):
        return DictCursor(evidence=self.evidence, future=self.future)


class TupleConn:
    def __init__(self, *, evidence: str = "reviewed evidence", future: bool = False):
        self.evidence = evidence
        self.future = future

    def execute(self, sql, params=None):
        current = "verified_at<=clock_timestamp()" in sql
        verified = (not self.future) if current else (FUTURE if self.future else NOW)
        if "FROM catalog.series s JOIN catalog.source_registry" in sql:
            row = (
                "fixture",
                1,
                "approved",
                True,
                True,
                True,
                True,
                verified,
                self.evidence,
                7,
            )
        elif "source_id='seibro'" in sql and "allow_redistribution" in sql:
            row = ("approved", True, True, verified, self.evidence, 7, True)
        elif "source_id='seibro'" in sql:
            row = ("approved", True, True, True, True, verified, self.evidence, 7)
        else:
            row = ("approved", True, True, True, True, verified, self.evidence, 7)
        return SimpleNamespace(fetchone=lambda: row)


@pytest.mark.parametrize(
    ("future", "evidence"),
    [(True, "reviewed evidence"), (False, " \t ")],
)
def test_generic_market_gate_rejects_malformed_current_grant(monkeypatch, future, evidence):
    monkeypatch.setattr(market_store, "verify_connection", lambda *args, **kwargs: None)
    with pytest.raises(PermissionDenied):
        market_store.gate(GateConn(evidence=evidence, future=future), "FIXTURE_PRICE", "storage")


@pytest.mark.parametrize(
    ("future", "evidence"),
    [(True, "reviewed evidence"), (False, " \n ")],
)
def test_authorized_market_read_rejects_malformed_current_grant(monkeypatch, future, evidence):
    monkeypatch.setattr(authorized_market, "verify_connection", lambda *args, **kwargs: None)
    with pytest.raises(PermissionDenied):
        authorized_market._read_authority(
            TupleConn(evidence=evidence, future=future),
            series_id="FIXTURE_PRICE",
            private_use=True,
        )


@pytest.mark.parametrize(
    ("future", "evidence"),
    [(True, "reviewed evidence"), (False, "  ")],
)
def test_scrape_permission_rejects_malformed_current_grant(future, evidence):
    with pytest.raises(PermissionDenied):
        scrape_broker.permission(TupleConn(evidence=evidence, future=future), "cnn")


@pytest.mark.parametrize(
    "permission",
    [seibro_review.storage_permission, seibro_review.browser_permission],
)
@pytest.mark.parametrize(
    ("future", "evidence"),
    [(True, "reviewed evidence"), (False, "\t")],
)
def test_seibro_permissions_reject_malformed_current_grant(permission, future, evidence):
    with pytest.raises(PermissionDenied):
        permission(TupleConn(evidence=evidence, future=future))


@pytest.mark.integration
def test_current_source_and_adapter_grants_fail_closed_pg17(monkeypatch):
    import secrets
    from pathlib import Path

    import psycopg
    from psycopg.types.json import Jsonb
    from testcontainers.postgres import PostgresContainer

    from autoaxe.adapters.manual_typed_api import _manual_permission
    from autoaxe.application.seibro_browser_runner import daily_adapter_grant
    from autoaxe.domain.binance_options import OptionSnapshot
    from autoaxe.domain.catalog import catalog
    from autoaxe.infrastructure.binance_options_store import query_snapshot, store_snapshot
    from autoaxe.infrastructure.db_bootstrap import provision
    from autoaxe.infrastructure.market_store import gate, set_permission

    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    image = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
    with PostgresContainer(
        image,
        username="fixture_admin",
        password=secrets.token_urlsafe(24),
        dbname="postgres",
    ) as pg:
        address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **address,
            dbname="postgres",
            user=pg.username,
            password=pg.password,
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(role):
            user = "autoaxe_market_" + role
            return psycopg.conninfo.make_conninfo(
                **address,
                dbname="autoaxe_market",
                user=user,
                password=passwords[user],
            )

        runtime, reader = dsn("runtime"), dsn("read")
        sources = (
            "yfinance",
            "cnn",
            "seibro",
            "manual:ECONOMIC_FORECAST",
            "binance_options",
        )
        evidence = {source: f"fixture grant {source}" for source in sources}
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            for source in sources:
                set_permission(
                    conn,
                    source,
                    approved=True,
                    evidence=evidence[source],
                    fetch=True,
                    storage=True,
                    trading=source == "seibro",
                )
            versions = dict(
                conn.execute(
                    "SELECT source_id,permission_version FROM catalog.source_registry "
                    "WHERE source_id=ANY(%s)",
                    (list(sources),),
                ).fetchall()
            )
            conn.execute(
                """INSERT INTO ops.scrape_adapter_grants
                   (source_id,permission_version,adapter_version,schema_version,
                    mapping_versions,interval_seconds,evidence_ref)
                   VALUES ('cnn',%s,1,1,%s,300,%s)""",
                (
                    versions["cnn"],
                    Jsonb({"CNN_FEAR_GREED_CNN": catalog()["CNN_FEAR_GREED_CNN"].mapping_version}),
                    "fixture CNN adapter evidence",
                ),
            )
            conn.execute(
                """INSERT INTO ops.seibro_adapter_grants
                   (source_id,permission_version,adapter_version,schema_version,
                    interval_seconds,reviewer_ref,evidence_ref)
                   VALUES ('seibro',%s,1,1,86400,%s,%s)""",
                (versions["seibro"], "fixture-reviewer", "fixture SEIBro adapter evidence"),
            )

        with psycopg.connect(runtime) as conn:
            grant = gate(conn, "NVDA_DAILY_OHLCV", "storage")
            assert grant["evidence_ref"] == evidence["yfinance"]
            assert scrape_broker.permission(conn, "cnn") == versions["cnn"]
            assert scrape_broker.adapter_grant(conn, "cnn", versions["cnn"]) == 300
            assert seibro_review.storage_permission(conn) == versions["seibro"]
            assert seibro_review.browser_permission(conn) == versions["seibro"]
            assert daily_adapter_grant(conn, versions["seibro"]) is True
            stamp = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            snapshot = OptionSnapshot(
                stamp,
                stamp,
                "a" * 64,
                (
                    {
                        "symbol": "BTC-FIXTURE-C",
                        "underlying": "BTCUSDT",
                        "side": "CALL",
                        "status": "TRADING",
                        "strike_price": "100",
                        "quote_asset": "USDT",
                        "expiry_at": (stamp + timedelta(days=3)).isoformat(),
                    },
                ),
            )
            assert store_snapshot(conn, snapshot, versions["binance_options"])

        with psycopg.connect(reader) as conn:
            series, version = authorized_market._read_authority(
                conn, series_id="NVDA_DAILY_OHLCV", private_use=True
            )
            assert series.source_id == "yfinance" and version == versions["yfinance"]
            assert (
                _manual_permission(conn, "ECONOMIC_FORECAST")
                == versions["manual:ECONOMIC_FORECAST"]
            )
            cutoff = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            assert (
                query_snapshot(
                    conn,
                    cutoff,
                    private_use=True,
                    underlying=None,
                    offset=0,
                    limit=10,
                )[0]
                is not None
            )
            assert conn.execute(
                "SELECT evidence_present FROM ops.seibro_adapter_grants WHERE source_id='seibro'"
            ).fetchone() == (True,)

        def source_field(source, expression, value=None):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                if value is None:
                    conn.execute(
                        f"UPDATE catalog.source_registry SET {expression} WHERE source_id=%s",
                        (source,),
                    )
                else:
                    conn.execute(
                        f"UPDATE catalog.source_registry SET {expression}=%s WHERE source_id=%s",
                        (value, source),
                    )

        def restore_source(source):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE catalog.source_registry SET "
                    "verified_at=clock_timestamp(),evidence_ref=%s WHERE source_id=%s",
                    (evidence[source], source),
                )

        for malformed in ("future", "blank"):
            if malformed == "future":
                source_field("yfinance", "verified_at=clock_timestamp()+interval '1 day'")
            else:
                source_field("yfinance", "evidence_ref", "\t\n")
            with psycopg.connect(runtime) as conn:
                with pytest.raises(PermissionDenied):
                    gate(conn, "NVDA_DAILY_OHLCV", "storage")
            with psycopg.connect(reader) as conn:
                with pytest.raises(PermissionDenied):
                    authorized_market._read_authority(
                        conn, series_id="NVDA_DAILY_OHLCV", private_use=True
                    )
            restore_source("yfinance")

            if malformed == "future":
                source_field("cnn", "verified_at=clock_timestamp()+interval '1 day'")
            else:
                source_field("cnn", "evidence_ref", "\t\n")
            with psycopg.connect(runtime) as conn, pytest.raises(PermissionDenied):
                scrape_broker.permission(conn, "cnn")
            restore_source("cnn")

            if malformed == "future":
                source_field("seibro", "verified_at=clock_timestamp()+interval '1 day'")
            else:
                source_field("seibro", "evidence_ref", "\t\n")
            with psycopg.connect(runtime) as conn:
                with pytest.raises(PermissionDenied):
                    seibro_review.storage_permission(conn)
                with pytest.raises(PermissionDenied):
                    seibro_review.browser_permission(conn)
            restore_source("seibro")

            manual_source = "manual:ECONOMIC_FORECAST"
            if malformed == "future":
                source_field(manual_source, "verified_at=clock_timestamp()+interval '1 day'")
            else:
                source_field(manual_source, "evidence_ref", "\t\n")
            with psycopg.connect(reader) as conn, pytest.raises(PermissionDenied):
                _manual_permission(conn, "ECONOMIC_FORECAST")
            restore_source(manual_source)

            if malformed == "future":
                source_field("binance_options", "verified_at=clock_timestamp()+interval '1 day'")
            else:
                source_field("binance_options", "evidence_ref", "\t\n")
            with psycopg.connect(reader) as conn:
                cutoff = conn.execute("SELECT clock_timestamp()").fetchone()[0]
                assert query_snapshot(
                    conn,
                    cutoff,
                    private_use=True,
                    underlying=None,
                    offset=0,
                    limit=10,
                ) == (None, [], 0)
            with psycopg.connect(runtime) as conn, pytest.raises(PermissionDenied):
                store_snapshot(conn, snapshot, versions["binance_options"])
            restore_source("binance_options")

        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "UPDATE ops.scrape_adapter_grants SET evidence_ref=%s WHERE source_id='cnn'",
                ("\t",),
            )
            conn.execute(
                "UPDATE ops.seibro_adapter_grants SET evidence_ref=%s WHERE source_id='seibro'",
                ("\t",),
            )
            assert conn.execute(
                "SELECT evidence_present FROM ops.seibro_adapter_grants WHERE source_id='seibro'"
            ).fetchone() == (False,)

        with psycopg.connect(runtime) as conn:
            with pytest.raises(PermissionDenied):
                scrape_broker.adapter_grant(conn, "cnn", versions["cnn"])
            with pytest.raises(PermissionDenied):
                daily_adapter_grant(conn, versions["seibro"])

        with psycopg.connect(reader) as conn:
            assert conn.execute(
                "SELECT evidence_present FROM ops.seibro_adapter_grants WHERE source_id='seibro'"
            ).fetchone() == (False,)
        with psycopg.connect(reader) as conn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(
                    "SELECT evidence_ref FROM ops.seibro_adapter_grants WHERE source_id='seibro'"
                ).fetchone()

        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "UPDATE ops.scrape_adapter_grants SET evidence_ref=%s WHERE source_id='cnn'",
                ("restored CNN adapter evidence",),
            )
            conn.execute(
                "UPDATE ops.seibro_adapter_grants SET evidence_ref=%s WHERE source_id='seibro'",
                ("restored SEIBro adapter evidence",),
            )
            assert conn.execute(
                "SELECT evidence_present FROM ops.seibro_adapter_grants WHERE source_id='seibro'"
            ).fetchone() == (True,)
        with psycopg.connect(runtime) as conn:
            assert scrape_broker.adapter_grant(conn, "cnn", versions["cnn"]) == 300
            assert daily_adapter_grant(conn, versions["seibro"]) is True

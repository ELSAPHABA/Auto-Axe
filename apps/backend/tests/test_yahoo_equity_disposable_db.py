"""Disposable PostgreSQL equity volume E2E; real Yahoo WS is an explicit opt-in.

The ephemeral source grant is a *test fixture*, not proof of provider entitlement
or approval to enable Auto-Axe's production collector.
"""

import asyncio
import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from testcontainers.postgres import PostgresContainer

from autoaxe.application import equity_worker
from autoaxe.application.collection import FetchError
from autoaxe.application.market_worker import record_health
from autoaxe.domain.equity_samples import VOLUME_IDS
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import gate, set_permission

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.integration
def test_yahoo_equity_volume_disposable_db(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    live = os.environ.get("AUTOAXE_TEST_YAHOO_WS_LIVE") == "1"
    secret = secrets.token_urlsafe(24)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secret, dbname="postgres"
    ) as pg:
        address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **address, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, ROOT / "apps/backend/alembic.ini")
        runtime = psycopg.conninfo.make_conninfo(
            **address,
            dbname="autoaxe_market",
            user="autoaxe_market_runtime",
            password=passwords["autoaxe_market_runtime"],
        )
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "yfinance",
                approved=True,
                fetch=True,
                storage=True,
                redistribution=False,
                trading=False,
                evidence="isolated Yahoo WS technical fixture only; not a provider entitlement",
            )

        if not live:

            async def fixture(permit, receive):
                permit()
                stamp = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=1)
                millis = str(int(stamp.timestamp() * 1000))
                receive({"id": "NVDA", "time": millis, "day_volume": "100", "market_hours": 1})
                receive({"id": "NVDA", "time": millis, "day_volume": "125", "market_hours": 1})
                receive({"id": "QLD", "time": millis, "day_volume": "50", "market_hours": 1})
                await asyncio.sleep(3.1)

            monkeypatch.setattr(equity_worker, "listen_volume", fixture)

        assert asyncio.run(
            equity_worker.run_volume(runtime, enabled=True, duration=14 if live else 3)
        )
        with psycopg.connect(runtime) as conn:
            rows = conn.execute(
                "SELECT series_id,quality,value,source_event_at,received_at,metadata "
                "FROM market.observations WHERE series_id=ANY(%s) ORDER BY series_id,received_at",
                (list(VOLUME_IDS),),
            ).fetchall()
            assert rows, "no durable equity samples"
            per_symbol = {symbol: [] for symbol in ("NVDA", "QLD")}
            for sid, quality, value, source_at, received, metadata in rows:
                symbol = metadata["symbol"]
                per_symbol[symbol].append((quality, value))
                assert sid == "US_STOCK_DAILY_CUM_VOLUME_1S_" + symbol
                assert quality in {
                    "valid",
                    "stale",
                    "no_update",
                    "disconnected",
                    "no_data",
                    "unknown",
                }
                assert metadata["provider_1hz_guaranteed"] is False
                if source_at is not None:
                    assert source_at <= received
            assert all(
                any(value is not None for _, value in entries) for entries in per_symbol.values()
            )
            assert conn.execute(
                "SELECT count(*) FROM market.source_events WHERE series_id=ANY(%s)",
                (list(VOLUME_IDS),),
            ).fetchone()[0] == len(rows)
            print(
                "YAHOO_EQUITY_DISPOSABLE",
                "actual_ws" if live else "offline_fixture",
                "rows",
                len(rows),
                "per_symbol",
                {k: len(v) for k, v in per_symbol.items()},
                flush=True,
            )

        with psycopg.connect(runtime, autocommit=True) as conn:
            version = int(gate(conn, VOLUME_IDS[0], "fetch")["permission_version"])
            for sid in VOLUME_IDS:
                record_health(conn, sid, "healthy", "newer_fixture_state")
            conn.execute(
                """INSERT INTO ops.poll_circuits
                   (source_id,permission_version,blocked,retry_at,reason)
                   VALUES ('yfinance',%s,true,NULL,'existing_block')
                   ON CONFLICT(source_id) DO UPDATE SET
                   permission_version=EXCLUDED.permission_version,blocked=EXCLUDED.blocked,
                   retry_at=EXCLUDED.retry_at,reason=EXCLUDED.reason""",
                (version,),
            )
            equity_worker._provider_error(conn, VOLUME_IDS, version, FetchError(429, "60"))
            assert conn.execute(
                "SELECT permission_version,blocked,retry_at,reason FROM ops.poll_circuits "
                "WHERE source_id='yfinance'"
            ).fetchone() == (version, True, None, "existing_block")
            assert conn.execute(
                "SELECT series_id,status,reason FROM ops.collector_health "
                "WHERE series_id=ANY(%s) ORDER BY series_id",
                (list(VOLUME_IDS),),
            ).fetchall() == sorted((sid, "healthy", "newer_fixture_state") for sid in VOLUME_IDS)

        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "yfinance",
                approved=True,
                fetch=True,
                storage=True,
                redistribution=False,
                trading=False,
                evidence="rotated isolated Yahoo fixture; still no provider entitlement",
            )

        with psycopg.connect(runtime, autocommit=True) as conn:
            assert not equity_worker._health_if_current(
                conn,
                VOLUME_IDS,
                version,
                "blocked",
                "stale_worker_must_not_overwrite",
            )
            assert conn.execute(
                "SELECT series_id,status,reason FROM ops.collector_health "
                "WHERE series_id=ANY(%s) ORDER BY series_id",
                (list(VOLUME_IDS),),
            ).fetchall() == sorted((sid, "healthy", "newer_fixture_state") for sid in VOLUME_IDS)
            print("YAHOO_EQUITY_CURRENT_GRANT_HEALTH_FENCE_PASS", flush=True)

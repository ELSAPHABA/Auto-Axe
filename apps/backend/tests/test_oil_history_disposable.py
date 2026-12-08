"""Disposable PostgreSQL oil fallback; live Chart opt-in, no live WS connections."""

import asyncio
import os
import secrets
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.equity_http import ApprovedHTTP
from autoaxe.adapters.oil_http import HISTORY, fetch_history, normalize_chart
from autoaxe.adapters.oil_ws import OIL, StreamFailure, primary_candidate
from autoaxe.application.collection import FetchError
from autoaxe.application.market_worker import record_health
from autoaxe.application.oil_fallback import run_oil
from autoaxe.domain.oil_calendar import NY, market_open
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, gate, ingest, set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
EVIDENCE = "disposable oil history test only"


@pytest.mark.integration
def test_oil_history_disposable(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    live = os.getenv("AUTOAXE_TEST_OIL_HISTORY_LIVE") == "1"
    if live:
        assert not market_open(datetime.now(UTC)), "closed-session live opt-in only"
    else:
        monkeypatch.setattr("autoaxe.application.oil_fallback.market_open", lambda now: False)
    secret = secrets.token_urlsafe(24)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secret, dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, ROOT / "apps/backend/alembic.ini")

        def dsn(db, role):
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=role, password=passwords[role]
            )

        market = dsn("autoaxe_market", "autoaxe_market_runtime")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            for source in ("binance_futures", "yfinance"):
                set_permission(
                    conn,
                    source,
                    approved=True,
                    fetch=True,
                    storage=True,
                    trading=False,
                    redistribution=False,
                    evidence=EVIDENCE,
                )

        contract = ApprovedHTTP(
            EVIDENCE, datetime.now(UTC) + timedelta(hours=1), "oil_chart_unadjusted", {}
        )
        calls = []
        items = {}
        # CI uses the most recent past Friday, regardless of runtime date.
        # A synthetic calendar does not assert real provider session status.
        day = datetime.now(NY).date() - timedelta(days=1)
        day -= timedelta(days=(day.weekday() - 4) % 7)
        bar_stamp = int(datetime.combine(day, time(0), NY).timestamp())
        quote_stamp = int(datetime.combine(day, time(16, 59, 58), NY).timestamp())
        if not live:
            monkeypatch.setattr("autoaxe.adapters.oil_http.completed_day", lambda now: day)
            monkeypatch.setattr("autoaxe.adapters.oil_http.bar_day_limit", lambda now: day)
            monkeypatch.setattr("autoaxe.adapters.oil_http.market_open", lambda now: False)
            monkeypatch.setattr("autoaxe.adapters.oil_http.normal_day", lambda day: True)
            monkeypatch.setattr("autoaxe.application.oil_fallback.completed_day", lambda now: day)

        def history(oil, permit, approved):
            calls.append(oil)
            permit()
            if live:
                item = fetch_history(oil, permit, approved)
            else:
                now = datetime.now(UTC)
                payload = {
                    "chart": {
                        "error": None,
                        "result": [
                            {
                                "meta": {
                                    "symbol": OIL[oil][2],
                                    "currency": "USD",
                                    "instrumentType": "FUTURE",
                                    "exchangeName": "NYM",
                                    "exchangeTimezoneName": "America/New_York",
                                    "dataGranularity": "1d",
                                    "regularMarketTime": quote_stamp,
                                    "regularMarketPrice": "83.15" if oil == "WTI" else "91.63",
                                },
                                "timestamp": [bar_stamp],
                                "indicators": {
                                    "quote": [{"close": ["83.15" if oil == "WTI" else "91.63"]}]
                                },
                            }
                        ],
                    }
                }
                item = normalize_chart(oil, payload, now)
            items[oil] = item
            return item

        async def disconnected(oil, permit):
            permit()
            raise StreamFailure("injected primary disconnect; no Binance network")
            yield  # pragma: no cover

        kwargs = dict(
            primary=disconnected,
            yahoo_evidence=EVIDENCE,
            calendar_enabled=True,
            history_contract=contract,
            history_fetch=history,
        )

        def run(oil, **overrides):
            with psycopg.connect(market, autocommit=True) as conn:
                return asyncio.run(run_oil(conn, oil, **{**kwargs, **overrides}))

        def reset_slots(*ids):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.poll_slots SET last_enqueued_at=clock_timestamp()"
                    "-interval '301 seconds' WHERE series_id=ANY(%s)",
                    (list(ids),),
                )

        for oil in OIL:
            assert run(oil) == "fallback_history_received"
            assert run(oil) == "not_due"
            reset_slots(OIL[oil][1])
            assert run(oil) == "fallback_history_cached"
        assert calls == list(OIL)
        with psycopg.connect(market) as conn:
            rows = conn.execute(
                "SELECT series_id,value,source_event_at,quality,metadata FROM market.observations"
            ).fetchall()
            assert len(rows) == 2
            for oil, sid in HISTORY.items():
                item = items[oil]
                _, value, at, quality, meta = next(row for row in rows if row[0] == sid)
                assert value == Decimal(item.value) and at == item.source_event_at
                assert quality == "stale" and meta["contract_month_verified"] is False
                with pytest.raises(PermissionDenied):
                    gate(conn, sid, "trading")
                print("OIL_HISTORY", "LIVE" if live else "FIXTURE", oil, value, at, flush=True)
            assert conn.execute(
                "SELECT count(*) FROM ops.poll_slots WHERE series_id=ANY(%s)",
                ([row[3] for row in OIL.values()],),
            ).fetchone() == (0,)

        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|oil-history-disposable"
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (owner,),
            )
        with psycopg.connect(app) as conn:
            session, _ = create_session(conn, owner, issuer, datetime.now(UTC) + timedelta(hours=1))
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        with TestClient(create_app(), base_url="https://testserver") as api:
            path = "/api/v1/dashboard/authorized/snapshot"
            assert api.get(path).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", session)
            response = api.get(path)
            assert response.status_code == 200
            for oil, sid in HISTORY.items():
                key = OIL[oil][1].removesuffix("_SNAPSHOT")
                assert response.json()["meta"]["oil_selected"][key] == sid
                detail = api.get("/api/v1/dashboard/authorized/market/" + sid)
                assert detail.status_code == 200
                assert detail.json()["meta"]["unit"] == "USD/bbl"
                assert detail.json()["data"][0]["quality"] == "stale"

            # A pre-retirement selection and stored quote must remain readable
            # as history, but must not become the active Yahoo oil source.
            legacy = OIL["WTI"][3]
            with psycopg.connect(market) as conn:
                ingest(conn, replace(items["WTI"], series_id=legacy, key="legacy-fixture"))
                record_health(conn, legacy, "healthy", "legacy fixture")
                conn.execute(
                    "INSERT INTO market.source_selections(indicator_id,series_id,reason) "
                    "VALUES (%s,%s,%s)",
                    ("WTI_BINANCE_PERP", legacy, "legacy fixture"),
                )
            response = api.get(path)
            assert response.status_code == 200
            assert response.json()["meta"]["oil_selected"]["WTI_BINANCE_PERP"] is None
            detail = api.get("/api/v1/dashboard/authorized/market/" + legacy)
            assert detail.status_code == 200
            assert detail.json()["data"][0]["value"] == items["WTI"].value

            async def recovered(oil, permit):
                permit()
                now = datetime.now(UTC)
                symbol = OIL[oil][0]
                yield primary_candidate(
                    oil,
                    {
                        "stream": symbol.lower() + "@aggTrade",
                        "data": {
                            "s": symbol,
                            "e": "aggTrade",
                            "a": 1,
                            "p": "80",
                            "q": "1",
                            "T": int(now.timestamp() * 1000),
                        },
                    },
                    now,
                )

            reset_slots(OIL["WTI"][1])
            assert run("WTI", primary=recovered) == "primary_received"
            assert api.get(path).json()["meta"]["oil_selected"]["WTI_BINANCE_PERP"] == OIL["WTI"][1]

            # A real DB circuit from a synthetic 429 must fence both symbols.
            def limited(oil, permit, approved):
                permit()
                raise FetchError(429, "600")

            # Force open-session Chart-only branch; no Yahoo WS exists.
            monkeypatch.setattr("autoaxe.application.oil_fallback.market_open", lambda now: True)

            reset_slots(OIL["WTI"][1], OIL["BRENT"][1], *HISTORY.values())
            assert run("WTI", history_fetch=limited) == "fallback_http_error"
            assert run("BRENT", history_fetch=limited) == "permission_changed"
        print("OIL_HISTORY_DB_API_PASS", flush=True)

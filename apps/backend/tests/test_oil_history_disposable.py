"""Disposable PostgreSQL oil fallback; live Chart opt-in, no live WS connections."""

import asyncio
import os
import secrets
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from r15_selection_browser import selection_browser
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.adapters.equity_http import ApprovedHTTP
from autoaxe.adapters.oil_http import HISTORY, fetch_history, normalize_chart
from autoaxe.adapters.oil_ws import OIL, StreamFailure, primary_candidate
from autoaxe.adapters.providers import binance_trade
from autoaxe.application.collection import FetchError
from autoaxe.application.market_worker import record_health
from autoaxe.application.oil_fallback import run_oil
from autoaxe.domain.catalog import catalog
from autoaxe.domain.oil_calendar import NY, market_open
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, gate, ingest, set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
EVIDENCE = "disposable oil history test only"


@pytest.mark.integration
def test_oil_history_disposable(monkeypatch, tmp_path):
    live = os.getenv("AUTOAXE_TEST_OIL_HISTORY_LIVE") == "1"
    browser_enabled = os.getenv("AUTOAXE_R15_OIL_BROWSER") == "1"
    assert not (live and browser_enabled), "browser acceptance is fixture-only"
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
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
        other = issuer + "|oil-history-other"
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            session, _ = create_session(conn, owner, issuer, datetime.now(UTC) + timedelta(hours=1))
            other_session, _ = create_session(
                conn, other, issuer, datetime.now(UTC) + timedelta(hours=1)
            )
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        with TestClient(create_app(), base_url="https://testserver") as api, ExitStack() as stack:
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

            check = (
                stack.enter_context(selection_browser(monkeypatch, tmp_path, session))
                if browser_enabled
                else lambda *args, **kwargs: None
            )

            def card(oil, series, value, quality=None, title=None):
                return {
                    "id": OIL[oil][1].removesuffix("_SNAPSHOT"),
                    "series": series,
                    "value": value,
                    "unit": catalog()[series].unit if series else None,
                    "quality": quality,
                    "title": title,
                }

            check(
                "FALLBACK",
                [
                    card(
                        oil,
                        sid,
                        items[oil].value,
                        "stale",
                        f"{'WTI' if oil == 'WTI' else 'Brent'} (Yahoo 선물 History fallback)",
                    )
                    for oil, sid in HISTORY.items()
                ],
            )

            # Historic rows and raw trades must not substitute for a selected
            # primary snapshot or a permitted HTTP-only fallback.
            baseline = read_snapshot(session, "oil-fixture", touch=False)
            cutoff = baseline.snapshot.meta.as_of
            history_path = "/api/v1/dashboard/authorized/market/"
            historic = {}
            with psycopg.connect(market) as conn:
                stamp = min(
                    datetime.now(UTC), conn.execute("SELECT clock_timestamp()").fetchone()[0]
                )
                for index, (oil, (symbol, snapshot_id, _, legacy)) in enumerate(OIL.items()):
                    raw_id = snapshot_id.removesuffix("_SNAPSHOT")
                    # Real original-trade normalizer; historical WS rows model
                    # pre-retirement storage, never a current Yahoo WS fetch.
                    raw = binance_trade(
                        {
                            "s": symbol,
                            "e": "aggTrade",
                            "a": 100 + index,
                            "p": str(70 + index),
                            "q": "2",
                            "T": int(stamp.timestamp() * 1000),
                        },
                        stamp,
                        spot=False,
                    )
                    assert raw.series_id == raw_id
                    old = replace(items[oil], series_id=legacy, key="legacy-fixture")
                    for item in (raw, old):
                        assert ingest(conn, item)[1:] == (1, True)
                        historic[item.series_id] = item
                    record_health(conn, legacy, "healthy", "legacy fixture")
                    conn.execute(
                        "INSERT INTO market.source_selections(indicator_id,series_id,reason) "
                        "VALUES (%s,%s,%s)",
                        (raw_id, legacy, "legacy fixture"),
                    )
            after_legacy = read_snapshot(session, "oil-fixture", touch=False, previous=baseline)
            assert after_legacy.replay == tuple((sid, 1) for sid in sorted(historic))
            assert len(changes(baseline, after_legacy)) == 4
            assert all(
                e.startswith("event: market.invalidate") for e in changes(baseline, after_legacy)
            )
            assert after_legacy.snapshot.meta.oil_selected == dict.fromkeys(
                row[1].removesuffix("_SNAPSHOT") for row in OIL.values()
            )
            check(
                "LEGACY_FENCED",
                [card(oil, None, None) for oil in OIL],
                invalidations=sorted(historic),
            )
            for series_id, item in historic.items():
                detail = api.get(history_path + series_id)
                assert detail.status_code == 200, series_id
                assert detail.json()["meta"]["unit"] == catalog()[series_id].unit
                assert detail.json()["data"][0]["value"] == item.value
                before = api.get(history_path + series_id, params={"as_of": cutoff.isoformat()})
                assert before.status_code == 200 and before.json()["data"] == []

            # Populated non-owner access remains denied for each oil source.
            api.cookies.set("__Host-autoaxe-sid", other_session)
            denied = api.get(path)
            assert denied.status_code == 200 and denied.json()["data"] == []
            assert denied.json()["meta"]["oil_selected"] == {}
            for series_id in (*historic, *HISTORY.values()):
                assert api.get(history_path + series_id).status_code == 403, series_id
            api.cookies.set("__Host-autoaxe-sid", session)

            async def recovered(oil, permit):
                permit()
                # Synthetic receipt must not be ahead of the disposable DB
                # cutoff, even when the Windows host clock is slightly ahead.
                with psycopg.connect(market) as clock:
                    db_now = clock.execute("SELECT clock_timestamp()").fetchone()[0]
                host_now = datetime.now(UTC)
                print(
                    "OIL_FIXTURE_CLOCK host_minus_db_s",
                    (host_now - db_now).total_seconds(),
                    flush=True,
                )
                now = min(host_now, db_now)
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

            current = after_legacy
            for oil, (_, snapshot_id, _, _) in OIL.items():
                reset_slots(snapshot_id)
                assert run(oil, primary=recovered) == "primary_received"
                restored = read_snapshot(session, "oil-fixture", touch=False, previous=current)
                assert restored.replay == ((snapshot_id, 1),)
                assert (
                    restored.snapshot.meta.oil_selected[snapshot_id.removesuffix("_SNAPSHOT")]
                    == snapshot_id
                ), next(p for p in restored.snapshot.data if p.series_id == snapshot_id)
                assert changes(current, restored)[0].startswith("event: market.invalidate")
                check(
                    "RECOVERED_" + oil,
                    [
                        card(
                            oil,
                            snapshot_id,
                            "80",
                            "valid",
                            f"{'WTI' if oil == 'WTI' else 'Brent'} (Binance WS)",
                        )
                    ],
                    invalidations=[snapshot_id],
                )
                detail = api.get(history_path + snapshot_id)
                assert detail.status_code == 200
                assert detail.json()["data"][0]["value"] == "80"
                assert detail.json()["meta"]["unit"] == catalog()[snapshot_id].unit
                # The snapshot worker must not append to the raw trade series.
                raw_id = snapshot_id.removesuffix("_SNAPSHOT")
                assert restored.snapshot.meta.versions[raw_id] == 1
                assert (
                    api.get(history_path + raw_id).json()["data"][0]["value"]
                    == historic[raw_id].value
                )
                current = restored

            # A real DB circuit from a synthetic 429 must fence both symbols.
            def limited(oil, permit, approved):
                permit()
                raise FetchError(429, "600")

            # Force open-session Chart-only branch; no Yahoo WS exists.
            monkeypatch.setattr("autoaxe.application.oil_fallback.market_open", lambda now: True)

            reset_slots(OIL["WTI"][1], OIL["BRENT"][1], *HISTORY.values())
            assert run("WTI", history_fetch=limited) == "fallback_http_error"
            assert run("BRENT", history_fetch=limited) == "permission_changed"
            before_revoke = read_snapshot(session, "oil-fixture", touch=False)
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    "yfinance",
                    approved=False,
                    fetch=False,
                    storage=False,
                    trading=False,
                    redistribution=False,
                    evidence=EVIDENCE,
                )
            revoked = read_snapshot(session, "oil-fixture", touch=False, previous=before_revoke)
            assert "authorization_changed" in changes(before_revoke, revoked)[0]
            for series_id in (*HISTORY.values(), *(row[3] for row in OIL.values())):
                assert series_id not in revoked.snapshot.meta.versions
                assert api.get(history_path + series_id).status_code == 403
            assert all(
                sid not in HISTORY.values() for sid in revoked.snapshot.meta.oil_selected.values()
            )
            check(
                "YAHOO_REVOKED",
                [card(oil, None, None) for oil in OIL],
                resync="authorization_changed",
            )
        print("OIL_HISTORY_DB_API_PASS", flush=True)

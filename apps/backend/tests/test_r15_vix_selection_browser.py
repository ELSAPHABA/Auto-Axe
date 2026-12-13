"""Fixture-only VIX legacy/WS/History selection and TTL over real HTTPS/SSE."""

import asyncio
import base64
import importlib
import json
import os
import secrets
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from r15_selection_browser import selection_browser
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.adapters.providers import normalize_yahoo
from autoaxe.adapters.vix_http import SID as HISTORY_SID
from autoaxe.adapters.vix_http import normalize_chart
from autoaxe.adapters.vix_ws import SID, decode_frame
from autoaxe.application.vix_refresh import refresh_vix
from autoaxe.domain.market import Quality
from autoaxe.domain.vix_calendar import NY, close_at, last_completed_day
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, gate, ingest, set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
EVIDENCE = "R15 VIX synthetic fixture only"
SERIES = ("VIX", SID, HISTORY_SID)


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_R15_VIX_BROWSER") != "1", reason="explicit fixture browser opt-in"
)
def test_vix_selection_browser(monkeypatch, tmp_path):
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **address, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, ROOT / "apps/backend/alembic.ini")

        def dsn(db, suffix):
            role = db + "_" + suffix
            return psycopg.conninfo.make_conninfo(
                **address, dbname=db, user=role, password=passwords[role]
            )

        market, reader = dsn("autoaxe_market", "runtime"), dsn("autoaxe_market", "read")
        app = dsn("autoaxe_app", "runtime")
        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|vix-fixture-owner", issuer + "|vix-fixture-other"

        def grant(approved):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    "yfinance",
                    approved=approved,
                    fetch=approved,
                    storage=approved,
                    trading=False,
                    redistribution=False,
                    evidence=EVIDENCE,
                )

        def now():
            with psycopg.connect(market) as conn:
                db_now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            return min(db_now, datetime.now(UTC))

        def reset_slot():
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.poll_slots SET last_enqueued_at=clock_timestamp()"
                    "-interval '61 seconds' WHERE series_id=%s",
                    (SID,),
                )

        grant(True)
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            expiry = now() + timedelta(hours=1)
            session, _ = create_session(conn, owner, issuer, expiry)
            other_session, _ = create_session(conn, other, issuer, expiry)
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)

        # Explicit simulated completed session, far enough before the real DB
        # cutoff for deterministic stale/selection tests on any reviewed day.
        day = last_completed_day(now() - timedelta(hours=2))
        close = close_at(day).astimezone(UTC)
        bar = datetime.combine(day, time(0), NY)
        monkeypatch.setattr("autoaxe.application.vix_refresh.last_completed_day", lambda _: day)
        history_calls = 0
        socket_calls = 0

        def history(permit):
            nonlocal history_calls
            permit()
            history_calls += 1
            item = normalize_chart(
                {
                    "chart": {
                        "error": None,
                        "result": [
                            {
                                "meta": {
                                    "symbol": "^VIX",
                                    "instrumentType": "INDEX",
                                    "exchangeTimezoneName": "America/New_York",
                                    "dataGranularity": "1d",
                                    "regularMarketTime": int(close.timestamp()),
                                    "regularMarketPrice": "21.5",
                                },
                                "timestamp": [int(bar.timestamp())],
                                "indicators": {"quote": [{"close": ["21.5"]}]},
                            }
                        ],
                    }
                },
                close + timedelta(minutes=5),
            )
            assert item.quality == Quality.STALE and item.metadata["price_type"] == "last_close"
            assert (
                item.metadata["live_verified"]
                is item.metadata["automated_trading_allowed"]
                is False
            )
            return item

        async def forbidden_stream(permit):
            pytest.fail("closed session must not start a socket")
            yield  # pragma: no cover

        def forbidden_history(permit):
            pytest.fail("unexpected History transport")

        protobuf = importlib.import_module("yfinance.pricing_pb2")

        def stream(price, stamp=None):
            async def fixture(permit):
                nonlocal socket_calls
                permit()
                socket_calls += 1
                received = now()
                event = stamp or received
                message = protobuf.PricingData(
                    id="^VIX", time=int(event.timestamp() * 1000), price=price
                )
                wire = json.dumps(
                    {"message": base64.b64encode(message.SerializeToString()).decode()}
                )
                item = decode_frame(wire, received)
                assert item is not None
                assert item.metadata["live_verified"] is item.metadata["session_verified"] is False
                # Exact repeat of a real-shaped protobuf must deduplicate.
                yield item
                yield item

            return fixture

        def run(state, socket, fetch):
            return asyncio.run(
                refresh_vix(
                    market,
                    enabled=True,
                    evidence_ref=EVIDENCE,
                    continuous_session=True,
                    session_state=lambda: state,
                    stream=socket,
                    history=fetch,
                )
            )

        def card(series, value, quality=None, note=None, status=None):
            return {
                "id": "VIX",
                "series": series,
                "value": value,
                "unit": "index_point",
                "quality": quality,
                "note": note,
                "status": status,
            }

        def snapshot(previous=None):
            return read_snapshot(session, "vix-fixture", touch=False, previous=previous)

        path = "/api/v1/dashboard/authorized/"
        with (
            TestClient(create_app(), base_url="https://testserver") as api,
            selection_browser(monkeypatch, tmp_path, session, label="VIX") as check,
        ):
            assert api.get(path + "snapshot").status_code == 401
            api.cookies.set("__Host-autoaxe-sid", session)
            check("EMPTY", [card(SID, None, status="저장 관측 · no_data")])
            empty = snapshot()
            assert all(empty.snapshot.meta.versions[sid] == 0 for sid in SERIES)
            legacy = normalize_yahoo(
                "VIX", symbol="^VIX", close="18.5", stamp=close - timedelta(hours=1), received=now()
            )
            with psycopg.connect(market) as conn:
                assert ingest(conn, legacy)[1:] == (1, True)
            check(
                "LEGACY", [card("VIX", "18.5", "stale", "Yahoo 기존 관측값")], invalidations=["VIX"]
            )
            initial = snapshot(empty)
            assert initial.replay == (("VIX", 1),)

            assert run("closed", forbidden_stream, history) == "history:last_close"
            check(
                "CLOSED_HISTORY",
                [card(HISTORY_SID, "21.5", "stale", "시장 휴장 · History Chart")],
                invalidations=[HISTORY_SID],
            )
            closed = snapshot(initial)
            assert closed.replay == ((HISTORY_SID, 1),)
            assert run("closed", forbidden_stream, history) == "session_closed:cached"
            assert history_calls == 1 and socket_calls == 0
            with psycopg.connect(market) as conn:
                assert conn.execute(
                    "SELECT count(*) FROM ops.poll_slots WHERE series_id=%s", (SID,)
                ).fetchone() == (0,)

            # Older delayed WS must not displace the newer completed close.
            assert (
                run("open", stream(20.5, close - timedelta(seconds=902)), forbidden_history)
                == "stale"
            )
            check(
                "OLDER_WS_FENCED",
                [card(HISTORY_SID, "21.5", "stale", "History Chart")],
                invalidations=[(SID, 1)],
            )
            older = snapshot(closed)
            assert older.replay == ((SID, 1),)
            reset_slot()
            delayed = now() - timedelta(seconds=902)
            assert delayed > close
            assert run("open", stream(22.5, delayed), forbidden_history) == "stale"
            check("DELAYED_WS", [card(SID, "22.5", "stale", "Yahoo WS")], invalidations=[(SID, 2)])
            delayed_state = snapshot(older)
            assert delayed_state.replay == ((SID, 2),)

            reset_slot()
            assert run("open", stream(24.5), forbidden_history) == "unknown"
            fresh = snapshot(delayed_state)
            assert fresh.replay == ((SID, 3),)
            check(
                "RECENT_UNKNOWN",
                [card(SID, "24.5", "unknown", "Yahoo WS")],
                invalidations=[(SID, 3)],
            )
            # Wait for actual SSE quality-only refresh, not a rewritten ledger.
            check("TTL_EXPIRED", [card(SID, "24.5", "stale", "Yahoo WS")], refresh=True)
            aged = snapshot(fresh)
            assert aged.replay == () and aged.snapshot.meta.versions == fresh.snapshot.meta.versions
            assert any(event.startswith("event: market.refresh") for event in changes(fresh, aged))
            assert history_calls == 1 and socket_calls == 3

            for series, value in (("VIX", "18.5"), (HISTORY_SID, "21.5"), (SID, "24.5")):
                detail = api.get(path + "market/" + series)
                assert detail.status_code == 200
                assert detail.json()["meta"]["source_id"] == "yfinance"
                assert detail.json()["meta"]["unit"] == "index_point"
                assert detail.json()["data"][0]["value"] == value
                assert detail.json()["data"][0]["quality"] == "stale"
                before = api.get(
                    path + "market/" + series,
                    params={"as_of": empty.snapshot.meta.as_of.isoformat()},
                )
                assert before.status_code == 200 and before.json()["data"] == []
            pit = api.get(
                path + "market/" + SID,
                params={"as_of": delayed_state.snapshot.meta.as_of.isoformat()},
            )
            assert pit.status_code == 200
            assert [p["value"] for p in pit.json()["data"]] == ["22.5", "20.5"]
            with psycopg.connect(market) as conn:
                assert conn.execute(
                    "SELECT quality FROM market.observations WHERE series_id=%s AND value=24.5",
                    (SID,),
                ).fetchall() == [("unknown",)]
                assert conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id=%s", (SID,)
                ).fetchone() == (3,)
                for series in SERIES:
                    for action in ("trading", "redistribution"):
                        with pytest.raises(PermissionDenied):
                            gate(conn, series, action)

            api.cookies.set("__Host-autoaxe-sid", other_session)
            denied = api.get(path + "snapshot")
            assert denied.status_code == 200 and denied.json()["data"] == []
            for series in SERIES:
                assert api.get(path + "market/" + series).status_code == 403
            api.cookies.set("__Host-autoaxe-sid", session)
            grant(False)
            check(
                "REVOKED",
                [card("VIX", None, status="수집 권한 미확인")],
                resync="authorization_changed",
            )
            revoked = snapshot(aged)
            assert "authorization_changed" in changes(aged, revoked)[0]
            for series in SERIES:
                assert series not in revoked.snapshot.meta.versions
                assert api.get(path + "market/" + series).status_code == 403
            with pytest.raises(PermissionDenied):
                run("closed", forbidden_stream, forbidden_history)
        print("R15_VIX_SELECTION_DB_API_BROWSER_PASS", flush=True)

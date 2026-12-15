"""R03: fixture HTTP + real disposable ledger + authenticated equity read."""

import asyncio
import os
import secrets
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from r15_selection_browser import selection_browser
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import equity_yahoo
from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.adapters.equity_http import ApprovedHTTP
from autoaxe.application import equity_worker
from autoaxe.domain import equity_price
from autoaxe.domain.equity_cache import expected_sessions
from autoaxe.domain.equity_calendar import ReviewedCalendar, YearSchedule, load_calendar
from autoaxe.domain.equity_finality import FinalBarReview, original_bar_sha256
from autoaxe.domain.equity_samples import fundamentals_candidate
from autoaxe.domain.market import Candidate, Quality
from autoaxe.domain.types import utc_string
from autoaxe.domain.volume import NEW_YORK, SYMBOLS
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, gate, ingest, set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
EVIDENCE = "R03 isolated HTTP and regular-price fixtures; no provider entitlement"


@pytest.mark.integration
def test_equity_daily_volume_and_regular_price_owner_e2e(monkeypatch, tmp_path):
    browser_enabled = os.getenv("AUTOAXE_R15_EQUITY_BROWSER") == "1"
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    monkeypatch.delenv("AUTOAXE_EQUITY_CALENDAR_MANIFEST", raising=False)
    monkeypatch.delenv("AUTOAXE_EQUITY_CALENDAR_SHA256", raising=False)
    # Keep real capture/ingestion time. Extend the fixture calendar only if
    # CI runs beyond the bundled reviewed years; never install this schedule.
    today = datetime.now(NEW_YORK).date()
    schedules = dict(load_calendar().schedules)
    for symbol in SYMBOLS:
        for year in range(today.year - 2, today.year + 1):
            schedules.setdefault(
                (symbol, year),
                YearSchedule(frozenset(), frozenset(), "fixture-calendar", today),
            )
    calendar = ReviewedCalendar(schedules)
    monkeypatch.setattr(equity_worker, "load_calendar", lambda **kw: calendar)
    monkeypatch.setattr(equity_price, "load_calendar", lambda **kw: calendar)
    days = {
        symbol: expected_sessions(symbol, datetime.now(UTC), calendar, {}) for symbol in SYMBOLS
    }
    assert all(len(rows) == 200 for rows in days.values())
    generation = "r03-fixture-adjustment"
    reviews = {}
    for symbol, sessions in days.items():
        first = 100 if symbol == "NVDA" else 50
        reviews[symbol] = {}
        for i, day in enumerate(sessions):
            x = first + i
            stamp = int(datetime.combine(day, time.min, NEW_YORK).timestamp())
            reviews[symbol][day.isoformat()] = FinalBarReview(
                "fixture final evidence",
                original_bar_sha256(
                    symbol,
                    generation,
                    stamp,
                    tuple(map(Decimal, (2 * x, 2 * (x + 1), 2 * (x - 1), 2 * x, 500 + i))),
                    Decimal(x),
                ),
                generation,
            )
    contract = ApprovedHTTP(
        EVIDENCE,
        datetime.now(UTC) + timedelta(hours=1),
        generation,
        {},
        reviews,
    )
    calls = []

    def respond(req):
        symbol = req.url.path.rsplit("/", 1)[-1]
        calls.append((req.url.path, symbol))
        if "/quoteSummary/" in req.url.path:
            assert symbol == "NVDA"
            return httpx.Response(
                200,
                json={
                    "quoteSummary": {
                        "error": None,
                        "result": [
                            {
                                "price": {"symbol": symbol, "currency": "USD"},
                                "summaryDetail": {"trailingPE": {"raw": 25}, "forwardPE": 20},
                                "defaultKeyStatistics": {"priceToBook": 5},
                                "financialData": {"returnOnEquity": 0.2},
                            }
                        ],
                    },
                },
            )
        assert "/v8/finance/chart/" in req.url.path and req.url.params["interval"] == "1d"
        first = 100 if symbol == "NVDA" else 50
        closes = [first + i for i in range(200)]
        return httpx.Response(
            200,
            json={
                "chart": {
                    "error": None,
                    "result": [
                        {
                            "meta": {
                                "symbol": symbol,
                                "currency": "USD",
                                "exchangeTimezoneName": "America/New_York",
                                "dataGranularity": "1d",
                            },
                            "timestamp": [
                                int(datetime.combine(day, time.min, NEW_YORK).timestamp())
                                for day in days[symbol]
                            ],
                            "indicators": {
                                "quote": [
                                    {
                                        "open": [2 * x for x in closes],
                                        "close": [2 * x for x in closes],
                                        "high": [2 * (x + 1) for x in closes],
                                        "low": [2 * (x - 1) for x in closes],
                                        "volume": [500 + i for i in range(200)],
                                    }
                                ],
                                "adjclose": [{"adjclose": closes}],
                            },
                        }
                    ],
                },
            },
        )

    async def volume_fixture(permit, receive):
        permit()
        stamp = str(int((datetime.now(UTC) - timedelta(seconds=1)).timestamp() * 1000))
        for symbol, volume in (("NVDA", "125"), ("QLD", "50")):
            receive({"id": symbol, "time": stamp, "day_volume": volume, "market_hours": 1})
        await asyncio.sleep(3.2)

    monkeypatch.setattr(equity_worker, "listen_volume", volume_fixture)
    monkeypatch.setattr(equity_worker, "load_approved_http", lambda: contract)
    with httpx.Client(transport=httpx.MockTransport(respond), trust_env=False) as http:
        monkeypatch.setattr(
            equity_worker,
            "fetch_daily",
            lambda *a, **kw: equity_yahoo.fetch_daily(*a, **kw, client=http),
        )
        monkeypatch.setattr(
            equity_worker,
            "fetch_fundamentals",
            lambda *a, **kw: equity_yahoo.fetch_fundamentals(*a, **kw, client=http),
        )
        with PostgresContainer(
            IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
        ) as pg:
            address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
            admin = psycopg.conninfo.make_conninfo(
                **address, dbname="postgres", user=pg.username, password=pg.password
            )
            passwords = provision(admin, ROOT / "apps/backend/alembic.ini")

            def dsn(db, role):
                return psycopg.conninfo.make_conninfo(
                    **address, dbname=db, user=role, password=passwords[role]
                )

            writer = dsn("autoaxe_market", "autoaxe_market_runtime")
            reader = dsn("autoaxe_market", "autoaxe_market_read")
            app = dsn("autoaxe_app", "autoaxe_app_runtime")
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                for source in ("yfinance", "yfinance_equity_price"):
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

            quotes = {}

            def populate():
                assert equity_worker.run_daily(writer, enabled=True)
                assert len(calls) == 3
                assert equity_worker.run_daily(writer, enabled=True)
                assert len(calls) == 3, "warm cache must not call HTTP"
                assert asyncio.run(equity_worker.run_volume(writer, enabled=True, duration=3))
                with psycopg.connect(writer) as conn:
                    for symbol in SYMBOLS:
                        sid = symbol + "_REGULAR_PRICE"
                        with pytest.raises(PermissionDenied):
                            gate(conn, sid, "trading")
                        day = days[symbol][-1]
                        at = datetime.combine(day, time(11), NEW_YORK).astimezone(UTC)
                        now = min(
                            datetime.now(UTC),
                            conn.execute("SELECT clock_timestamp()").fetchone()[0],
                        )
                        for offset, price in ((0, "122"), (1, "123")):
                            stamp = at + timedelta(minutes=offset)
                            item = Candidate(
                                sid,
                                utc_string(stamp),
                                price,
                                stamp,
                                now,
                                now,
                                Quality.VALID,
                                {
                                    "venue": equity_price.VENUES[symbol],
                                    "currency": "USD",
                                    "price_basis": "unadjusted",
                                    "session_date": day.isoformat(),
                                    "calendar_version": calendar.year(symbol, day).version,
                                    "source_time_verified": True,
                                    "regular_session_verified": True,
                                    "halted": False,
                                    "invalidated": False,
                                    "provider_evidence": EVIDENCE,
                                },
                            )
                            assert ingest(conn, item)[1:] == (1, True)
                            quotes[symbol] = item

            issuer = "https://idp.example.test/realms/fixture"
            owner, other = issuer + "|r03-owner", issuer + "|r03-other"
            with psycopg.connect(admin, dbname="autoaxe_app") as conn:
                for subject in (owner, other):
                    conn.execute(
                        "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                        "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                        (subject,),
                    )
            with psycopg.connect(app) as conn:
                session, _ = create_session(
                    conn, owner, issuer, datetime.now(UTC) + timedelta(hours=1)
                )
                other_session, _ = create_session(
                    conn, other, issuer, datetime.now(UTC) + timedelta(hours=1)
                )
            monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
            monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
            monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
            prefix = "/api/v1/dashboard/authorized/market/"
            with (
                TestClient(create_app(), base_url="https://testserver") as api,
                ExitStack() as stack,
            ):
                assert api.get(prefix + "NVDA_DAILY_OHLCV").status_code == 401
                check = (
                    stack.enter_context(
                        selection_browser(
                            monkeypatch,
                            tmp_path,
                            session,
                            label="EQUITY",
                            script="r15-equity.mjs",
                            stage_timeout=100,
                        )
                    )
                    if browser_enabled
                    else lambda *a, **kw: None
                )
                ids = [
                    symbol + suffix
                    for symbol in SYMBOLS
                    for suffix in ("_DAILY_OHLCV", "_FUNDAMENTALS", "_REGULAR_PRICE")
                ]
                empty = read_snapshot(session, "equity-fixture", touch=False)
                assert all(empty.snapshot.meta.versions[sid] == 0 for sid in ids)
                check("EMPTY", [{"id": sid} for sid in ids])
                populate()
                populated = read_snapshot(session, "equity-fixture", touch=False, previous=empty)
                assert "replay_overflow" in changes(empty, populated)[0]
                check(
                    "POPULATED",
                    [{"id": sid, "version": populated.snapshot.meta.versions[sid]} for sid in ids],
                )
                api.cookies.set("__Host-autoaxe-sid", other_session)
                assert api.get(prefix + "NVDA_DAILY_OHLCV").status_code == 403
                assert api.get(prefix + "NVDA_REGULAR_PRICE").status_code == 403
                for sid in ids:
                    assert api.get(prefix + sid).status_code == 403
                assert not any(
                    p["series_id"].endswith("_REGULAR_PRICE")
                    for p in api.get("/api/v1/dashboard/authorized/snapshot").json()["data"]
                )
                api.cookies.set("__Host-autoaxe-sid", session)

                def read(sid, **params):
                    response = api.get(prefix + sid, params=params)
                    assert response.status_code == 200, response.text
                    return response.json()["data"]

                for symbol in SYMBOLS:
                    first = 100 if symbol == "NVDA" else 50
                    daily = read(symbol + "_DAILY_OHLCV", limit=200)
                    assert len(daily) == 200
                    assert [row["event_key"] for row in daily] == [
                        d.isoformat() for d in reversed(days[symbol])
                    ]
                    latest = daily[0]
                    bar = latest["bar"]
                    assert latest["source_event_at"] is None and latest["quality"] == "unknown"
                    assert bar["close"] == str(first + 199) and bar["high"] == str(first + 200)
                    assert bar["volume"] == "699"
                    for n in (5, 20, 60, 120, 200):
                        assert (
                            Decimal(bar["features"][f"SMA_{n}"])
                            == Decimal(2 * (first + 199) - n + 1) / 2
                        )
                    for n in (12, 26):
                        alpha = Decimal(2) / (n + 1)
                        expected = Decimal(first)
                        for x in range(first + 1, first + 200):
                            expected = alpha * x + (1 - alpha) * expected
                        assert Decimal(bar["features"][f"EMA_{n}"]) == expected
                    for n in (5, 10, 20):
                        assert bar["features"][f"HIGH_{n}D"] == str(first + 200)
                        assert bar["features"][f"LOW_{n}D"] == str(first + 199 - n)
                    assert read(symbol + "_DAILY_OHLCV", as_of="2024-01-01T00:00:00Z") == []
                    assert read(symbol + "_REGULAR_PRICE")[0]["value"] == "123"
                    assert [p["value"] for p in read(symbol + "_REGULAR_PRICE")] == ["123", "122"]
                    samples = read("US_STOCK_DAILY_CUM_VOLUME_1S_" + symbol)
                    assert len(samples) >= 2
                    assert all(
                        row["source_event_at"] == samples[0]["source_event_at"] for row in samples
                    )
                    assert len({row["received_at"] for row in samples}) == len(samples)
                    fundamental = read(symbol + "_FUNDAMENTALS")[0]["fundamentals"]
                    assert fundamental == (
                        {"per_ttm": "25", "per_forward": "20", "pbr": "5", "roe_ratio": "0.2"}
                        if symbol == "NVDA"
                        else dict.fromkeys(("per_ttm", "per_forward", "pbr", "roe_ratio"))
                    )
                for sid in ids:
                    assert read(sid, as_of=utc_string(empty.snapshot.meta.as_of)) == []
                with psycopg.connect(writer) as conn:
                    for sid in ids:
                        for action in ("trading", "redistribution"):
                            with pytest.raises(PermissionDenied):
                                gate(conn, sid, action)

                cutoff = read_snapshot(session, "equity-fixture", touch=False).snapshot.meta.as_of
                with psycopg.connect(writer) as conn:
                    now = min(
                        datetime.now(UTC), conn.execute("SELECT clock_timestamp()").fetchone()[0]
                    )
                    version = gate(conn, "NVDA_DAILY_OHLCV")["permission_version"]
                    for symbol in SYMBOLS:
                        latest = max(
                            equity_worker._local_bars(conn, symbol + "_DAILY_OHLCV", now, version),
                            key=lambda x: x.key,
                        )
                        assert ingest(
                            conn,
                            replace(
                                latest,
                                metadata={**latest.metadata, "invalidated": True},
                                available_at=now,
                            ),
                        )[1:] == (2, True)
                        quote = quotes[symbol]
                        assert ingest(
                            conn,
                            replace(
                                quote,
                                value=None,
                                quality=Quality.UNKNOWN,
                                received_at=now,
                                available_at=now,
                                metadata={**quote.metadata, "invalidated": True},
                            ),
                        )[1:] == (2, True)
                        revised = fundamentals_candidate(
                            symbol,
                            {
                                "trailingPE": "30",
                                "forwardPE": "22",
                                "priceToBook": "6",
                                "returnOnEquity": "0.25",
                            },
                            now,
                        )
                        assert ingest(conn, revised)[1:] == (1, True)
                changed = read_snapshot(session, "equity-fixture", touch=False, previous=populated)
                versions = [(sid, populated.snapshot.meta.versions[sid] + 1) for sid in ids]
                assert all(pair in changed.replay for pair in versions)
                check("REVISED", [{"id": sid} for sid in ids], invalidations=versions)
                invalid = read("NVDA_DAILY_OHLCV")[0]
                assert (
                    invalid["revision"] == 2 and invalid["bar"] is None and invalid["value"] is None
                )
                snapshot = api.get("/api/v1/dashboard/authorized/snapshot")
                assert snapshot.status_code == 200, snapshot.text
                current = next(
                    row for row in snapshot.json()["data"] if row["series_id"] == "NVDA_DAILY_OHLCV"
                )
                assert current["value"] is None and current["quality"] == "unknown"
                prior = read("NVDA_DAILY_OHLCV", as_of=utc_string(cutoff))[0]
                assert prior["revision"] == 1 and prior["bar"]["close"] == "299"
                for symbol in SYMBOLS:
                    assert read(symbol + "_DAILY_OHLCV")[0]["bar"] is None
                    assert (
                        read(symbol + "_DAILY_OHLCV", as_of=utc_string(cutoff))[0]["bar"]
                        is not None
                    )
                    assert read(symbol + "_REGULAR_PRICE")[0]["value"] is None
                    assert (
                        read(symbol + "_REGULAR_PRICE", as_of=utc_string(cutoff))[0]["value"]
                        == "123"
                    )
                    assert read(symbol + "_FUNDAMENTALS")[0]["fundamentals"]["per_ttm"] == (
                        "30" if symbol == "NVDA" else None
                    )
                    assert read(symbol + "_FUNDAMENTALS", as_of=utc_string(cutoff))[0][
                        "fundamentals"
                    ]["per_ttm"] == ("25" if symbol == "NVDA" else None)
                # Rotating the private quote grant cannot expose older versions.
                with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                    set_permission(
                        conn,
                        "yfinance_equity_price",
                        approved=True,
                        fetch=True,
                        storage=True,
                        trading=False,
                        redistribution=False,
                        evidence=EVIDENCE,
                    )
                for symbol in SYMBOLS:
                    sid = symbol + "_REGULAR_PRICE"
                    assert read(sid) == []
                    response = api.get("/api/v1/dashboard/authorized/snapshot")
                    assert response.status_code == 200
                    point = next(p for p in response.json()["data"] if p["series_id"] == sid)
                    assert point["value"] is None and point["quality"] == "no_data"
                check(
                    "PRICE_GRANT_ROTATED",
                    [{"id": s + "_REGULAR_PRICE"} for s in SYMBOLS],
                    resync="authorization_changed",
                )
                with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                    for source in ("yfinance", "yfinance_equity_price"):
                        set_permission(
                            conn,
                            source,
                            approved=False,
                            fetch=False,
                            storage=False,
                            evidence=EVIDENCE,
                        )
                check("REVOKED", [{"id": sid} for sid in ids], resync="authorization_changed")
                for sid in ids:
                    assert api.get(prefix + sid).status_code == 403
            print(
                "R03_EQUITY_FIXTURE_E2E 400 bars; 3 HTTP fixtures; cache zero-fetch; owner API",
                flush=True,
            )

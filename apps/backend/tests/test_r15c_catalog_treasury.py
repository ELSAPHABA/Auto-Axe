"""R15-C: all-series authorization and real worker/HTTP-parser fixture integration."""

import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import equity_http
from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.domain.catalog import YAHOO, catalog
from autoaxe.domain.indicator_registry import all_indicators
from autoaxe.domain.market import (
    YAHOO_NQ_ID,
    YAHOO_TREASURY_BAR_IDS,
    Candidate,
    yahoo_treasury_display_quality,
)
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.market_poll_cli import poll_once
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, gate, ingest, set_permission
from autoaxe.infrastructure.sessions import create_session

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
ROOT = Path(__file__).resolve().parents[3]


def test_catalog_all_pages_and_treasury_quality_boundaries():
    client = TestClient(create_app())
    expected = {row.id: row for row in all_indicators()}
    seen = {}
    cursor = None
    while True:
        params = {"limit": 17}
        if cursor:
            params["cursor"] = cursor
        response = client.get("/api/v1/dashboard/indicators", params=params)
        assert response.status_code == 200
        payload = response.json()
        for row in payload["data"]:
            sid = row["indicator_id"]
            assert sid not in seen
            seen[sid] = row
            assert row["source_id"] == expected[sid].source_id
            if sid != "FIXTURE_PRICE":
                assert row["value"] is None and row["quality"] == "permission_required"
        cursor = payload["meta"]["next_cursor"]
        if not cursor:
            break
    assert seen.keys() == expected.keys()
    for category in {row.category for row in expected.values()}:
        response = client.get(
            "/api/v1/dashboard/indicators", params={"category": category, "limit": 100}
        )
        assert response.status_code == 200
        assert {r["indicator_id"] for r in response.json()["data"]} == {
            r.id for r in expected.values() if r.category == category
        }
    now = datetime.now(UTC)
    assert yahoo_treasury_display_quality("valid", now, now) == "unknown"
    assert yahoo_treasury_display_quality("valid", now - timedelta(seconds=300), now) == "unknown"
    assert yahoo_treasury_display_quality("unknown", now - timedelta(seconds=301), now) == "stale"
    assert yahoo_treasury_display_quality("no_data", None, now) == "no_data"


@pytest.mark.integration
def test_catalog_owner_snapshot_and_yahoo_treasury_worker(monkeypatch):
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
        passwords = provision(admin, ROOT / "apps/backend/alembic.ini")

        def dsn(db, suffix):
            role = db + "_" + suffix
            return psycopg.conninfo.make_conninfo(
                **address, dbname=db, user=role, password=passwords[role]
            )

        writer, reader = dsn("autoaxe_market", "runtime"), dsn("autoaxe_market", "read")
        app = dsn("autoaxe_app", "runtime")
        physical = {sid: s for sid, s in catalog().items() if s.source_id != "fixture"}
        sources = {s.source_id for s in physical.values()}

        def now():
            with psycopg.connect(reader) as conn:
                return conn.execute("SELECT clock_timestamp()").fetchone()[0]

        def grant(source, approved=True):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    source,
                    approved=approved,
                    fetch=approved,
                    storage=approved,
                    redistribution=False,
                    trading=False,
                    evidence="R15-C isolated fixture only",
                )

        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|r15c-owner", issuer + "|r15c-other"
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            sid, _ = create_session(conn, owner, issuer, now() + timedelta(hours=1))
            other_sid, _ = create_session(conn, other, issuer, now() + timedelta(hours=1))
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        path = "/api/v1/dashboard/authorized/"

        with TestClient(create_app(), base_url="https://testserver") as api:
            assert api.get(path + "snapshot").status_code == 401
            api.cookies.set("__Host-autoaxe-sid", sid)
            assert api.get(path + "snapshot").json()["data"] == []
            for series in physical:
                assert api.get(path + "market/" + series).status_code == 403, series
            assert poll_once(writer, "yahoo-treasury") == {"scheduled": 0, "processed": 0}
            grant("yfinance")
            assert poll_once(writer, "yahoo-nq") == {"scheduled": 0, "processed": 0}
            assert api.get(path + "market/" + YAHOO_NQ_ID).status_code == 403

            # All registered physical source grants in this disposable DB test only
            # permission/read paths, not collection or provider rights.
            for source in sorted(sources):
                grant(source)
            baseline = read_snapshot(sid, "fixture", touch=False)
            assert baseline.snapshot.meta.versions == dict.fromkeys(physical, 0)
            assert all(p.value is None for p in baseline.snapshot.data)
            for series in physical:
                response = api.get(path + "market/" + series)
                assert response.status_code == 200, series
                assert response.json()["data"] == [], series
                assert response.json()["meta"]["source_id"] == physical[series].source_id
            api.cookies.set("__Host-autoaxe-sid", other_sid)
            assert api.get(path + "snapshot").json()["data"] == []
            api.cookies.set("__Host-autoaxe-sid", sid)

            # Real exact-path chart parser and durable poll worker, only HTTP mocked.
            contract = equity_http.ApprovedHTTP(
                "synthetic Yahoo HTTP contract", now() + timedelta(hours=1), "r15c", {}
            )
            monkeypatch.setattr(equity_http, "load_approved_http", lambda: contract)
            calls = []
            symbols = {YAHOO[s]: s for s in YAHOO_TREASURY_BAR_IDS}
            stamp = now().replace(microsecond=0) - timedelta(seconds=10)
            values = {"UST_3M": "4.1", "UST_5Y": "4.2", "UST_10Y": "4.3", "UST_30Y": None}

            def respond(req):
                symbol = req.url.path.rsplit("/", 1)[-1]
                series = symbols[symbol]
                calls.append(series)
                assert req.url.host == "query2.finance.yahoo.com"
                assert req.url.params["interval"] == "1m" and req.url.params["range"] == "1d"
                at = stamp - timedelta(minutes=15) if series == "UST_10Y" else stamp
                return httpx.Response(
                    200,
                    json={
                        "chart": {
                            "error": None,
                            "result": [
                                {
                                    "meta": {
                                        "symbol": symbol,
                                        "dataGranularity": "1m",
                                        "exchangeDataDelayedBy": 15,
                                    },
                                    "timestamp": [int(at.timestamp())],
                                    "indicators": {"quote": [{"close": [values[series]]}]},
                                }
                            ],
                        }
                    },
                )

            original = equity_http.fetch_market_bar
            with httpx.Client(transport=httpx.MockTransport(respond), trust_env=False) as http:
                monkeypatch.setattr(
                    equity_http, "fetch_market_bar", lambda _client, *args: original(http, *args)
                )
                assert poll_once(writer, "yahoo-treasury") == {"scheduled": 4, "processed": 4}
                assert set(calls) == YAHOO_TREASURY_BAR_IDS and len(calls) == 4
                assert poll_once(writer, "yahoo-treasury") == {"scheduled": 0, "processed": 0}
                assert len(calls) == 4
            current = read_snapshot(sid, "fixture", touch=False, previous=baseline)
            assert current.replay == tuple((s, 1) for s in sorted(YAHOO_TREASURY_BAR_IDS))
            events = changes(baseline, current)
            assert sum(e.startswith("event: market.invalidate") for e in events) == 4
            assert not any(e.startswith("event: resync") for e in events)
            points = {p.series_id: p for p in current.snapshot.data}
            assert points["UST_3M"].quality == points["UST_5Y"].quality == "unknown"
            assert points["UST_10Y"].quality == "stale"
            assert points["UST_30Y"].quality == "no_data"
            for series, value in values.items():
                result = api.get(path + "market/" + series).json()["data"]
                assert len(result) == 1 and result[0]["value"] == value
                assert result[0]["quality"] == points[series].quality
            with psycopg.connect(reader) as conn:
                assert (
                    conn.execute(
                        "SELECT count(*) FROM market.observations WHERE series_id=ANY(%s)",
                        (sorted(values),),
                    ).fetchone()[0]
                    == 4
                )
            # Legacy valid bar must also be projected conservatively without rewriting ledger.
            with psycopg.connect(writer) as conn:
                at = min(datetime.now(UTC), now()) - timedelta(seconds=1)
                ingest(conn, Candidate("UST_3M", "legacy-bar", "4.4", at, at, at))
            updated = read_snapshot(sid, "fixture", touch=False, previous=current)
            assert updated.replay == (("UST_3M", 2),)
            assert (
                next(p for p in updated.snapshot.data if p.series_id == "UST_3M").quality
                == "unknown"
            )
            grant("yfinance", False)
            revoked = read_snapshot(sid, "fixture", touch=False, previous=updated)
            assert "authorization_changed" in changes(updated, revoked)[0]
            assert not any(p.source_id == "yfinance" for p in revoked.snapshot.data)
            for series in values:
                assert api.get(path + "market/" + series).status_code == 403
            nq_calls = []

            def nq_response(req):
                assert req.url.host == "query2.finance.yahoo.com"
                assert req.url.path == "/v8/finance/chart/NQ=F"
                assert req.url.params["interval"] == "1m"
                nq_calls.append(1)
                return httpx.Response(
                    200,
                    json={
                        "chart": {
                            "error": None,
                            "result": [
                                {
                                    "meta": {
                                        "symbol": "NQ=F",
                                        "dataGranularity": "1m",
                                        "currency": "USD",
                                        "instrumentType": "FUTURE",
                                        "exchangeDataDelayedBy": 10,
                                    },
                                    "timestamp": [int((stamp - timedelta(minutes=10)).timestamp())],
                                    "indicators": {"quote": [{"close": ["25000"]}]},
                                }
                            ],
                        }
                    },
                )

            with httpx.Client(transport=httpx.MockTransport(nq_response), trust_env=False) as http:
                monkeypatch.setattr(
                    equity_http, "fetch_market_bar", lambda _client, *args: original(http, *args)
                )
                before = now()
                assert poll_once(writer, "yahoo-nq") == {"scheduled": 1, "processed": 1}
                assert poll_once(writer, "yahoo-nq") == {"scheduled": 0, "processed": 0}
                assert nq_calls == [1]
            nq = api.get(path + "market/" + YAHOO_NQ_ID).json()["data"][0]
            assert nq["value"] == "25000" and nq["quality"] == "stale"
            assert (
                api.get(
                    path + "market/" + YAHOO_NQ_ID, params={"as_of": before.isoformat()}
                ).json()["data"]
                == []
            )
            snap = read_snapshot(sid, "fixture", touch=False, previous=revoked)
            assert snap.replay == ((YAHOO_NQ_ID, 1),)
            assert (
                next(p for p in snap.snapshot.data if p.series_id == YAHOO_NQ_ID).quality == "stale"
            )
            with psycopg.connect(writer) as conn:
                for action in ("trading", "redistribution"):
                    with pytest.raises(PermissionDenied):
                        gate(conn, YAHOO_NQ_ID, action)
            api.cookies.set("__Host-autoaxe-sid", other_sid)
            assert api.get(path + "market/" + YAHOO_NQ_ID).status_code == 403
            assert not any(
                p["series_id"] == YAHOO_NQ_ID for p in api.get(path + "snapshot").json()["data"]
            )
            api.cookies.set("__Host-autoaxe-sid", sid)
            grant("yfinance_nq", False)
            assert api.get(path + "market/" + YAHOO_NQ_ID).status_code == 403
            print(
                f"R15C_CATALOG physical={len(physical)} sources={len(sources)} "
                f"logical={len(all_indicators())} yahoo_calls={len(calls)}",
                flush=True,
            )

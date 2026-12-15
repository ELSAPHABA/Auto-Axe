"""Opt-in official Treasury XML -> scheduled worker -> disposable PG17 -> BFF."""

import hashlib
import os
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from r15_selection_browser import selection_browser
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.transport import ProviderTransport
from autoaxe.application.collection import FetchError
from autoaxe.application.polling import CADENCE, tick
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.market_poll_cli import SCOPES, TREASURY_SERIES, poll_once
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import select_two_year, set_permission
from autoaxe.infrastructure.sessions import create_session, revoke

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"


def test_official_treasury_scope_and_cadence():
    assert set(SCOPES["treasury-official"]) == {
        "UST_3M_PAR_YIELD",
        "UST_2Y_TREASURY",
        "UST_5Y_PAR_YIELD",
        "UST_10Y_PAR_YIELD",
        "UST_30Y_PAR_YIELD",
    }
    assert SCOPES["treasury-fallback"] == ("UST_2Y_TREASURY",)
    assert all(CADENCE[sid] == 3600 for sid in TREASURY_SERIES)


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("AUTOAXE_TEST_TREASURY_LIVE") != "1", reason="explicit live opt-in")
def test_treasury_live_disposable(monkeypatch, tmp_path):
    browser = os.getenv("AUTOAXE_TEST_TREASURY_BROWSER") == "1"
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    password = secrets.token_urlsafe(24)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=password, dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=password
        )
        passwords = provision(admin, ROOT / "apps/backend/alembic.ini")

        def dsn(db, role):
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=role, password=passwords[role]
            )

        market = dsn("autoaxe_market", "autoaxe_market_runtime")
        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "treasury",
                approved=True,
                fetch=True,
                storage=True,
                trading=False,
                redistribution=False,
                evidence="disposable official feed test only",
            )
        # Observe actual transport without replacing HTTP or normalized rows.
        original = ProviderTransport.treasury
        calls = []
        captured = []
        raw_proofs = []
        get = ProviderTransport._get

        async def observe_raw(self, url, params, series):
            raw = await get(self, url, params, series)
            raw_proofs.append((len(raw), hashlib.sha256(raw).hexdigest()))
            return raw

        monkeypatch.setattr(ProviderTransport, "_get", observe_raw)
        with psycopg.connect(reader) as conn:
            before = conn.execute("SELECT clock_timestamp()").fetchone()[0]

        async def observe(self, month, *, series_id=None):
            calls.append((month, series_id))
            rows = await original(self, month, series_id=series_id)
            captured.extend(rows)
            return rows

        monkeypatch.setattr(ProviderTransport, "treasury", observe)
        assert poll_once(market, "treasury-official") == {"scheduled": 5, "processed": 5}
        assert len(calls) == 1 and calls[0][1] is None
        assert len(raw_proofs) == 1
        print("TREASURY_RESPONSE_BYTES_SHA256", *raw_proofs[0], flush=True)
        assert captured and all(row.source_event_at is None for row in captured)
        dates = sorted({row.key for row in captured})
        assert len(captured) == len(dates) * 5
        latest = {row.series_id: row for row in captured if row.key == dates[-1]}
        assert set(latest) == set(TREASURY_SERIES)
        assert all(row.value is not None for row in latest.values())
        with psycopg.connect(market) as conn:
            rows = conn.execute(
                """SELECT series_id,source_event_key,value,source_event_at,metadata
                FROM market.observations WHERE series_id=ANY(%s)""",
                (list(TREASURY_SERIES),),
            ).fetchall()
            expected = {(row.series_id, row.key): row for row in captured}
            assert len(rows) == len(expected)
            for sid, day, value, source_time, metadata in rows:
                row = expected[(sid, day)]
                assert value == (Decimal(row.value) if row.value is not None else None)
                assert source_time is None and metadata == row.metadata
            assert conn.execute(
                """SELECT count(*) FROM ops.collector_health
                WHERE series_id=ANY(%s) AND status='healthy'""",
                (list(TREASURY_SERIES),),
            ).fetchone() == (5,)
            assert select_two_year(conn, datetime.now(UTC))[0] == "UST_2Y_TREASURY"
        assert poll_once(market, "treasury-official") == {"scheduled": 0, "processed": 0}
        assert len(calls) == 1
        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|treasury-live-disposable"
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
            payload = response.json()
            assert payload["meta"]["two_year_selected"] == "UST_2Y_TREASURY"
            points = {point["series_id"]: point for point in payload["data"]}
            for sid, row in latest.items():
                assert Decimal(points[sid]["value"]) == Decimal(row.value)
                assert points[sid]["source_event_at"] is None
            if browser:
                for sid in latest:
                    history_path = "/api/v1/dashboard/authorized/market/" + sid
                    earlier = api.get(
                        history_path, params={"as_of": before.isoformat(), "paged": True}
                    )
                    assert earlier.status_code == 200
                    assert earlier.json()["data"] == []
                    current = api.get(history_path, params={"paged": True})
                    assert current.status_code == 200
                    assert len(current.json()["data"]) == len(dates)
                    assert all(row["source_event_at"] is None for row in current.json()["data"])
                    assert all(
                        row["quality"] in ("unknown", "no_data") for row in current.json()["data"]
                    )
        if browser:
            # No intercepted responses, only local HTTPS and the existing session.
            # The latest actual observation must remain non-realtime in the UI.
            with selection_browser(
                monkeypatch,
                tmp_path,
                session,
                label="TREASURY_ACTUAL",
                script="r15-treasury-actual.mjs",
            ) as check:
                check(
                    "ACTUAL_VISIBLE",
                    [
                        {"id": sid, "value": row.value, "count": len(dates)}
                        for sid, row in latest.items()
                    ],
                )
                with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                    set_permission(
                        conn,
                        "treasury",
                        approved=False,
                        fetch=False,
                        storage=False,
                        trading=False,
                        redistribution=False,
                        evidence="disposable revocation",
                    )
                check(
                    "SOURCE_REVOKED",
                    [{"id": sid} for sid in latest],
                    resync="authorization_changed",
                )
                with psycopg.connect(app) as conn:
                    revoke(conn, session)
                check("SESSION_REVOKED", [])
            # Browser revocation checks completed; no additional provider request.
            assert len(calls) == 1
            return
        # Simulate a later polling slot with the captured data, no extra live request.
        now = datetime.now(UTC)
        assert tick(
            market,
            TREASURY_SERIES,
            lambda sid: [r for r in captured if r.series_id == sid],
            now=now + timedelta(hours=1),
        ) == {"scheduled": 5, "processed": 5}
        with psycopg.connect(market) as conn:
            assert conn.execute(
                "SELECT count(*) FROM market.observations WHERE series_id=ANY(%s)",
                (list(TREASURY_SERIES),),
            ).fetchone() == (len(captured),)
            assert conn.execute(
                "SELECT count(*) FROM ops.collector_health "
                "WHERE series_id=ANY(%s) AND status='no_update'",
                (list(TREASURY_SERIES),),
            ).fetchone() == (5,)

        def denied(sid):
            raise FetchError(429, "900")

        assert tick(market, ("UST_2Y_TREASURY",), denied, now=now + timedelta(hours=2)) == {
            "scheduled": 1,
            "processed": 1,
        }
        with psycopg.connect(market) as conn:
            blocked, retry, reason = conn.execute(
                "SELECT blocked,retry_at,reason FROM ops.poll_circuits WHERE source_id='treasury'"
            ).fetchone()
            assert not blocked and retry is not None and reason == "http_429"
            assert conn.execute(
                "SELECT count(*) FROM market.observations WHERE series_id=ANY(%s)",
                (list(TREASURY_SERIES),),
            ).fetchone() == (len(captured),)
            assert select_two_year(conn, datetime.now(UTC))[0] is None
        assert tick(market, TREASURY_SERIES, denied) == {"scheduled": 0, "processed": 0}
        assert len(calls) == 1
        print(
            "TREASURY_LIVE_DB_E2E_PASS",
            len(captured),
            dates,
            {sid: r.value for sid, r in latest.items()},
            flush=True,
        )

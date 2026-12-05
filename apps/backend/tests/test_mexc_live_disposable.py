"""Bounded MEXC REST and Protobuf collection into isolated PostgreSQL.

Default CI uses synthetic wire messages. Explicit live opt-in uses the actual
adapters; neither mode grants production permissions or places orders.
"""

import asyncio
import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import mexc_rest, mexc_ws
from autoaxe.application import mexc_poll, mexc_ws_worker
from autoaxe.application.collection import FetchError
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, gate, set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"


@pytest.mark.integration
def test_mexc_disposable(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    live = os.getenv("AUTOAXE_TEST_MEXC_LIVE") == "1"
    secret = secrets.token_urlsafe(24)
    rest_sid, ws_sid = mexc_rest.SERIES_ID, mexc_ws.SERIES_ID
    captured = {rest_sid: [], ws_sid: []}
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

        async def rest(permit):
            permit()
            if live:
                item = await mexc_rest.fetch_snapshot(permit, network_opt_in=True)
            else:
                import httpx

                now = datetime.now(UTC) - timedelta(seconds=2)

                def transport(request):
                    row = {"symbol": mexc_rest.SYMBOL}
                    if str(request.url).startswith(mexc_rest.DETAIL_URL):
                        row.update(
                            id=1737,
                            state=0,
                            futureType=1,
                            type=2,
                            baseCoin="NAS100",
                            quoteCoin="USDT",
                            settleCoin="USDT",
                            contractSize="0.00001",
                            priceUnit="1",
                        )
                    else:
                        row.update(
                            contractId=1737,
                            timestamp=int(now.timestamp() * 1000),
                            lastPrice="26859",
                        )
                    return httpx.Response(
                        200,
                        stream=httpx.ByteStream(
                            json.dumps({"success": True, "code": 0, "data": row}).encode()
                        ),
                    )

                item = await mexc_rest.fetch_snapshot(
                    permit, network_opt_in=True, http_transport=httpx.MockTransport(transport)
                )
            captured[rest_sid].append(item)
            return item

        async def ws(permit):
            permit()
            if live:
                async for item in mexc_ws.stream_tickers(
                    permit, network_opt_in=True, session_seconds=35
                ):
                    captured[ws_sid].append(item)
                    yield item
            else:
                now = datetime.now(UTC)
                for i in range(2):
                    obj = mexc_ws.wrapper_class()(symbol=mexc_ws.SYMBOL, channel=mexc_ws.CHANNEL)
                    obj.tickerDetail.symbol = mexc_ws.SYMBOL
                    obj.tickerDetail.lastPrice = str(26859 + i)
                    obj.tickerDetail.timestamp = int(now.timestamp() * 1000) - 2000 + i * 1000
                    item = mexc_ws.decode_ticker(obj.SerializeToString(), now)
                    captured[ws_sid].append(item)
                    yield item

        assert asyncio.run(mexc_poll.poll_once(market, rest, enabled=True)) == "permission_required"
        assert (
            asyncio.run(mexc_ws_worker.run_session(market, ws, enabled=True))
            == "permission_required"
        )
        assert not any(captured.values())
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "mexc",
                approved=True,
                fetch=True,
                storage=True,
                trading=False,
                redistribution=False,
                evidence="disposable MEXC test only",
            )
        assert asyncio.run(mexc_poll.poll_once(market, rest, enabled=True)) == "stored"
        assert asyncio.run(mexc_ws_worker.run_session(market, ws, enabled=True)) == "stored"
        counts = {sid: len(items) for sid, items in captured.items()}
        assert asyncio.run(mexc_poll.poll_once(market, rest, enabled=True)) == "not_due"
        assert asyncio.run(mexc_ws_worker.run_session(market, ws, enabled=True)) == "not_due"
        assert counts == {sid: len(items) for sid, items in captured.items()}
        with psycopg.connect(market) as conn:
            for sid, items in captured.items():
                rows = conn.execute(
                    "SELECT value,source_event_at,quality FROM market.observations "
                    "WHERE series_id=%s",
                    (sid,),
                ).fetchall()
                assert set(rows) == {
                    (Decimal(item.value), item.source_event_at, "unknown") for item in items
                }
                with pytest.raises(PermissionDenied):
                    gate(conn, sid, "trading")
                print("MEXC", "LIVE" if live else "FIXTURE", sid, len(rows), flush=True)
            conn.execute(
                "UPDATE ops.poll_slots SET last_enqueued_at=clock_timestamp()"
                "-interval '301 seconds' WHERE series_id=ANY(%s)",
                ([rest_sid, ws_sid],),
            )

        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|mexc-disposable"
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
            for sid in captured:
                point = next(p for p in response.json()["data"] if p["series_id"] == sid)
                assert point["unit"] == "USDT/contract" and point["quality"] == "unknown"
                detail = api.get("/api/v1/dashboard/authorized/market/" + sid)
                assert detail.status_code == 200
                assert detail.json()["meta"]["unit"] == "USDT/contract"

        # Inject a denial only after the actual/live-or-fixture path; do not
        # manufacture provider errors or perform another external request.
        async def limited(permit):
            permit()
            raise FetchError(429, "900")

        assert asyncio.run(mexc_poll.poll_once(market, limited, enabled=True)) == "http_error"
        assert asyncio.run(mexc_ws_worker.run_session(market, ws, enabled=True)) == "cooldown"
        assert counts == {sid: len(items) for sid, items in captured.items()}

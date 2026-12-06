"""QQQ REST wire-to-DB regression and explicit Linux live restart diagnostic."""

import asyncio
import json
import os
import secrets
import subprocess
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import binance_qqq_rest as qqq
from autoaxe.application.binance_qqq_poll import poll_once
from autoaxe.application.collection import FetchError
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, gate, set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
SID = qqq.SERIES_ID


@pytest.fixture
def isolated(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    secret = secrets.token_urlsafe(24)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secret, dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, ROOT / "apps/backend/alembic.ini")

        def dsn(db, role, **address):
            return psycopg.conninfo.make_conninfo(
                **(address or opts), dbname=db, user=role, password=passwords[role]
            )

        market = dsn("autoaxe_market", "autoaxe_market_runtime")
        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|qqq-disposable"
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
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", dsn("autoaxe_market", "autoaxe_market_read"))
        yield pg, admin, market, session, dsn


def approve(admin):
    with psycopg.connect(admin, dbname="autoaxe_market") as conn:
        set_permission(
            conn,
            "binance_futures",
            approved=True,
            fetch=True,
            storage=True,
            trading=False,
            redistribution=False,
            evidence="disposable QQQ test only",
        )


def state(market):
    with psycopg.connect(market) as conn:
        rows = conn.execute(
            "SELECT source_event_key,value,source_event_at,received_at,quality,metadata "
            "FROM market.observations WHERE series_id=%s ORDER BY source_event_at",
            (SID,),
        ).fetchall()
        slot = conn.execute(
            "SELECT last_enqueued_at FROM ops.poll_slots WHERE series_id=%s",
            (SID,),
        ).fetchone()
        return rows, slot


def check_api(market, session):
    rows, _ = state(market)
    with TestClient(create_app(), base_url="https://testserver") as api:
        path = "/api/v1/dashboard/authorized/snapshot"
        assert api.get(path).status_code == 401
        api.cookies.set("__Host-autoaxe-sid", session)
        response = api.get(path)
        assert response.status_code == 200
        point = next(p for p in response.json()["data"] if p["series_id"] == SID)
        assert point["unit"] == "USDT/QQQ" and point["quality"] == "unknown"
        assert Decimal(point["value"]) == rows[-1][1]
        assert datetime.fromisoformat(point["source_event_at"]) == rows[-1][2]
        detail = api.get("/api/v1/dashboard/authorized/market/" + SID)
        assert detail.status_code == 200 and detail.json()["meta"]["unit"] == "USDT/QQQ"
        assert {p["event_key"] for p in detail.json()["data"]} == {r[0] for r in rows}
    with psycopg.connect(market) as conn:
        with pytest.raises(PermissionDenied):
            gate(conn, SID, "trading")
    for key, value, stamp, received, quality, meta in rows:
        assert int(key) == int(stamp.timestamp() * 1000)
        assert stamp <= received and value > 0 and quality == "unknown"
        assert meta["symbol"] == "QQQUSDT" and meta["contract_type"] == "TRADIFI_PERPETUAL"
        assert meta["live_verified"] is False and meta["session_verified"] is False


@pytest.mark.integration
def test_qqq_disposable(isolated):
    _, admin, market, session, _ = isolated
    live = os.getenv("AUTOAXE_TEST_QQQ_LIVE") == "1"
    captured = []
    now = datetime.now(UTC) - timedelta(seconds=2)

    def transport(request):
        if str(request.url) == qqq.DETAIL_URL:
            data = {
                "symbols": [
                    {
                        "symbol": "QQQUSDT",
                        "pair": "QQQUSDT",
                        "contractType": "TRADIFI_PERPETUAL",
                        "status": "TRADING",
                        "baseAsset": "QQQ",
                        "quoteAsset": "USDT",
                        "marginAsset": "USDT",
                        "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}],
                    }
                ]
            }
        else:
            assert str(request.url.copy_with(query=None)) == qqq.TICKER_URL
            assert dict(request.url.params) == {"symbol": "QQQUSDT"}
            data = {"symbol": "QQQUSDT", "price": "651.97", "time": int(now.timestamp() * 1000)}
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            stream=httpx.ByteStream(json.dumps(data).encode()),
        )

    async def fetch(permit):
        item = await qqq.fetch_snapshot(
            permit,
            network_opt_in=True,
            http_transport=None if live else httpx.MockTransport(transport),
        )
        captured.append(item)
        return item

    assert asyncio.run(poll_once(market, fetch, enabled=True)) == "permission_required"
    assert not captured
    approve(admin)
    assert asyncio.run(poll_once(market, fetch, enabled=True)) == "stored"
    assert asyncio.run(poll_once(market, fetch, enabled=True)) == "not_due"
    assert len(captured) == 1
    item = captured[0]
    rows, slot = state(market)
    assert len(rows) == 1 and rows[0][1:3] == (Decimal(item.value), item.source_event_at)
    check_api(market, session)
    print("QQQ", "LIVE" if live else "FIXTURE", item.value, item.source_event_at, flush=True)
    # Advance only the disposable reservation for injected failures, never real traffic.
    with psycopg.connect(market) as conn:
        conn.execute(
            "UPDATE ops.poll_slots SET last_enqueued_at=clock_timestamp()"
            "-interval '301 seconds' WHERE series_id=%s",
            (SID,),
        )

    async def limited(permit):
        permit()
        raise FetchError(429, "900")

    assert asyncio.run(poll_once(market, limited, enabled=True)) == "http_error"
    assert asyncio.run(poll_once(market, fetch, enabled=True)) == "cooldown"
    assert state(market)[0] == rows and len(captured) == 1
    with psycopg.connect(market) as conn:
        assert conn.execute(
            "SELECT reason,retry_at>clock_timestamp() FROM ops.poll_circuits "
            "WHERE source_id='binance_futures'"
        ).fetchone() == ("http_429", True)
    assert slot is not None


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("AUTOAXE_TEST_QQQ_LINUX_IMAGE"), reason="explicit live opt-in")
def test_qqq_linux_restart(isolated):
    pg, admin, market, session, dsn = isolated
    approve(admin)
    env = dict(os.environ)
    env["AUTOAXE_MARKET_RUNTIME_DSN"] = dsn(
        "autoaxe_market", "autoaxe_market_runtime", host="127.0.0.1", port=5432
    )
    name = "autoaxe-qqq-live-" + secrets.token_hex(4)
    image = os.environ["AUTOAXE_TEST_QQQ_LINUX_IMAGE"]

    def docker(*args):
        return subprocess.run(
            ["docker", *args], env=env, check=True, capture_output=True, text=True, timeout=40
        ).stdout.strip()

    def progress(minimum, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rows, slot = state(market)
            if len(rows) >= minimum:
                return rows, slot
            assert docker("inspect", "-f", "{{.State.Running}}", name) == "true"
            time.sleep(1)
        pytest.fail("QQQ live progress timeout: " + docker("logs", "--tail", "10", name))

    def stop():
        docker("stop", "-t", "35", name)
        assert docker("inspect", "-f", "{{.State.ExitCode}}", name) == "0"
        return state(market)

    try:
        docker(
            "run",
            "-d",
            "--name",
            name,
            "--network",
            "container:" + pg.get_wrapped_container().id,
            "--init",
            "--read-only",
            "--tmpfs",
            "/tmp",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--pids-limit",
            "128",
            "--memory",
            "768m",
            "--cpus",
            "1",
            "-e",
            "AUTOAXE_MARKET_RUNTIME_DSN",
            image,
            "/app/.venv/bin/python",
            "-m",
            "autoaxe.entrypoints.binance_qqq_cli",
            "--allow-binance-qqq",
            "--daemon",
        )
        progress(1, 65)
        check_api(market, session)
        first, slot = stop()
        print(
            "QQQ_LINUX_FIRST",
            [(r[0], str(r[1]), r[2].isoformat()) for r in first],
            slot,
            flush=True,
        )
        docker("start", name)
        time.sleep(12)
        assert state(market) == (first, slot)
        print("QQQ_RESTART_RESERVATION_PASS", flush=True)
        progress(len(first) + 1, 355)
        check_api(market, session)
        second, next_slot = stop()
        assert next_slot and slot and (next_slot[0] - slot[0]).total_seconds() >= 300
        assert second[: len(first)] == first and second[-1][2] > first[-1][2]
        assert len({r[0] for r in second}) == len(second)
        print(
            "QQQ_LINUX_SECOND",
            [(r[0], str(r[1]), r[2].isoformat()) for r in second],
            next_slot,
            flush=True,
        )
        print("QQQ_LINUX_DB_API_PASS", flush=True)
    finally:
        subprocess.run(
            ["docker", "rm", "-f", name], env=env, capture_output=True, timeout=40, check=False
        )

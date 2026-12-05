"""Spot public raw-trade recovery and explicit live/replay DB verification."""

import asyncio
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

from autoaxe.adapters.providers import millis
from autoaxe.adapters.transport import ProviderTransport
from autoaxe.application.collection import FetchError, SourceUnavailable, reconnecting_trades
from autoaxe.application.stream_worker import run_stream
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.market_stream_cli import recover_spot, recover_spot_recent
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
SID = "BITCOIN_BINANCE_SPOT"
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"


@pytest.mark.integration
@pytest.mark.skipif(
    not os.getenv("AUTOAXE_TEST_SPOT_LINUX_IMAGE"), reason="explicit Linux live opt-in"
)
def test_spot_linux_live_restart(monkeypatch):
    """Actual Linux CLI, WebSocket, DB, Docker SIGTERM and checkpoint restart."""
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    password = secrets.token_urlsafe(24)
    image = os.environ["AUTOAXE_TEST_SPOT_LINUX_IMAGE"]
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=password, dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=password
        )
        passwords = provision(admin, ROOT / "apps/backend/alembic.ini")

        def dsn(db, role, **address):
            return psycopg.conninfo.make_conninfo(
                **(address or opts), dbname=db, user=role, password=passwords[role]
            )

        market = dsn("autoaxe_market", "autoaxe_market_runtime")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "binance_spot",
                approved=True,
                fetch=True,
                storage=True,
                trading=True,
                redistribution=False,
                evidence="disposable Linux live test only",
            )
        env = dict(os.environ)
        env["AUTOAXE_MARKET_RUNTIME_DSN"] = dsn(
            "autoaxe_market", "autoaxe_market_runtime", host="127.0.0.1", port=5432
        )
        name = "autoaxe-spot-live-" + secrets.token_hex(4)

        def docker(*args):
            return subprocess.run(
                ["docker", *args], env=env, check=True, capture_output=True, text=True, timeout=30
            ).stdout.strip()

        def progress(minimum):
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                with psycopg.connect(market) as conn:
                    count, first, last, invalid = conn.execute(
                        "SELECT count(*),min(source_event_key::bigint),"
                        "max(source_event_key::bigint),"
                        "count(*) FILTER (WHERE source_event_at>received_at) "
                        "FROM market.observations WHERE series_id=%s",
                        (SID,),
                    ).fetchone()
                    if count >= minimum:
                        assert invalid == 0 and count == last - first + 1
                        return count, first, last
                if docker("inspect", "-f", "{{.State.Running}}", name) != "true":
                    pytest.fail("Linux collector exited: " + docker("logs", "--tail", "10", name))
                time.sleep(0.1)
            pytest.fail("Linux live DB progress timeout")

        def stopped():
            docker("stop", "-t", "25", name)
            assert docker("inspect", "-f", "{{.State.ExitCode}}", name) == "0"
            with psycopg.connect(market) as conn:
                assert conn.execute(
                    "SELECT status FROM ops.collector_health WHERE series_id=%s", (SID,)
                ).fetchone() == ("disconnected",)
                count, first, last = conn.execute(
                    "SELECT count(*),min(source_event_key::bigint),max(source_event_key::bigint) "
                    "FROM market.observations WHERE series_id=%s",
                    (SID,),
                ).fetchone()
                assert count == last - first + 1
                assert conn.execute(
                    "SELECT last_trade_id FROM market.stream_checkpoints WHERE series_id=%s", (SID,)
                ).fetchone() == (last,)
                return count, first, last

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
                "autoaxe.entrypoints.market_stream_cli",
                "--scope",
                "spot",
                "--execute-approved",
            )
            progress(30)
            first = stopped()
            docker("start", name)
            progress(first[0] + 30)
            second = stopped()
            assert second[1] == first[1] and second[2] > first[2]
            print("SPOT_LINUX_LIVE_RESTART_PASS", first, second, flush=True)
        finally:
            subprocess.run(
                ["docker", "rm", "-f", name], env=env, capture_output=True, timeout=30, check=False
            )

        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|spot-linux-live"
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
            path = "/api/v1/dashboard/authorized/market/" + SID
            assert api.get(path).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", session)
            response = api.get(path)
            assert response.status_code == 200
            assert any(p["event_key"] == str(second[2]) for p in response.json()["data"])


@pytest.mark.asyncio
async def test_exact_public_spot_gap_recovery():
    now = int((datetime.now(UTC) - timedelta(seconds=2)).timestamp() * 1000)
    requests = []

    def serve(request):
        requests.append(request)
        assert request.url.host == "data-api.binance.vision"
        assert request.url.path == "/api/v3/trades"
        assert dict(request.url.params) == {"symbol": "BTCUSDT", "limit": "1000"}
        return httpx.Response(
            200, json=[{"id": i, "price": "1", "qty": "0.1", "time": now} for i in range(5, 9)]
        )

    transport = ProviderTransport(
        lambda sid: None, network_opt_in=True, http_transport=httpx.MockTransport(serve)
    )
    assert [row.key for row in await recover_spot_recent(transport, 6, 7)] == ["6", "7"]
    with pytest.raises(SourceUnavailable):
        await recover_spot_recent(transport, 4, 6)
    with pytest.raises(SourceUnavailable):
        await recover_spot_recent(transport, 1, 1001)
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_spot_historical_recovery_is_bounded_and_exact():
    now = int((datetime.now(UTC) - timedelta(seconds=2)).timestamp() * 1000)
    requests = []

    def serve(request):
        requests.append(request)
        if request.url.host == "data-api.binance.vision":
            return httpx.Response(200, json=[])
        assert request.url.host == "api.binance.com"
        assert request.url.path == "/api/v3/historicalTrades"
        assert "X-MBX-APIKEY" not in request.headers
        start, limit = int(request.url.params["fromId"]), int(request.url.params["limit"])
        return httpx.Response(
            200,
            json=[
                {"id": i, "price": "1", "qty": "0.1", "time": now}
                for i in range(start, start + limit)
            ],
        )

    transport = ProviderTransport(
        lambda sid: None, network_opt_in=True, http_transport=httpx.MockTransport(serve)
    )
    assert [r.key for r in await recover_spot(transport, 5, 6)] == ["5", "6"]
    assert len(await recover_spot(transport, 10, 1010)) == 1001
    assert len(requests) == 4
    with pytest.raises(SourceUnavailable):
        await recover_spot(transport, 0, 10000)
    assert len(requests) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 429])
async def test_spot_recovery_denial_never_switches_hosts(status):
    requests = []

    def serve(request):
        requests.append(request)
        return httpx.Response(status, headers={"Retry-After": "60"})

    transport = ProviderTransport(
        lambda sid: None, network_opt_in=True, http_transport=httpx.MockTransport(serve)
    )
    with pytest.raises(FetchError):
        await recover_spot(transport, 5, 6)
    assert len(requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 429])
async def test_spot_provider_denial_is_not_retried(status):
    opens = 0

    async def frames():
        nonlocal opens
        opens += 1
        raise FetchError(status, "60")
        yield {}  # pragma: no cover

    async def forbidden(*args):
        pytest.fail("unexpected retry or recovery")

    async def health(sid, value):
        assert value == "disconnected"

    with pytest.raises(FetchError):
        await reconnecting_trades(
            frames,
            lambda sid: None,
            forbidden,
            health,
            spot=True,
            clock=lambda: datetime.now(UTC),
            recover=forbidden,
            sleep=forbidden,
        )
    assert opens == 1


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("AUTOAXE_TEST_SPOT_LIVE") != "1", reason="explicit live opt-in")
def test_spot_live_disposable(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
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
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "binance_spot",
                approved=True,
                fetch=True,
                storage=True,
                trading=True,
                redistribution=False,
                evidence="disposable technical test only",
            )

        async def exercise():
            transport = ProviderTransport(lambda sid: None, network_opt_in=True)
            raw = []
            receipt = []
            stream = transport.trades(spot=True)
            try:
                async with asyncio.timeout(15):
                    for _ in range(12):
                        msg = await anext(stream)
                        receipt.append(datetime.now(UTC))
                        raw.append(msg)
            finally:
                await stream.aclose()
            ids = [int(m["data"]["t"]) for m in raw]
            assert ids == list(range(ids[0], ids[0] + len(ids)))
            skew = max(
                (millis(m["data"]["T"]) - t).total_seconds()
                for m, t in zip(raw, receipt, strict=True)
            )
            # A captured-frame replay has its own genuine ingestion time. It
            # is NOT a claim that original live receipt passed the clock gate.
            await asyncio.sleep(max(0, skew) + 0.1)
            assert all(millis(m["data"]["T"]) <= datetime.now(UTC) for m in raw)
            opens = 0
            recoveries = []

            async def frames():
                nonlocal opens
                opens += 1
                if opens == 1:
                    for m in raw[:3]:
                        yield m
                else:
                    yield raw[2]
                    for m in raw[5:]:
                        yield m

            async def recover(sid, start, end):
                recoveries.append((start, end))
                return await recover_spot_recent(transport, start, end)

            async def no_wait(delay):
                assert delay >= 0

            with pytest.raises(ConnectionError):
                await run_stream(
                    market, frames, recover, spot=True, max_reconnects=1, sleep=no_wait
                )
            assert opens == 2 and recoveries == [(ids[3], ids[4])]
            with psycopg.connect(market) as conn:
                rows = conn.execute(
                    "SELECT source_event_key,value,source_event_at FROM market.observations "
                    "WHERE series_id=%s ORDER BY source_event_key",
                    (SID,),
                ).fetchall()
                assert len(rows) == len(raw)
                expected = {
                    str(m["data"]["t"]): (Decimal(m["data"]["p"]), millis(m["data"]["T"]))
                    for m in raw
                }
                assert all((v, t) == expected[k] for k, v, t in rows)
                assert conn.execute(
                    "SELECT last_trade_id FROM market.stream_checkpoints WHERE series_id=%s", (SID,)
                ).fetchone() == (ids[-1],)
                assert conn.execute(
                    "SELECT status FROM ops.collector_health WHERE series_id=%s", (SID,)
                ).fetchone() == ("disconnected",)
            print(
                "SPOT_CAPTURE_REPLAY_DB_PASS",
                len(raw),
                "REST_GAP",
                2,
                "MAX_FUTURE_SECONDS",
                skew,
                "LAST",
                ids[-1],
                flush=True,
            )
            return raw[-1]

        last = asyncio.run(exercise())
        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|spot-live-disposable"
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
            path = "/api/v1/dashboard/authorized/market/" + SID
            assert api.get(path).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", session)
            response = api.get(path)
            assert response.status_code == 200
            points = response.json()["data"]
            assert len(points) == 12
            assert any(
                p["event_key"] == str(last["data"]["t"])
                and Decimal(p["value"]) == Decimal(last["data"]["p"])
                for p in points
            )

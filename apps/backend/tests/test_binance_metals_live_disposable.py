"""Opt-in Linux metals collector test against real Binance and disposable PG17."""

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

from autoaxe.adapters.transport import ProviderTransport
from autoaxe.application.collection import FetchError, SourceUnavailable, reconnecting_trades
from autoaxe.domain.catalog import FUTURES
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.market_stream_cli import METALS, recover_metal
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IDS = tuple(FUTURES[s][0] for s in METALS)
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"


@pytest.mark.asyncio
@pytest.mark.parametrize("symbol", METALS)
async def test_metal_recovery_exact_contract(symbol):
    requests = []
    stamp = int((datetime.now(UTC) - timedelta(seconds=2)).timestamp() * 1000)

    def serve(request):
        requests.append(request)
        assert request.url.host == "fapi.binance.com"
        assert request.url.path == "/fapi/v1/aggTrades"
        assert request.url.params["symbol"] == symbol
        start = int(request.url.params["fromId"])
        return httpx.Response(
            200,
            json=[{"a": i, "p": "1.23", "q": "2", "T": stamp} for i in range(start, start + 1000)],
        )

    transport = ProviderTransport(
        lambda sid: None, network_opt_in=True, http_transport=httpx.MockTransport(serve)
    )
    rows = await recover_metal(transport, symbol, 5, 1005)
    assert [int(row.key) for row in rows] == list(range(5, 1006))
    assert {row.series_id for row in rows} == {FUTURES[symbol][0]}
    assert len(requests) == 2
    with pytest.raises(SourceUnavailable):
        await recover_metal(transport, symbol, 1, 10001)
    with pytest.raises(SourceUnavailable):
        await recover_metal(transport, "CLUSDT", 5, 6)
    assert len(requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 429])
async def test_metal_provider_denial_is_terminal(status):
    opens = 0
    states = []

    async def frames():
        nonlocal opens
        opens += 1
        raise FetchError(status, "60")
        yield {}  # pragma: no cover

    async def forbidden(*args):
        pytest.fail("unexpected retry or recovery")

    async def health(sid, value):
        states.append((sid, value))

    with pytest.raises(FetchError):
        await reconnecting_trades(
            frames,
            lambda sid: None,
            forbidden,
            health,
            spot=False,
            clock=lambda: datetime.now(UTC),
            recover=forbidden,
            sleep=forbidden,
            series_ids=IDS,
        )
    assert opens == 1 and states == [(sid, "disconnected") for sid in IDS]


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("AUTOAXE_TEST_METALS_LINUX_IMAGE"), reason="explicit live opt-in")
def test_metals_linux_live_restart(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    password = secrets.token_urlsafe(24)
    image = os.environ["AUTOAXE_TEST_METALS_LINUX_IMAGE"]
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
                "binance_futures",
                approved=True,
                fetch=True,
                storage=True,
                trading=True,
                redistribution=False,
                evidence="disposable metals live test only",
            )
        env = dict(os.environ)
        env["AUTOAXE_MARKET_RUNTIME_DSN"] = dsn(
            "autoaxe_market", "autoaxe_market_runtime", host="127.0.0.1", port=5432
        )
        name = "autoaxe-metals-live-" + secrets.token_hex(4)

        def docker(*args):
            return subprocess.run(
                ["docker", *args], env=env, check=True, capture_output=True, text=True, timeout=40
            ).stdout.strip()

        def counts(conn):
            return {
                sid: (count, first, last, invalid)
                for sid, count, first, last, invalid in conn.execute(
                    "SELECT series_id,count(*),min(source_event_key::bigint),"
                    "max(source_event_key::bigint),"
                    "count(*) FILTER (WHERE source_event_at>received_at) FROM market.observations "
                    "GROUP BY series_id"
                ).fetchall()
            }

        def progress(minima):
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                with psycopg.connect(market) as conn:
                    current = counts(conn)
                    if all(current.get(sid, (0,))[0] >= minima[sid] for sid in IDS):
                        return current
                if docker("inspect", "-f", "{{.State.Running}}", name) != "true":
                    pytest.fail("Linux collector exited: " + docker("logs", "--tail", "15", name))
                time.sleep(0.2)
            pytest.fail("metal live progress timeout: " + str(current))

        def stopped():
            docker("stop", "-t", "25", name)
            assert docker("inspect", "-f", "{{.State.ExitCode}}", name) == "0"
            with psycopg.connect(market) as conn:
                result = counts(conn)
                assert set(result) == set(IDS)
                for sid, (count, first, last, invalid) in result.items():
                    assert count == last - first + 1 and invalid == 0
                    assert conn.execute(
                        "SELECT last_trade_id FROM market.stream_checkpoints WHERE series_id=%s",
                        (sid,),
                    ).fetchone() == (last,)
                    assert conn.execute(
                        "SELECT status FROM ops.collector_health WHERE series_id=%s", (sid,)
                    ).fetchone() == ("disconnected",)
                return result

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
                "metals",
                "--execute-approved",
            )
            progress({sid: 3 for sid in IDS})
            first = stopped()
            print("METALS_FIRST", first, flush=True)
            time.sleep(8)
            docker("start", name)
            progress({sid: first[sid][0] + 2 for sid in IDS})
            second = stopped()
            assert all(
                second[sid][1] == first[sid][1] and second[sid][2] > first[sid][2] for sid in IDS
            )
            print("METALS_RESTART", second, flush=True)
            print("METALS_RECOVERY_LOG", docker("logs", name), flush=True)
        finally:
            subprocess.run(
                ["docker", "rm", "-f", name], env=env, capture_output=True, timeout=40, check=False
            )

        # Compare each last stored trade against a real REST recovery response.
        async def compare():
            transport = ProviderTransport(lambda sid: None, network_opt_in=True)
            for symbol in METALS:
                sid = FUTURES[symbol][0]
                end = second[sid][2]
                rows = await recover_metal(transport, symbol, end, end)
                with psycopg.connect(market) as conn:
                    value, stamp, meta = conn.execute(
                        "SELECT value,source_event_at,metadata FROM market.observations "
                        "WHERE series_id=%s AND source_event_key=%s",
                        (sid, str(end)),
                    ).fetchone()
                assert Decimal(rows[0].value) == value and rows[0].source_event_at == stamp
                assert meta["symbol"] == symbol and meta["quantity"] == rows[0].metadata["quantity"]

        asyncio.run(compare())
        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|metals-linux-live"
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
            for sid in IDS:
                path = "/api/v1/dashboard/authorized/market/" + sid
                api.cookies.clear()
                assert api.get(path).status_code == 401
                api.cookies.set("__Host-autoaxe-sid", session)
                response = api.get(path)
                assert response.status_code == 200
                assert any(p["event_key"] == str(second[sid][2]) for p in response.json()["data"])
        print("METALS_LINUX_LIVE_DB_PASS", sum(x[0] for x in second.values()), flush=True)

"""Bounded MEXC REST and Protobuf collection into isolated PostgreSQL.

Default CI uses synthetic wire messages. Explicit live opt-in uses the actual
adapters; neither mode grants production permissions or places orders.
"""

import asyncio
import json
import os
import secrets
import subprocess
import time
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


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("AUTOAXE_TEST_MEXC_LINUX_IMAGE"), reason="explicit live opt-in")
def test_mexc_linux_live_restart(monkeypatch):
    """Run the operational CLI processes, including the real persisted 300s cadence."""
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    image = os.environ["AUTOAXE_TEST_MEXC_LINUX_IMAGE"]
    secret = secrets.token_urlsafe(24)
    rest_sid, ws_sid = mexc_rest.SERIES_ID, mexc_ws.SERIES_ID
    ids = (rest_sid, ws_sid)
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
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "mexc",
                approved=True,
                fetch=True,
                storage=True,
                trading=False,
                redistribution=False,
                evidence="disposable MEXC Linux test only",
            )
        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|mexc-linux-live"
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
        env = dict(os.environ)
        env["AUTOAXE_MARKET_RUNTIME_DSN"] = dsn(
            "autoaxe_market", "autoaxe_market_runtime", host="127.0.0.1", port=5432
        )
        suffix = secrets.token_hex(4)
        names = {rest_sid: "autoaxe-mexc-rest-" + suffix, ws_sid: "autoaxe-mexc-ws-" + suffix}

        def docker(*args):
            return subprocess.run(
                ["docker", *args], env=env, check=True, capture_output=True, text=True, timeout=40
            ).stdout.strip()

        def state():
            with psycopg.connect(market) as conn:
                rows = conn.execute(
                    "SELECT series_id,count(*),min(source_event_at),max(source_event_at),"
                    "count(*) FILTER (WHERE source_event_at>received_at),"
                    "count(DISTINCT source_event_key) FROM market.observations GROUP BY series_id"
                ).fetchall()
                slots = dict(
                    conn.execute(
                        "SELECT series_id,last_enqueued_at FROM ops.poll_slots "
                        "WHERE series_id=ANY(%s)",
                        (list(ids),),
                    ).fetchall()
                )
                for _, _, _, _, invalid, _ in rows:
                    assert invalid == 0
                return {r[0]: r[1:] for r in rows}, slots

        def progress(minima, timeout):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                rows, slots = state()
                if all(rows.get(sid, (0,))[0] >= minima[sid] for sid in ids):
                    return rows, slots
                for name in names.values():
                    assert docker("inspect", "-f", "{{.State.Running}}", name) == "true"
                time.sleep(1)
            pytest.fail("MEXC live progress timeout: " + str(state()))

        def stop():
            for name in names.values():
                docker("stop", "-t", "25", name)
                assert docker("inspect", "-f", "{{.State.ExitCode}}", name) == "0"
            return state()

        def check_api(api):
            result = api.get("/api/v1/dashboard/authorized/snapshot")
            assert result.status_code == 200
            for sid in ids:
                point = next(p for p in result.json()["data"] if p["series_id"] == sid)
                assert point["value"] is not None and point["unit"] == "USDT/contract"
                assert point["quality"] == "unknown"
                detail = api.get("/api/v1/dashboard/authorized/market/" + sid)
                assert detail.status_code == 200 and detail.json()["data"]
                with psycopg.connect(market) as conn:
                    assert (
                        conn.execute(
                            "SELECT count(*) FROM market.observations "
                            "WHERE series_id=%s AND value=%s "
                            "AND source_event_at=%s",
                            (sid, Decimal(point["value"]), point["source_event_at"]),
                        ).fetchone()[0]
                        >= 1
                    )
                    with pytest.raises(PermissionDenied):
                        gate(conn, sid, "trading")

        try:
            for sid, module, flag in (
                (rest_sid, "mexc_cli", "--allow-mexc"),
                (ws_sid, "mexc_ws_cli", "--allow-mexc-ws"),
            ):
                docker(
                    "run",
                    "-d",
                    "--name",
                    names[sid],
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
                    "autoaxe.entrypoints." + module,
                    flag,
                    "--daemon",
                )
            progress({rest_sid: 1, ws_sid: 3}, 65)
            with TestClient(create_app(), base_url="https://testserver") as api:
                assert api.get("/api/v1/dashboard/authorized/snapshot").status_code == 401
                api.cookies.set("__Host-autoaxe-sid", session)
                check_api(api)
                first, first_slots = stop()
                print("MEXC_LINUX_FIRST", first, first_slots, flush=True)
                for name in names.values():
                    docker("start", name)
                time.sleep(12)
                assert state() == (first, first_slots), "restart replayed a reserved slot"
                print("MEXC_LINUX_RESTART_RESERVATION_PASS", flush=True)
                progress({sid: first[sid][0] + 1 for sid in ids}, 355)
                check_api(api)
                second, second_slots = stop()
                for sid in ids:
                    assert second[sid][1] == first[sid][1] and second[sid][2] > first[sid][2]
                    assert (second_slots[sid] - first_slots[sid]).total_seconds() >= 300
                print("MEXC_LINUX_RESTART", second, second_slots, flush=True)
                print("MEXC_LINUX_LIVE_DB_API_PASS", flush=True)
        finally:
            for name in names.values():
                subprocess.run(
                    ["docker", "rm", "-f", name],
                    env=env,
                    capture_output=True,
                    timeout=40,
                    check=False,
                )

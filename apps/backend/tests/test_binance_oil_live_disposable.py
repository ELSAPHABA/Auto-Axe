"""Opt-in live Binance oil snapshots with Linux worker and disposable PostgreSQL."""

import asyncio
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

from autoaxe.adapters.oil_ws import OIL
from autoaxe.adapters.transport import ProviderTransport
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
IDS = tuple(row[1] for row in OIL.values())


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("AUTOAXE_TEST_OIL_LINUX_IMAGE"), reason="explicit live opt-in")
def test_oil_linux_live_restart(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    password = secrets.token_urlsafe(24)
    image = os.environ["AUTOAXE_TEST_OIL_LINUX_IMAGE"]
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
                trading=False,
                redistribution=False,
                evidence="disposable oil live test only",
            )
        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|oil-linux-live"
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
        env.pop("AUTOAXE_YAHOO_OIL_EVIDENCE", None)
        env["AUTOAXE_MARKET_RUNTIME_DSN"] = dsn(
            "autoaxe_market", "autoaxe_market_runtime", host="127.0.0.1", port=5432
        )
        name = "autoaxe-oil-live-" + secrets.token_hex(4)

        def docker(*args):
            return subprocess.run(
                ["docker", *args], env=env, check=True, capture_output=True, text=True, timeout=40
            ).stdout.strip()

        def counts(conn):
            return {
                sid: (count, first, last, invalid, distinct)
                for sid, count, first, last, invalid, distinct in conn.execute(
                    "SELECT series_id,count(*),min(split_part(source_event_key,':',2)::bigint),"
                    "max(split_part(source_event_key,':',2)::bigint),"
                    "count(*) FILTER (WHERE source_event_at>received_at),"
                    "count(DISTINCT source_event_key) FROM market.observations "
                    "GROUP BY series_id"
                ).fetchall()
            }

        def progress(minima, timeout=100):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                with psycopg.connect(market) as conn:
                    current = counts(conn)
                    if all(current.get(sid, (0,))[0] >= minima[sid] for sid in IDS):
                        return current
                if docker("inspect", "-f", "{{.State.Running}}", name) != "true":
                    pytest.fail(
                        "Linux oil collector exited: " + docker("logs", "--tail", "15", name)
                    )
                time.sleep(0.3)
            pytest.fail("oil live progress timeout: " + str(current))

        def stopped():
            docker("stop", "-t", "25", name)
            assert docker("inspect", "-f", "{{.State.ExitCode}}", name) == "0"
            with psycopg.connect(market) as conn:
                result = counts(conn)
                assert set(result) == set(IDS)
                for sid, (count, _, _, invalid, distinct) in result.items():
                    assert invalid == 0 and count == distinct
                    assert conn.execute(
                        "SELECT status FROM ops.collector_health WHERE series_id=%s", (sid,)
                    ).fetchone() == ("disconnected",)
                    assert conn.execute(
                        "SELECT series_id FROM market.source_selections WHERE indicator_id=%s "
                        "ORDER BY selection_id DESC LIMIT 1",
                        (sid.removesuffix("_SNAPSHOT"),),
                    ).fetchone() == (None,)
                assert conn.execute(
                    "SELECT count(*) FROM market.stream_checkpoints"
                ).fetchone() == (0,)
                return result

        def check_snapshot(api, *, active):
            r = api.get("/api/v1/dashboard/authorized/snapshot")
            assert r.status_code == 200
            data = r.json()
            for sid in IDS:
                selected = data["meta"]["oil_selected"].get(sid.removesuffix("_SNAPSHOT"))
                assert selected == (sid if active else None), data["meta"]["oil_selected"]
            return data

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
                "autoaxe.entrypoints.oil_fallback_cli",
                "--allow-binance-oil",
                "--daemon",
            )
            progress({sid: 3 for sid in IDS}, timeout=55)
            with TestClient(create_app(), base_url="https://testserver") as api:
                assert api.get("/api/v1/dashboard/authorized/snapshot").status_code == 401
                api.cookies.set("__Host-autoaxe-sid", session)
                check_snapshot(api, active=True)
                first = stopped()
                check_snapshot(api, active=False)
                print("OIL_FIRST", first, flush=True)
                # Restart immediately; real persisted 60-second reservation prevents a new
                # provider connection until due. No synthetic advancement of the clock.
                docker("start", name)
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    if "WTI=not_due BRENT=not_due" in docker("logs", name):
                        break
                    time.sleep(0.3)
                else:
                    pytest.fail("missing persisted reservation result: " + docker("logs", name))
                progress({sid: first[sid][0] + 2 for sid in IDS})
                check_snapshot(api, active=True)
                second = stopped()
                check_snapshot(api, active=False)
                assert all(
                    second[sid][1] == first[sid][1] and second[sid][2] > first[sid][2]
                    for sid in IDS
                )
                print("OIL_RESTART", second, flush=True)
                print("OIL_LOG", docker("logs", name), flush=True)
                for sid in IDS:
                    path = "/api/v1/dashboard/authorized/market/" + sid
                    response = api.get(path)
                    assert response.status_code == 200
                    assert any(
                        p["event_key"] == "ws:" + str(second[sid][2])
                        for p in response.json()["data"]
                    )
        finally:
            subprocess.run(
                ["docker", "rm", "-f", name], env=env, capture_output=True, timeout=40, check=False
            )

        # Independent live REST corroboration of each latest stored WS observation.
        async def compare():
            transport = ProviderTransport(lambda sid: None, network_opt_in=True)
            for symbol, sid, _, _ in OIL.values():
                end = second[sid][2]
                raw = await transport.futures_recovery(symbol, end - 1)
                actual = next(r for r in raw if int(r["a"]) == end)
                with psycopg.connect(market) as conn:
                    value, stamp, meta = conn.execute(
                        "SELECT value,source_event_at,metadata FROM market.observations "
                        "WHERE series_id=%s AND source_event_key=%s",
                        (sid, "ws:" + str(end)),
                    ).fetchone()
                assert value == Decimal(actual["p"])
                assert stamp == datetime.fromtimestamp(actual["T"] / 1000, UTC)
                assert Decimal(meta["quantity"]) == Decimal(actual["q"])
                assert meta["trade_id"] == str(end) and meta["symbol"] == symbol
                assert meta["contiguous_trade_ledger"] is False
                print("OIL_REST_MATCH", symbol, end, value, stamp.isoformat(), flush=True)

        asyncio.run(compare())
        print("OIL_LINUX_LIVE_DB_PASS", sum(v[0] for v in second.values()), flush=True)

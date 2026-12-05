"""Opt-in Linux Binance ratio REST -> real scheduler -> disposable PG17 -> API."""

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

from autoaxe.application.collection import FetchError
from autoaxe.application.polling import CADENCE, tick
from autoaxe.domain.catalog import RATIOS, catalog
from autoaxe.domain.market import Candidate, Quality
from autoaxe.domain.types import utc_string
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.market_poll_cli import RATIO_SERIES, SCOPES
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
IDS = SCOPES["ratios"]
# Diagnostic observer only: the real CLI, permission checks, HTTP, parser and DB
# path remain intact. Public provider response is emitted to disposable logs.
OBSERVER = """
import json
from autoaxe.adapters.transport import ProviderTransport
from autoaxe.entrypoints.market_poll_cli import main
original = ProviderTransport._get
async def observe(self, url, params, series):
    raw = await original(self, url, params, series)
    print("RATIO_RAW " + json.dumps([url, params, series, json.loads(raw)]), flush=True)
    return raw
ProviderTransport._get = observe
main()
"""


def test_ratio_scope():
    assert len(IDS) == 24
    assert set(RATIO_SERIES.values()) == {
        (symbol, kind)
        for symbol in ("BTCUSDT", "XAUUSDT", "XAGUSDT", "COPPERUSDT", "CLUSDT", "BZUSDT")
        for kind in RATIOS
    }
    assert all(CADENCE[sid] == 300 and catalog()[sid].ttl == 600 for sid in IDS)


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("AUTOAXE_TEST_RATIOS_LINUX_IMAGE"), reason="explicit live opt-in")
def test_ratios_linux_live(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    password = secrets.token_urlsafe(24)
    image = os.environ["AUTOAXE_TEST_RATIOS_LINUX_IMAGE"]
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
                evidence="disposable ratio live test only",
            )
        env = dict(os.environ)
        env["AUTOAXE_MARKET_RUNTIME_DSN"] = dsn(
            "autoaxe_market", "autoaxe_market_runtime", host="127.0.0.1", port=5432
        )
        name = "autoaxe-ratios-live-" + secrets.token_hex(4)

        def docker(*args):
            return subprocess.run(
                ["docker", *args], env=env, check=True, capture_output=True, text=True, timeout=40
            ).stdout.strip()

        flags = [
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
        ]
        try:
            docker(
                "run",
                "-d",
                "--name",
                name,
                *flags,
                image,
                "/app/.venv/bin/python",
                "-c",
                OBSERVER,
                "--scope",
                "ratios",
                "--execute-approved",
                "--daemon",
            )
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                logs = docker("logs", name)
                if "ratios: scheduled=24 processed=24" in logs:
                    break
                if docker("inspect", "-f", "{{.State.Running}}", name) != "true":
                    pytest.fail("ratio collector exited: " + logs)
                time.sleep(0.5)
            else:
                pytest.fail("ratio live cycle timed out: " + logs)
            docker("stop", "-t", "25", name)
            assert docker("inspect", "-f", "{{.State.ExitCode}}", name) == "0"
            logs = docker("logs", name)
            raw = [
                json.loads(line.removeprefix("RATIO_RAW "))
                for line in logs.splitlines()
                if line.startswith("RATIO_RAW ")
            ]
            assert len(raw) == 24
            expected = {}
            for url, params, series, payload in raw:
                assert len(series) == 1
                sid = series[0]
                symbol, kind = RATIO_SERIES[sid]
                endpoint, field = RATIOS[kind]
                assert url == "https://fapi.binance.com/futures/data/" + endpoint
                assert params == {"symbol": symbol, "period": "5m", "limit": 2}
                assert isinstance(payload, list) and len(payload) == 2
                for row in payload:
                    assert row.get("symbol", symbol) == symbol
                    stamp = datetime.fromtimestamp(row["timestamp"] / 1000, UTC)
                    assert row["timestamp"] % 300000 == 0
                    expected[sid, utc_string(stamp)] = (Decimal(row[field]), stamp, row)
            assert len(expected) == 48
            with psycopg.connect(market) as conn:
                rows = conn.execute(
                    """SELECT series_id,source_event_key,value,source_event_at,received_at,
                    available_at,metadata,quality FROM market.observations"""
                ).fetchall()
                assert len(rows) == len(expected)
                captured = []
                latest = {}
                for sid, key, value, stamp, received, available, meta, quality in rows:
                    raw_value, raw_stamp, row = expected[sid, key]
                    assert (
                        value == raw_value and stamp == raw_stamp and stamp <= received <= available
                    )
                    assert quality == "valid"
                    symbol, kind = RATIO_SERIES[sid]
                    assert meta["symbol"] == symbol and meta["ratio_kind"] == kind
                    assert meta["period"] == "5m" and meta["raw_ratio_field"] == RATIOS[kind][1]
                    for field in (
                        "longAccount",
                        "shortAccount",
                        "longPosition",
                        "shortPosition",
                        "buyVol",
                        "sellVol",
                    ):
                        if field in row:
                            assert Decimal(meta[field]) == Decimal(row[field])
                    item = Candidate(
                        sid, key, str(value), stamp, received, available, Quality(quality), meta
                    )
                    captured.append(item)
                    if sid not in latest or stamp > latest[sid].source_event_at:
                        latest[sid] = item
                states = dict(
                    conn.execute(
                        "SELECT series_id,status FROM ops.collector_health WHERE series_id=ANY(%s)",
                        (list(IDS),),
                    ).fetchall()
                )
                assert set(states) == set(IDS) and set(states.values()) <= {"healthy", "stale"}
                print("RATIO_HEALTH", states, flush=True)
            # Unmodified module entrypoint, immediate second run: durable slots prevent requests.
            result = docker(
                "run",
                "--rm",
                *flags,
                image,
                "/app/.venv/bin/python",
                "-m",
                "autoaxe.entrypoints.market_poll_cli",
                "--scope",
                "ratios",
                "--execute-approved",
            )
            assert "scheduled=0 processed=0" in result
            print("RATIO_IMMEDIATE_RESTART", result, flush=True)
        finally:
            subprocess.run(
                ["docker", "rm", "-f", name], env=env, capture_output=True, timeout=40, check=False
            )
        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|ratios-linux-live"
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
                points = {p["event_key"]: p for p in response.json()["data"]}
                assert latest[sid].key in points
                assert Decimal(points[latest[sid].key]["value"]) == Decimal(latest[sid].value)
        # Simulated later scheduler slot, replay only for idempotency, no external request.
        now = datetime.now(UTC)
        assert tick(
            market,
            IDS,
            lambda sid: [r for r in captured if r.series_id == sid],
            now=now + timedelta(minutes=5),
        ) == {"scheduled": 24, "processed": 24}
        with psycopg.connect(market) as conn:
            assert conn.execute("SELECT count(*) FROM market.observations").fetchone() == (48,)
            assert (
                conn.execute(
                    "SELECT count(*) FROM ops.collector_health WHERE status='no_update'"
                ).fetchone()[0]
                + conn.execute(
                    "SELECT count(*) FROM ops.collector_health WHERE status='stale'"
                ).fetchone()[0]
                == 24
            )

        def denied(sid):
            raise FetchError(429, "900")

        assert tick(market, IDS[:1], denied, now=now + timedelta(minutes=10)) == {
            "scheduled": 1,
            "processed": 1,
        }
        with psycopg.connect(market) as conn:
            blocked, retry, reason = conn.execute(
                "SELECT blocked,retry_at,reason FROM ops.poll_circuits "
                "WHERE source_id='binance_futures'"
            ).fetchone()
            assert (
                not blocked
                and retry > datetime.now(UTC) + timedelta(minutes=14)
                and reason == "http_429"
            )
            assert conn.execute("SELECT count(*) FROM market.observations").fetchone() == (48,)
        assert tick(market, IDS, denied) == {"scheduled": 0, "processed": 0}
        print("RATIOS_LINUX_LIVE_DB_PASS", len(expected), len(latest), flush=True)

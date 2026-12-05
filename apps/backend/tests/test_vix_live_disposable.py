"""VIX Linux closed-session History retrieval and separate synthetic WS DB tests."""

import asyncio
import base64
import hashlib
import importlib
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

from autoaxe.adapters.vix_http import SID as HISTORY_SID
from autoaxe.adapters.vix_ws import SID, decode_frame
from autoaxe.application.collection import FetchError
from autoaxe.application.vix_refresh import refresh_vix
from autoaxe.domain.market import Candidate, Quality
from autoaxe.domain.types import utc_string
from autoaxe.domain.vix_calendar import market_state
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
EVIDENCE = "disposable VIX test only"


@pytest.mark.integration
def test_vix_disposable(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    secret = secrets.token_urlsafe(24)
    image = os.getenv("AUTOAXE_TEST_VIX_LINUX_IMAGE")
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
                "yfinance",
                approved=True,
                fetch=True,
                storage=True,
                trading=False,
                redistribution=False,
                evidence=EVIDENCE,
            )
        kwargs = dict(enabled=True, evidence_ref=EVIDENCE, calendar_enabled=False)

        def reset_slot():
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.poll_slots SET last_enqueued_at=clock_timestamp()"
                    "-interval '61 seconds' WHERE series_id=%s",
                    (SID,),
                )

        if image:
            assert market_state(datetime.now(UTC)) == "closed", "closed-session live opt-in only"
            env = dict(os.environ)
            env["AUTOAXE_MARKET_RUNTIME_DSN"] = dsn(
                "autoaxe_market", "autoaxe_market_runtime", host="127.0.0.1", port=5432
            )
            name = "autoaxe-vix-live-" + secrets.token_hex(4)
            manifest = tmp_path / "vix-history.json"
            manifest.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "evidence_ref": EVIDENCE,
                        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                        "chart_url": "https://query2.finance.yahoo.com/v8/finance/chart/%5EVIX",
                    }
                ),
                encoding="utf-8",
            )
            env["AUTOAXE_VIX_HTTP_CONTRACT"] = "/tmp/vix-history.json"
            env["AUTOAXE_VIX_HTTP_CONTRACT_SHA256"] = hashlib.sha256(
                manifest.read_bytes()
            ).hexdigest()

            def docker(*args):
                return subprocess.run(
                    ["docker", *args],
                    env=env,
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=40,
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
                "-e",
                "AUTOAXE_VIX_HTTP_CONTRACT",
                "-e",
                "AUTOAXE_VIX_HTTP_CONTRACT_SHA256",
                "--mount",
                f"type=bind,source={manifest},target=/tmp/vix-history.json,readonly",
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
                    "-m",
                    "autoaxe.entrypoints.vix_cli",
                    "--allow-vix-ws",
                    "--evidence-ref",
                    EVIDENCE,
                    "--daemon",
                )
                deadline = time.monotonic() + 40
                while time.monotonic() < deadline:
                    logs = docker("logs", name)
                    if "vix: session_closed:cached" in logs:
                        break
                    if docker("inspect", "-f", "{{.State.Running}}", name) != "true":
                        pytest.fail("VIX worker exited")
                    time.sleep(0.25)
                else:
                    pytest.fail("VIX live History fallback not cached: " + logs)
                with psycopg.connect(market) as conn:
                    rows = conn.execute(
                        "SELECT value,source_event_at,received_at,quality,metadata,"
                        "source_event_key "
                        "FROM market.observations WHERE series_id=%s",
                        (HISTORY_SID,),
                    ).fetchall()
                    assert len(rows) == 1
                    value, at, received, quality, meta, key = rows[0]
                    assert value > 0 and at <= received and quality == "stale"
                    assert meta["live_verified"] is False and meta["session_verified"] is False
                    assert meta["automated_trading_allowed"] is False
                    assert meta["price_type"] == "last_close" and key.startswith("close:")
                    assert conn.execute(
                        "SELECT count(*) FROM ops.poll_slots WHERE series_id=%s",
                        (SID,),
                    ).fetchone() == (0,)
                    assert conn.execute(
                        "SELECT count(*) FROM market.observations WHERE series_id=%s",
                        (SID,),
                    ).fetchone() == (0,)
                    history_slot = conn.execute(
                        "SELECT last_enqueued_at FROM ops.poll_slots WHERE series_id=%s",
                        (HISTORY_SID,),
                    ).fetchone()[0]
                    print("VIX_LIVE_HISTORY", value, at.isoformat(), key, quality, flush=True)
                docker("stop", "-t", "25", name)
                assert docker("inspect", "-f", "{{.State.ExitCode}}", name) == "0"
                docker("start", name)
                time.sleep(6)
                docker("stop", "-t", "25", name)
                assert docker("inspect", "-f", "{{.State.ExitCode}}", name) == "0"
                with psycopg.connect(market) as conn:
                    assert conn.execute(
                        "SELECT status,reason FROM ops.collector_health WHERE series_id=%s",
                        (SID,),
                    ).fetchone() == ("session_closed", "vix_calendar_closed")
                    assert conn.execute(
                        "SELECT last_enqueued_at FROM ops.poll_slots WHERE series_id=%s",
                        (HISTORY_SID,),
                    ).fetchone() == (history_slot,)
                    assert conn.execute(
                        "SELECT count(*) FROM market.observations WHERE series_id=%s",
                        (HISTORY_SID,),
                    ).fetchone() == (1,)
                print("VIX_LINUX_HISTORY_RESTART_PASS", flush=True)
            finally:
                subprocess.run(
                    ["docker", "rm", "-f", name],
                    env=env,
                    capture_output=True,
                    timeout=40,
                    check=False,
                )
        else:
            print("VIX_LIVE_NOT_REQUESTED", flush=True)

        # Synthetic protobuf tests are isolated from live evidence; use a timestamp
        # old enough to remain stale, and a separate explicit fixture value.
        reset_slot()
        stamp = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=30)
        protobuf = importlib.import_module("yfinance.pricing_pb2")
        msg = protobuf.PricingData(id="^VIX", time=int(stamp.timestamp() * 1000), price=20.5)
        raw = json.dumps({"message": base64.b64encode(msg.SerializeToString()).decode()})
        calls = 0

        async def fixture(permit):
            nonlocal calls
            permit()
            calls += 1
            for _ in range(2):
                yield decode_frame(raw, datetime.now(UTC))

        assert (
            asyncio.run(refresh_vix(market, stream=fixture, continuous_session=True, **kwargs))
            == "stale"
        )
        assert calls == 1
        assert (
            asyncio.run(refresh_vix(market, stream=fixture, **kwargs)) == "reconnect_limited:stale"
        )
        assert calls == 1
        with psycopg.connect(market) as conn:
            assert conn.execute(
                "SELECT count(*) FROM market.observations WHERE series_id=%s "
                "AND source_event_at=%s AND value=20.5",
                (SID, stamp),
            ).fetchone() == (1,)
            before = conn.execute(
                "SELECT count(*) FROM market.observations WHERE series_id=%s",
                (SID,),
            ).fetchone()[0]

        # Second synthetic quote is initially unknown. API must age it without
        # rewriting the persisted quality or source time.
        reset_slot()
        fresh_stamp = datetime.now(UTC).replace(microsecond=0)
        fresh_msg = protobuf.PricingData(
            id="^VIX", time=int(fresh_stamp.timestamp() * 1000), price=21.5
        )
        fresh_raw = json.dumps(
            {"message": base64.b64encode(fresh_msg.SerializeToString()).decode()}
        )

        async def recent(permit):
            permit()
            yield decode_frame(fresh_raw, datetime.now(UTC))

        assert asyncio.run(refresh_vix(market, stream=recent, **kwargs)) == "unknown"
        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|vix-disposable"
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
        path = "/api/v1/dashboard/authorized/market/" + SID
        with TestClient(create_app(), base_url="https://testserver") as api:
            assert api.get(path).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", session)
            result = api.get(path)
            assert result.status_code == 200
            assert result.json()["meta"]["unit"] == "index_point"
            while datetime.now(UTC) < fresh_stamp + timedelta(seconds=11):
                time.sleep(0.25)
            points = api.get(path).json()["data"]
            point = next(p for p in points if Decimal(p["value"]) == Decimal("21.5"))
            assert point["quality"] == "stale"
            with psycopg.connect(market) as conn:
                assert conn.execute(
                    "SELECT quality FROM market.observations WHERE series_id=%s "
                    "AND source_event_at=%s AND value=21.5",
                    (SID, fresh_stamp),
                ).fetchone() == ("unknown",)
            snapshot = api.get("/api/v1/dashboard/authorized/snapshot")
            assert snapshot.status_code == 200
            point = next(p for p in snapshot.json()["data"] if p["series_id"] == SID)
            assert point["quality"] == "stale"
            if image:
                response = api.get("/api/v1/dashboard/authorized/market/" + HISTORY_SID)
                assert response.status_code == 200
                body = response.json()
                assert body["meta"]["unit"] == "index_point"
                assert body["data"][0]["quality"] == "stale"
                assert Decimal(body["data"][0]["value"]) == value
                assert datetime.fromisoformat(body["data"][0]["source_event_at"]) == at
                assert body["meta"]["collector_status"] == "session_closed"

        # No provider traffic in the following simulated schedule transitions.
        # The calendar unit tests establish the KST/NY boundary independently.
        hybrid = dict(enabled=True, evidence_ref=EVIDENCE)
        history_calls = 0
        socket_calls = 0

        def history_fixture(permit):
            nonlocal history_calls
            permit()
            history_calls += 1
            received = datetime.now(UTC)
            at = received - timedelta(seconds=20)
            return Candidate(
                HISTORY_SID,
                "http:" + utc_string(at),
                "23.5",
                at,
                received,
                received,
                Quality.STALE,
                {
                    "symbol": "^VIX",
                    "provenance": "yahoo_chart_fallback",
                    "price_type": "last_quote",
                    "automated_trading_allowed": False,
                },
            )

        async def empty(permit):
            nonlocal socket_calls
            permit()
            socket_calls += 1
            if False:
                yield

        # Simulate a later eligible slot in the disposable DB only.
        def reset_history_slot():
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.poll_slots SET last_enqueued_at=clock_timestamp()"
                    "-interval '301 seconds' WHERE series_id=%s",
                    (HISTORY_SID,),
                )

        if image:
            # The real close remains cached after process restart.
            assert (
                asyncio.run(
                    refresh_vix(
                        market,
                        stream=empty,
                        history=history_fixture,
                        session_state=lambda: "closed",
                        **hybrid,
                    )
                )
                == "session_closed:cached"
            )
            assert history_calls == socket_calls == 0
        reset_slot()
        reset_history_slot()
        assert (
            asyncio.run(
                refresh_vix(
                    market,
                    stream=empty,
                    history=history_fixture,
                    continuous_session=True,
                    session_state=lambda: "open",
                    **hybrid,
                )
            )
            == "history:last_quote"
        )
        assert history_calls == socket_calls == 1
        reset_slot()
        assert (
            asyncio.run(
                refresh_vix(
                    market,
                    stream=empty,
                    history=history_fixture,
                    continuous_session=True,
                    session_state=lambda: "open",
                    **hybrid,
                )
            )
            == "history_not_due"
        )
        assert history_calls == 1 and socket_calls == 2

        async def reopened(permit):
            permit()
            received = datetime.now(UTC)
            msg = protobuf.PricingData(id="^VIX", time=int(received.timestamp() * 1000), price=24.5)
            frame = json.dumps({"message": base64.b64encode(msg.SerializeToString()).decode()})
            yield decode_frame(frame, received)

        reset_slot()
        assert (
            asyncio.run(
                refresh_vix(
                    market,
                    stream=reopened,
                    history=history_fixture,
                    session_state=lambda: "open",
                    **hybrid,
                )
            )
            == "unknown"
        )
        assert history_calls == 1
        with psycopg.connect(market) as conn:
            assert conn.execute(
                "SELECT count(*) FROM market.observations WHERE series_id=%s AND value=24.5 "
                "AND quality='unknown'",
                (SID,),
            ).fetchone() == (1,)
            assert conn.execute(
                "SELECT count(*) FROM market.observations WHERE series_id=%s AND value=23.5 "
                "AND quality='stale'",
                (HISTORY_SID,),
            ).fetchone() == (1,)
            assert conn.execute(
                "SELECT count(*) FROM market.observations WHERE series_id=%s",
                (SID,),
            ).fetchone() == (before + 2,)

        reset_slot()

        async def limited(permit):
            permit()
            raise FetchError(429, "120")
            yield  # pragma: no cover

        assert (
            asyncio.run(
                refresh_vix(
                    market,
                    stream=limited,
                    history=history_fixture,
                    session_state=lambda: "open",
                    **hybrid,
                )
            )
            == "collection_failed"
        )
        assert asyncio.run(
            refresh_vix(
                market,
                stream=fixture,
                history=history_fixture,
                session_state=lambda: "closed",
                **hybrid,
            )
        ).startswith("cooldown:")
        assert history_calls == 1
        with psycopg.connect(market) as conn:
            blocked, retry, reason = conn.execute(
                "SELECT blocked,retry_at,reason FROM ops.poll_circuits WHERE source_id='yfinance'"
            ).fetchone()
            assert not blocked and reason == "http_429"
            assert retry > datetime.now(UTC) + timedelta(seconds=115)
            assert conn.execute(
                "SELECT count(*) FROM market.observations WHERE series_id=%s",
                (SID,),
            ).fetchone() == (before + 2,)
        print("VIX_SYNTHETIC_PROTOBUF_DB_API_TRANSITION_PASS", flush=True)

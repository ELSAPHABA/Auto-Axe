"""Approved contract inventory fixture; no real Binance HTTP or order access."""

import hashlib
import json
import os
import secrets
import time
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from r15_selection_browser import selection_browser
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.application.official_macro import OfficialSourceError
from autoaxe.domain.binance_options import SOURCE, URL, parse_exchange_info
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.binance_options_cli import collect_once
from autoaxe.infrastructure.binance_options_store import store_snapshot
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, set_permission
from autoaxe.infrastructure.sessions import create_session

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
NOW = datetime(2026, 12, 12, tzinfo=UTC)


def body(now=NOW):
    return {
        "timezone": "UTC",
        "serverTime": int(now.timestamp() * 1000),
        "optionSymbols": [
            {
                "symbol": "BTC-FIXTURE-C",
                "underlying": "BTCUSDT",
                "side": "CALL",
                "strikePrice": "100.0",
                "status": "TRADING",
                "quoteAsset": "USDT",
                "expiryDate": int((now + timedelta(days=3)).timestamp() * 1000),
            },
            {
                "symbol": "ETH-FIXTURE-P",
                "underlying": "ETHUSDT",
                "side": "PUT",
                "strikePrice": "10",
                "status": "PENDING",
                "quoteAsset": "USDT",
                "expiryDate": int((now + timedelta(days=4)).timestamp() * 1000),
            },
        ],
    }


def encoded(payload):
    return json.dumps(payload).encode()


def test_exchange_info_strict_source_semantics():
    payload = body()
    raw = encoded(payload)
    result = parse_exchange_info(raw, NOW)
    assert result.raw_sha256 == hashlib.sha256(raw).hexdigest()
    assert result.server_at == NOW and result.captured_at == NOW
    assert result.contracts[0]["strike_price"] == "100"
    assert result.contracts[1]["status"] == "PENDING"
    for invalid in (
        payload | {"timezone": "EST"},
        payload | {"optionSymbols": []},
        payload | {"optionSymbols": payload["optionSymbols"] * 2},
        payload | {"serverTime": True},
    ):
        with pytest.raises(ValueError):
            parse_exchange_info(encoded(invalid), NOW)
    for key, value in (
        ("expiryDate", 123),
        ("strikePrice", 1.5),
        ("side", "BUY"),
        ("underlying", "https://example.test"),
        ("quoteAsset", None),
    ):
        bad = body()
        bad["optionSymbols"][0][key] = value
        with pytest.raises(ValueError):
            parse_exchange_info(encoded(bad), NOW)


@pytest.mark.integration
def test_options_capture_permission_pit_api_and_ban(monkeypatch, tmp_path):
    browser_enabled = os.getenv("AUTOAXE_R15_OPTIONS_BROWSER") == "1"
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **address, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role):
            user = db + "_" + role
            return psycopg.conninfo.make_conninfo(
                **address, dbname=db, user=user, password=passwords[user]
            )

        writer, reader = dsn("autoaxe_market", "runtime"), dsn("autoaxe_market", "read")
        app = dsn("autoaxe_app", "runtime")

        def now():
            with psycopg.connect(reader) as conn:
                return conn.execute("SELECT clock_timestamp()").fetchone()[0]

        def grant(source, enabled=True):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    source,
                    approved=enabled,
                    fetch=enabled,
                    storage=enabled,
                    redistribution=False,
                    trading=False,
                    evidence="synthetic options fixture",
                )

        def due():
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.official_poll_slots SET next_requested_at="
                    "clock_timestamp()-interval '1 second' WHERE task_id='document:binance_options'"
                )

        grant("binance_spot")
        grant("binance_futures")
        with httpx.Client(
            trust_env=False,
            transport=httpx.MockTransport(
                lambda _: pytest.fail("other Binance grants cannot authorize options")
            ),
        ) as client:
            with pytest.raises(PermissionDenied):
                collect_once(writer, client)
        grant(SOURCE)
        payload = body(now())
        raw = encoded(payload)
        calls = []

        def response(req):
            assert str(req.url) == URL and req.method == "GET" and not req.url.query
            assert "x-mbx-apikey" not in req.headers
            calls.append(str(req.url))
            return httpx.Response(
                200, stream=httpx.ByteStream(raw), headers={"content-type": "application/json"}
            )

        def collect():
            with httpx.Client(trust_env=False, transport=httpx.MockTransport(response)) as client:
                return collect_once(writer, client)

        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|owner", issuer + "|other"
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
        path = "/api/v1/dashboard/binance-options-expirations"
        with TestClient(create_app(), base_url="https://testserver") as api, ExitStack() as stack:
            assert api.get(path).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", sid)

            def read(**params):
                result = api.get(path, params=params)
                assert result.status_code == 200, result.text
                return result.json()

            check = (
                stack.enter_context(
                    selection_browser(
                        monkeypatch,
                        tmp_path,
                        sid,
                        label="OPTIONS",
                        script="r15-options.mjs",
                        stage_timeout=100,
                    )
                )
                if browser_enabled
                else lambda *a, **kw: None
            )
            state = read_snapshot(sid, "options-fixture", touch=False)
            assert state.options_permission is not None and state.options_snapshot_id is None

            def stage(name, *, refresh=False, resync=None, filters=False, unchanged=False):
                nonlocal state
                current = read_snapshot(sid, "options-fixture", touch=False, previous=state)
                assert state.snapshot.meta.versions == current.snapshot.meta.versions
                if refresh:
                    assert changes(state, current)[0].startswith("event: market.refresh")
                if resync:
                    assert resync in changes(state, current)[0]
                if unchanged:
                    assert not changes(state, current)
                data = read()
                assert current.options_snapshot_id == (data["snapshot"] or {}).get("snapshot_id")
                state = current
                rows = [data]
                if filters:
                    rows.extend([read(underlying="BTCUSDT"), read(underlying="ETHUSDT")])
                check(name, rows, refresh=refresh, resync=resync)

            before = now()
            assert read()["snapshot"] is None
            stage("EMPTY")
            # Deterministically simulate host receipt clock ahead of DB. The
            # real storage path must preserve it and fence PIT until that time.
            # Roll back this probe before the real collector test.
            with psycopg.connect(writer) as conn:
                db_now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
                future = db_now + timedelta(seconds=10)
                probe = parse_exchange_info(raw, future)
                assert store_snapshot(conn, probe, state.options_permission)
                assert conn.execute(
                    "SELECT captured_at,available_at FROM indicators.binance_options_snapshots"
                ).fetchone() == (future, future)
                # The runtime role cannot call the read-only query helper.
                # Check its PIT predicate inside this rollback-only transaction.
                assert (
                    conn.execute(
                        "SELECT count(*) FROM indicators.binance_options_snapshots "
                        "WHERE available_at<=%s",
                        (db_now,),
                    ).fetchone()[0]
                    == 0
                )
                conn.rollback()

            def wait_visible(captured_at):
                deadline = time.monotonic() + 5
                while now() < captured_at:
                    assert time.monotonic() < deadline, "fixture receipt clock exceeds bounded wait"
                    time.sleep(0.05)

            capture = collect()
            wait_visible(capture.captured_at)
            assert len(capture.contracts) == 2 and calls == [URL]
            with pytest.raises(PermissionDenied, match="not due"):
                collect()
            assert calls == [URL]
            first_cutoff = now()
            assert read(as_of=before.isoformat())["snapshot"] is None
            first = read(as_of=first_cutoff.isoformat())
            assert first["snapshot"]["contract_count"] == 2 and first["meta"]["total"] == 2
            assert first["snapshot"]["raw_sha256"] == hashlib.sha256(raw).hexdigest()
            assert first["snapshot"]["content_hash"] == canonical_sha256(list(capture.contracts))
            assert [r["symbol"] for r in first["data"]] == ["BTC-FIXTURE-C", "ETH-FIXTURE-P"]
            assert [
                (r["strike_price"], r["status"], r["side"], r["quote_asset"]) for r in first["data"]
            ] == [("100", "TRADING", "CALL", "USDT"), ("10", "PENDING", "PUT", "USDT")]
            assert (
                read(as_of=first_cutoff.isoformat(), offset=1, limit=1)["data"][0]["side"] == "PUT"
            )
            stage("INITIAL", refresh=True, filters=True)
            due()
            collect()
            with psycopg.connect(reader) as conn:
                assert (
                    conn.execute(
                        "SELECT count(*) FROM indicators.binance_options_snapshots"
                    ).fetchone()[0]
                    == 1
                )
            stage("DUPLICATE", unchanged=True)
            payload["optionSymbols"] = payload["optionSymbols"][:1]
            raw = encoded(payload)
            due()
            revision = collect()
            wait_visible(revision.captured_at)
            latest = read()
            assert latest["snapshot"]["contract_count"] == 1
            assert latest["data"][0]["calendar_days_to_expiry"] in (2, 3)
            assert read(underlying="ETHUSDT")["meta"]["total"] == 0
            assert read(as_of=first_cutoff.isoformat())["data"] == first["data"]
            assert latest["snapshot"]["snapshot_id"] != first["snapshot"]["snapshot_id"]
            stage("REVISED", refresh=True, filters=True)
            assert not api.get("/api/v1/dashboard/expiry-calendar").json()["evidence"]
            api.cookies.set("__Host-autoaxe-sid", other_sid)
            assert read()["snapshot"] is None
            api.cookies.set("__Host-autoaxe-sid", sid)
            # A malformed response cannot replace the latest authorized snapshot.
            due()
            with httpx.Client(
                trust_env=False,
                transport=httpx.MockTransport(
                    lambda _: httpx.Response(
                        200,
                        stream=httpx.ByteStream(b"{}"),
                        headers={"content-type": "application/json"},
                    )
                ),
            ) as client:
                with pytest.raises(OfficialSourceError):
                    collect_once(writer, client)
            assert read()["snapshot"]["snapshot_id"] == latest["snapshot"]["snapshot_id"]
            stage("MALFORMED_RETAINED", unchanged=True)
            # Make only the synthetic fixture's previous cooldown due, then inject an IP ban.
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.poll_circuits SET retry_at=clock_timestamp()-interval '1 second' "
                    "WHERE source_id='binance_options'"
                )
            due()
            with httpx.Client(
                trust_env=False,
                transport=httpx.MockTransport(
                    lambda _: httpx.Response(418, headers={"retry-after": "1"})
                ),
            ) as client:
                with pytest.raises(OfficialSourceError):
                    collect_once(writer, client)
            stage("BAN_RETAINED", unchanged=True)
            grant(SOURCE, False)
            assert read()["snapshot"] is None
            assert read(as_of=first_cutoff.isoformat())["snapshot"] is None
            stage("REVOKED", resync="authorization_changed")
            grant(SOURCE)
            due()
            with httpx.Client(
                trust_env=False,
                transport=httpx.MockTransport(
                    lambda _: pytest.fail("ban persists across source regrant")
                ),
            ) as client:
                with pytest.raises(PermissionDenied, match="circuit open"):
                    collect_once(writer, client)
            assert read()["snapshot"] is None
            assert read(as_of=first_cutoff.isoformat())["snapshot"] is None
            stage("REGRANTED_BLOCKED", resync="authorization_changed")
            # Only disposable fixture setup may clear a previous simulated ban.
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute("DELETE FROM ops.poll_circuits WHERE source_id='binance_options'")
            due()
            with httpx.Client(
                trust_env=False,
                transport=httpx.MockTransport(
                    lambda _: httpx.Response(418, headers={"retry-after": "700000"})
                ),
            ) as client:
                with pytest.raises(OfficialSourceError):
                    collect_once(writer, client)
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                retry = conn.execute(
                    "SELECT blocked,retry_at FROM ops.poll_circuits "
                    "WHERE source_id='binance_options'"
                ).fetchone()
                assert retry[0] and retry[1].year == 9999

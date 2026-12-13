"""Opt-in committed scalar market fixture -> real HTTPS/SSE -> Chromium.

This is read-side acceptance, not proof of collector or provider correctness.
Explicit exclusions prevent numeric stand-ins for typed/reviewed/selected data.
"""

import base64
import hashlib
import json
import os
import queue
import secrets
import socket
import subprocess
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from fastapi import HTTPException, Request
from starlette.staticfiles import StaticFiles
from test_scrape_broker_mtls import broker_certificates
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import authorized_market_api
from autoaxe.domain.catalog import catalog
from autoaxe.domain.indicator_registry import all_indicators
from autoaxe.domain.market import Candidate, Quality
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session, revoke

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
ROOT = Path(__file__).resolve().parents[3]
EXCLUSIONS = {
    "reviewed distribution": {"US_FED_RATE_PROBABILITY", "US_FED_RATE_PROBABILITY_ARCHIVE"},
    "selected VIX": {"VIX", "VIX_YAHOO_WS", "VIX_YAHOO_HISTORY"},
    "oil selection/retired history": {
        "WTI_BINANCE_PERP",
        "BRENT_BINANCE_PERP",
        "WTI_YAHOO_FUTURES_WS",
        "BRENT_YAHOO_FUTURES_WS",
        "WTI_YAHOO_FUTURES_HISTORY",
        "BRENT_YAHOO_FUTURES_HISTORY",
    },
    "reviewed/special panel": {
        "UST_2Y_TOSS",
        "PENTAGON_PIZZA_PIZZINT",
        "CNN_FEAR_GREED_CNN",
        "DRAM_DDR5_UDIMM_AUTO",
        "DRAM_DDR5_RDIMM_AUTO",
    },
    "structured equities": {
        "NVDA_FUNDAMENTALS",
        "QLD_FUNDAMENTALS",
        "NVDA_DAILY_OHLCV",
        "QLD_DAILY_OHLCV",
        "NVDA_REGULAR_PRICE",
        "QLD_REGULAR_PRICE",
    },
    "typed manual": {
        "EARNINGS_CONSENSUS",
        "EARNINGS_GUIDANCE_EXCEPTION",
        "US_EQUITY_WITCHING_VERIFY",
        "EXPIRATION_EXCEPTION",
        "ECONOMIC_FORECAST",
    },
}
REVOKED = "NASDAQ100_CME_NQ_YAHOO_DELAYED"


def scalar_series():
    entries = {sid: row for sid, row in catalog().items() if row.source_id != "fixture"}
    excluded = set().union(*EXCLUSIONS.values())
    assert excluded <= entries.keys()
    selected = {sid: entries[sid] for sid in sorted(entries.keys() - excluded)}
    assert selected.keys() <= {row.id for row in all_indicators()}
    assert all(row.unit not in {"typed", "mixed"} for row in selected.values())
    return selected


def test_scalar_browser_matrix_is_explicit():
    selected = scalar_series()
    assert REVOKED in selected
    assert len(selected) == 63
    assert len(set().union(*EXCLUSIONS.values())) == 27
    assert len({row.source_id for row in selected.values()}) == 19


def test_history_db_error_diagnostic_is_bounded(monkeypatch, caplog):
    monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", "fixture-only")
    monkeypatch.setattr(authorized_market_api, "identity_dsn", lambda: "fixture-only")

    def failed(*args, **kwargs):
        raise psycopg.OperationalError("connection reset (10054) secret fixture text")

    monkeypatch.setattr(authorized_market_api.psycopg, "connect", failed)
    with pytest.raises(HTTPException) as error:
        authorized_market_api.list_authorized_market_observations(
            "VIX", Request({"type": "http"}), None, None, 1
        )
    assert error.value.status_code == 503
    assert error.value.detail == "read-only market authority unavailable"
    assert "history authority failure stage=identity code=winsock_10054" in caplog.text
    assert "secret fixture text" not in caplog.text


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_R15_POPULATED_BROWSER") != "1",
    reason="explicit disposable populated-browser opt-in",
)
def test_populated_scalar_browser_revision_pit_and_revocation(monkeypatch, tmp_path):
    web = ROOT / "apps/web"
    assert (web / "dist/index.html").is_file(), "run pnpm --dir apps/web build first"
    # Never inherit operating identity, DSN or external-collector approvals.
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    selected = scalar_series()
    sources = sorted({row.source_id for row in selected.values()})
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, ROOT / "apps/backend/alembic.ini")

        def dsn(db, suffix):
            role = db + "_" + suffix
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=role, password=passwords[role]
            )

        market = dsn("autoaxe_market", "runtime")
        reader = dsn("autoaxe_market", "read")
        app = dsn("autoaxe_app", "runtime")
        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|r15-scalar-owner", issuer + "|other"
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            expiry = conn.execute("SELECT clock_timestamp()").fetchone()[0] + timedelta(hours=1)
            sid, _ = create_session(conn, owner, issuer, expiry)
            other_sid, _ = create_session(conn, other, issuer, expiry)

        def grant(source, approved=True):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    source,
                    approved=approved,
                    fetch=approved,
                    storage=approved,
                    redistribution=False,
                    trading=False,
                    evidence="disposable synthetic R15 scalar read test only",
                )

        for source in sources:
            grant(source)
        with psycopg.connect(reader) as conn:
            now = min(datetime.now(UTC), conn.execute("SELECT clock_timestamp()").fetchone()[0])
        at = now - timedelta(minutes=20)
        initial = {}
        revision = {}
        for index, (series_id, row) in enumerate(selected.items(), 1):
            manual = row.source_id.startswith("manual:")
            quality = Quality.MANUAL_UNVERIFIED if manual else Quality.VALID
            # Distinct decimal values per series/round; no financial meaning.
            value = str(1000 + index) if row.unit == "shares" else f"{index}.125"
            updated = str(2000 + index) if row.unit == "shares" else f"{index}.625"
            initial[series_id] = Candidate(
                series_id,
                "r15-scalar-fixture",
                value,
                None if manual else at,
                at,
                at,
                quality,
                {},
                row.mapping_version,
            )
            revision[series_id] = replace(initial[series_id], value=updated)

        def write(candidates, expected_revision):
            # Single atomic transaction: the replay must cover every series.
            with psycopg.connect(market) as conn:
                for candidate in candidates.values():
                    _, rev, inserted = ingest(conn, candidate)
                    assert (rev, inserted) == (expected_revision, True), candidate.series_id
                    assert ingest(conn, candidate)[1:] == (rev, False)
            print(
                f"R15_SCALAR_COMMITTED version={expected_revision} n={len(candidates)}", flush=True
            )

        expected = [
            {
                "id": series_id,
                "source": row.source_id,
                "unit": row.unit,
                "first": initial[series_id].value,
                "second": revision[series_id].value,
                "quality": (
                    "manual_unverified"
                    if row.source_id.startswith("manual:")
                    else "stale"
                    if row.ttl is not None
                    else "valid"
                ),
            }
            for series_id, row in selected.items()
        ]
        _, certfile, keyfile, *_ = broker_certificates(tmp_path)
        cert = x509.load_pem_x509_certificate(certfile.read_bytes())
        spki = base64.b64encode(
            hashlib.sha256(
                cert.public_key().public_bytes(
                    serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
                )
            ).digest()
        ).decode()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            origin = f"https://127.0.0.1:{sock.getsockname()[1]}"
            monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", origin)
            api = create_app()
            api.mount("/", StaticFiles(directory=web / "dist", html=True))
            server = uvicorn.Server(
                uvicorn.Config(
                    api,
                    log_level="error",
                    access_log=False,
                    lifespan="off",
                    ssl_certfile=str(certfile),
                    ssl_keyfile=str(keyfile),
                    timeout_graceful_shutdown=3,
                )
            )
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            proc = None
            try:
                for _ in range(100):
                    if server.started:
                        break
                    time.sleep(0.1)
                else:
                    pytest.fail("disposable HTTPS server not ready")
                proc = subprocess.Popen(
                    ["node", "tests/r15-populated-scalar.mjs"],
                    cwd=web,
                    env={k: v for k, v in os.environ.items() if not k.startswith("AUTOAXE_")},
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                assert proc.stdin and proc.stdout and proc.stderr
                output = queue.Queue()
                errors = []

                def read_output():
                    for line in proc.stdout:
                        output.put(line.strip())
                    output.put(None)

                def read_errors():
                    for line in proc.stderr:
                        errors.append(line)

                threading.Thread(target=read_output, daemon=True).start()
                threading.Thread(target=read_errors, daemon=True).start()
                proc.stdin.write(
                    json.dumps(
                        {
                            "origin": origin,
                            "sid": sid,
                            "other": other_sid,
                            "spki": spki,
                            "series": expected,
                            "logicalCount": len(all_indicators()),
                            "revokedId": REVOKED,
                        }
                    )
                    + "\n"
                )
                proc.stdin.flush()

                def stage(name):
                    try:
                        actual = output.get(timeout=120)
                    except queue.Empty:
                        pytest.fail(f"browser stage timeout: {name}")
                    assert actual == name, (
                        f"expected {name}, got {actual}; {''.join(errors)[-3000:]}"
                    )
                    print("R15_SCALAR_BROWSER " + name, flush=True)

                def advance():
                    proc.stdin.write("continue\n")
                    proc.stdin.flush()

                stage("EMPTY_AND_DENIED")
                write(initial, 1)
                advance()
                stage("FIRST_VISIBLE")
                write(revision, 2)
                advance()
                stage("REVISED_AND_PIT")
                grant(selected[REVOKED].source_id, False)
                advance()
                stage("SOURCE_REVOKED")
                with psycopg.connect(app) as conn:
                    revoke(conn, sid)
                advance()
                stage("SESSION_REVOKED")
                proc.stdin.close()
                assert proc.wait(timeout=15) == 0
            finally:
                if proc is not None and proc.poll() is None:
                    if proc.stdin and not proc.stdin.closed:
                        proc.stdin.close()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.terminate()
                        proc.wait(timeout=10)
                server.should_exit = True
                thread.join(timeout=10)
                assert not thread.is_alive()

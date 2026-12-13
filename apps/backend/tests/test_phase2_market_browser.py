"""Opt-in multi-source mTLS -> reviewed ledger -> real HTTPS/SSE -> Chromium."""

import base64
import csv
import hashlib
import io
import json
import os
import queue
import secrets
import socket
import subprocess
import threading
import time
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path

import psycopg
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from starlette.staticfiles import StaticFiles
from test_scrape_broker_mtls import broker_certificates, running_broker
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import read_snapshot
from autoaxe.adapters.providers import normalize_treasury
from autoaxe.application import pizzint_poll
from autoaxe.application.market_worker import record_health
from autoaxe.application.pizzint_poll import poll_once
from autoaxe.application.scrape_broker import SERIES, promote_reviewed, schedule_due
from autoaxe.domain.catalog import catalog
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import (
    PermissionDenied,
    gate,
    ingest,
    select_two_year,
    set_permission,
)
from autoaxe.infrastructure.sessions import create_session, revoke

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
CNN = "CNN_FEAR_GREED_CNN"
ARCHIVE = "US_FED_RATE_PROBABILITY_ARCHIVE"
PIZZA = "PENTAGON_PIZZA_PIZZINT"
DRAM = ["DRAM_DDR5_UDIMM_AUTO", "DRAM_DDR5_RDIMM_AUTO"]
TOSS = "UST_2Y_TOSS"
TREASURY = "UST_2Y_TREASURY"


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE2_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_reviewed_collectors_native_sse_browser(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[3]
    web = root / "apps/web"
    scraper_python = Path(
        os.getenv("AUTOAXE_TEST_MARKET_SCRAPER_PYTHON")
        or root
        / (
            "apps/scraper/.venv/Scripts/python.exe"
            if os.name == "nt"
            else "apps/scraper/.venv/bin/python"
        )
    )
    assert scraper_python.is_file(), "scraper test virtualenv required"
    assert (web / "dist/index.html").is_file(), "run pnpm --dir apps/web build first"
    # Never inherit a real DB, IdP or egress grant from the developer shell.
    for key in list(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    monkeypatch.syspath_prepend(str(root / "apps/scraper/src"))
    worker = import_module("autoaxe_scraper.worker")
    transport = import_module("autoaxe_scraper.transport")
    cnn = import_module("autoaxe_scraper.cnn_graphs")
    archive = import_module("autoaxe_scraper.fedwatch_archive")
    secret = secrets.token_urlsafe(24)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secret, dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, root / "apps/backend/alembic.ini")

        def dsn(db, suffix="runtime"):
            user = db + "_" + suffix
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        market, app = dsn("autoaxe_market"), dsn("autoaxe_app")
        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|market-owner", issuer + "|other"
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", dsn("autoaxe_market", "read"))
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            expiry = datetime.now(UTC) + timedelta(minutes=30)
            sid, _ = create_session(conn, owner, issuer, expiry)
            other_sid, _ = create_session(conn, other, issuer, expiry)

        def permission(source, approved=True, interval=None):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    source,
                    approved=approved,
                    fetch=approved,
                    storage=approved,
                    evidence="disposable synthetic browser acceptance only",
                )
                if interval:
                    version = conn.execute(
                        "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                        (source,),
                    ).fetchone()[0]
                    conn.execute(
                        """INSERT INTO ops.scrape_adapter_grants
                        (source_id,permission_version,adapter_version,schema_version,
                         mapping_versions,interval_seconds,evidence_ref)
                        VALUES (%s,%s,1,1,%s,%s,'fixture adapter only')""",
                        (
                            source,
                            version,
                            Jsonb({s: catalog()[s].mapping_version for s in SERIES[source]}),
                            interval,
                        ),
                    )

        permission("cnn", interval=300)
        permission("cme_fedwatch_archive", interval=3600)
        permission("pizzint")
        permission("dramexchange", interval=86400)
        permission("toss", interval=900)
        permission("treasury")
        stamp = datetime.now(UTC) - timedelta(minutes=3)
        epoch = int(stamp.timestamp() * 1000)

        def cnn_wire(score, rating):
            raw = {
                "fear_and_greed": {
                    "score": score,
                    "rating": rating,
                    "timestamp": stamp.isoformat(),
                    **dict.fromkeys(cnn.COMPARISONS, 40.5),
                }
            }
            for key in cnn.BLOCKS:
                raw[key] = {
                    "timestamp": epoch,
                    "data": [
                        {
                            "x": epoch - i * 86400000,
                            "y": score if key == cnn.BLOCKS[0] else 123.456,
                            "rating": rating,
                        }
                        for i in range(2)
                    ],
                    **({} if key in cnn.MA else {"score": score, "rating": rating}),
                }
            return json.dumps(raw).encode()

        score, rating = 32, "fear"

        def cnn_fetch(*, permit):
            permit()
            candidate = transport.parse_cnn_json(cnn_wire(score, rating))
            permit()
            return candidate

        monkeypatch.setattr(worker, "fetch_cnn_fear_greed", cnn_fetch)
        history = io.StringIO()
        writer = csv.writer(history)
        writer.writerow(archive.HEADER)
        today = datetime.now(UTC).date()
        for index in range(8):
            meeting = today + timedelta(days=10 + 42 * index)
            for band, probability in (("375-400 (Current)", 93 - index), ("400-425", 7 + index)):
                writer.writerow([today, meeting, band, probability, "", "", "", "", "", "", ""])

        def archive_download(name, *, permit):
            permit()
            assert name == archive.HISTORY
            permit()
            return history.getvalue().encode()

        monkeypatch.setattr(archive, "download", archive_download)
        monkeypatch.setenv("AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_VERIFIED", "1")

        def pizza(level):
            # Synthetic input clock: avoid a future availability relative to the
            # disposable PostgreSQL snapshot when the Windows host runs ahead.
            # Do not modify production clocks or the SSE cutoff/replay checks.
            class FixtureClock(datetime):
                @classmethod
                def now(cls, tz=None):
                    with psycopg.connect(market) as conn:
                        db_now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
                    return min(datetime.now(UTC), db_now).astimezone(tz)

            def fetch(permit):
                permit()
                payload = transport.parse_pizzint_json(
                    json.dumps(
                        {
                            "success": True,
                            "defcon_level": level,
                            "timestamp": (FixtureClock.now(UTC) - timedelta(seconds=2)).isoformat(),
                        }
                    ).encode()
                )
                permit()
                return payload

            with monkeypatch.context() as patch:
                patch.setattr(pizzint_poll, "datetime", FixtureClock)
                assert poll_once(market, fetch) == "stored"

        def forbidden_fetch(permit):
            pytest.fail("DOUGHCON must not fetch outside its allowed slot")

        def capture(client, source):
            with psycopg.connect(market) as conn:
                assert schedule_due(conn, source) == "scheduled"
                version = conn.execute(
                    "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                    (source,),
                ).fetchone()[0]
            if source in {"dramexchange", "toss"}:
                subprocess.run(
                    [
                        str(scraper_python),
                        str(root / "apps/scraper/tests/market_worker_fixture.py"),
                        source,
                        str(port),
                        str(broker_dir),
                        str(version),
                    ],
                    env={k: v for k, v in os.environ.items() if not k.startswith("AUTOAXE_")},
                    check=True,
                    timeout=45,
                )
            else:
                assert worker.run_once(client, source) == "quarantined"
            with psycopg.connect(market) as conn:
                job, digest, submitted = conn.execute(
                    """SELECT j.id,r.result_hash,r.submitted_at FROM ops.scrape_jobs j
                    JOIN ops.scrape_results r ON r.job_id=j.id
                    WHERE j.source_id=%s AND j.status='quarantined'""",
                    (source,),
                ).fetchone()
                with pytest.raises(PermissionDenied, match="independent review"):
                    promote_reviewed(conn, str(job))
            return job, digest, submitted

        def review(source, capture):
            job, digest, submitted = capture
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                for _ in range(100):
                    reviewed = min(
                        conn.execute("SELECT clock_timestamp()").fetchone()[0], datetime.now(UTC)
                    )
                    if reviewed >= submitted:
                        break
                    time.sleep(0.1)
                else:
                    pytest.fail("fixture review clock skew")
                conn.execute(
                    """INSERT INTO ops.scrape_reviews
                    (job_id,result_hash,decision,reviewer_ref,evidence_ref,units,reviewed_at)
                    VALUES (%s,%s,'checked','fixture reviewer','synthetic only',%s,%s)""",
                    (job, digest, Jsonb({s: catalog()[s].unit for s in SERIES[source]}), reviewed),
                )
            with psycopg.connect(market) as conn:
                assert promote_reviewed(conn, str(job)) == "promoted"
                assert promote_reviewed(conn, str(job)) == "duplicate"

        broker_dir = tmp_path / "broker"
        broker_dir.mkdir()
        tls_dir = tmp_path / "https"
        tls_dir.mkdir()
        _, certfile, keyfile, *_ = broker_certificates(tls_dir)
        cert = x509.load_pem_x509_certificate(certfile.read_bytes())
        spki = base64.b64encode(
            hashlib.sha256(
                cert.public_key().public_bytes(
                    serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
                )
            ).digest()
        ).decode()
        with running_broker(broker_dir, market) as (_, cert, key, _, _, port):
            client = worker.TLSBroker(
                "127.0.0.1", port, str(broker_dir / "ca.pem"), str(cert), str(key)
            )
            first = capture(client, "cnn")
            archived = capture(client, "cme_fedwatch_archive")
            dram = capture(client, "dramexchange")
            toss = capture(client, "toss")
            with psycopg.connect(market) as conn:
                assert conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id=ANY(%s)",
                    ([CNN, ARCHIVE, PIZZA, *DRAM, TOSS],),
                ).fetchone() == (0,)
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
                thread = threading.Thread(
                    target=server.run, kwargs={"sockets": [sock]}, daemon=True
                )
                thread.start()
                proc = None
                try:
                    for _ in range(100):
                        if server.started:
                            break
                        time.sleep(0.1)
                    else:
                        pytest.fail("HTTPS fixture not ready")
                    # Credentials are passed solely by anonymous pipe, not command line or disk.
                    # No inherited Auto-Axe DB credentials in the browser process.
                    env = {k: v for k, v in os.environ.items() if not k.startswith("AUTOAXE_")}
                    proc = subprocess.Popen(
                        ["node", "tests/market-real.mjs"],
                        cwd=web,
                        env=env,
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
                        json.dumps({"origin": origin, "sid": sid, "other": other_sid, "spki": spki})
                        + "\n"
                    )
                    proc.stdin.flush()

                    def expect_stage(name):
                        try:
                            actual = output.get(timeout=40)
                        except queue.Empty:
                            pytest.fail(f"browser stage timeout: {name}")
                        assert actual == name, (
                            f"expected {name}, got {actual}; {''.join(errors)[:3000]}"
                        )
                        print("R15_SPECIAL_BROWSER", name, flush=True)

                    def advance():
                        proc.stdin.write("continue\n")
                        proc.stdin.flush()

                    expect_stage("QUARANTINE_HIDDEN")
                    baseline = read_snapshot(sid, "fixture-baseline", touch=False)
                    review("cnn", first)
                    review("cme_fedwatch_archive", archived)
                    review("dramexchange", dram)
                    review("toss", toss)
                    with psycopg.connect(market) as conn:
                        assert select_two_year(conn, datetime.now(UTC)) == (
                            TOSS,
                            "primary_recovered_or_healthy",
                        )
                    pizza(3)
                    assert poll_once(market, forbidden_fetch) == "not_due"
                    current = read_snapshot(sid, "fixture-replay", touch=False, previous=baseline)
                    assert current.replay == tuple(
                        (series, 1) for series in sorted([CNN, ARCHIVE, PIZZA, *DRAM, TOSS])
                    )
                    advance()
                    expect_stage("PROMOTED_VISIBLE")
                    path = "/api/v1/dashboard/authorized/"
                    expected = {
                        CNN: "32",
                        PIZZA: "3",
                        DRAM[0]: "12.5",
                        DRAM[1]: "22.5",
                        TOSS: "4.2",
                    }

                    def check_histories(values, cutoff=None):
                        with TestClient(create_app(), base_url="https://testserver") as bff:
                            bff.cookies.set("__Host-autoaxe-sid", sid)
                            for series, value in values.items():
                                params = {"as_of": cutoff.isoformat()} if cutoff else {}
                                response = bff.get(path + "market/" + series, params=params)
                                assert response.status_code == 200, series
                                body = response.json()
                                assert body["meta"]["unit"] == catalog()[series].unit
                                assert body["meta"]["source_id"] == catalog()[series].source_id
                                point = body["data"][0]
                                assert point["value"] == value, series
                                assert point["quality"] == (
                                    "manual_unverified" if series == PIZZA else "manual_checked"
                                )
                                if series in DRAM:
                                    assert point["unit_basis"] == "user_configured"
                                    assert point["source_unit_verified"] is False
                                if series == TOSS:
                                    assert point["source_event_at"] is None
                                before = bff.get(
                                    path + "market/" + series,
                                    params={"as_of": baseline.snapshot.meta.as_of.isoformat()},
                                )
                                assert before.status_code == 200 and before.json()["data"] == []
                            bff.cookies.set("__Host-autoaxe-sid", other_sid)
                            assert bff.get(path + "snapshot").json()["data"] == []
                            for series in values:
                                assert bff.get(path + "market/" + series).status_code == 403
                            assert bff.get(path + "cnn").status_code == 403

                    check_histories(expected)
                    with psycopg.connect(market) as conn:
                        for series in expected:
                            for action in ("trading", "redistribution"):
                                with pytest.raises(PermissionDenied):
                                    gate(conn, series, action)
                        assert conn.execute(
                            "SELECT metadata FROM market.observations WHERE series_id=%s", (PIZZA,)
                        ).fetchall() == [({},)]
                    with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                        conn.execute(
                            "UPDATE ops.scrape_schedule SET next_due_at=clock_timestamp()"
                            "-interval '1 second' WHERE source_id='cnn'"
                        )
                        conn.execute(
                            "UPDATE ops.poll_slots SET last_enqueued_at=clock_timestamp()"
                            "-interval '301 seconds' WHERE series_id=%s",
                            (PIZZA,),
                        )
                    score, rating = 65, "greed"
                    review("cnn", capture(client, "cnn"))
                    pizza(4)
                    with psycopg.connect(market) as conn:
                        assert conn.execute(
                            "SELECT revision FROM market.observations WHERE series_id=%s"
                            " ORDER BY revision",
                            (CNN,),
                        ).fetchall() == [(1,), (2,)]
                        assert conn.execute(
                            "SELECT count(*) FROM ops.scrape_promotions"
                        ).fetchone() == (5,)
                    advance()
                    expect_stage("REVISED_VISIBLE")
                    check_histories(expected, current.snapshot.meta.as_of)
                    with TestClient(create_app(), base_url="https://testserver") as bff:
                        bff.cookies.set("__Host-autoaxe-sid", sid)
                        for cutoff, score_expected in (
                            (current.snapshot.meta.as_of, "32"),
                            (None, "65"),
                        ):
                            response = bff.get(
                                path + "cnn", params={"as_of": cutoff.isoformat()} if cutoff else {}
                            )
                            assert response.status_code == 200
                            body = response.json()
                            assert (
                                body["current"]["score"] == score_expected
                                and len(body["graphs"]) == 17
                            )
                            assert all(
                                p["value"] == score_expected for p in body["graphs"][cnn.BLOCKS[0]]
                            )
                        before = bff.get(
                            path + "cnn", params={"as_of": baseline.snapshot.meta.as_of.isoformat()}
                        )
                        assert (
                            before.status_code == 200
                            and before.json()["current"] is None
                            and before.json()["graphs"] == {}
                        )
                    # Official daily fallback is separate from the reviewed Toss
                    # receipt; populate via the real Treasury XML normalizer.
                    with psycopg.connect(market) as conn:
                        now = min(
                            datetime.now(UTC),
                            conn.execute("SELECT clock_timestamp()").fetchone()[0],
                        )
                        xml = (
                            '<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
                            f"<NEW_DATE>{today - timedelta(days=2)}</NEW_DATE>"
                            "<BC_2YEAR>4.1</BC_2YEAR></entry></feed>"
                        ).encode()
                        daily = next(
                            c for c in normalize_treasury(xml, now) if c.series_id == TREASURY
                        )
                        assert ingest(conn, daily)[1:] == (1, True)
                        record_health(conn, TREASURY, "healthy", "fixture daily")
                        assert select_two_year(conn, now)[0] == TOSS
                        record_health(conn, TOSS, "blocked", "http_429")
                        assert select_two_year(conn, now)[0] == TREASURY
                    advance()
                    expect_stage("TOSS_FALLBACK")
                    with psycopg.connect(market) as conn:
                        record_health(
                            conn, TOSS, "manual_required", "scrape_manually_checked_nontrading"
                        )
                        assert select_two_year(conn, datetime.now(UTC))[0] == TOSS
                    advance()
                    expect_stage("TOSS_RECOVERED")
                    permission("cnn", approved=False)
                    advance()
                    expect_stage("SOURCE_REVOKED")
                    for source in ("pizzint", "dramexchange", "toss", "treasury"):
                        permission(source, approved=False)
                    assert poll_once(market, forbidden_fetch) == "permission_required"
                    advance()
                    expect_stage("SPECIAL_REVOKED")
                    with TestClient(create_app(), base_url="https://testserver") as bff:
                        bff.cookies.set("__Host-autoaxe-sid", sid)
                        for series in (*expected, TREASURY):
                            assert bff.get(path + "market/" + series).status_code == 403
                    with psycopg.connect(app) as conn:
                        revoke(conn, sid)
                    advance()
                    expect_stage("SESSION_REVOKED")
                    proc.stdin.close()
                    assert proc.wait(timeout=15) == 0
                finally:
                    if proc is not None and proc.poll() is None:
                        proc.terminate()
                        proc.wait(timeout=10)
                    server.should_exit = True
                    thread.join(timeout=10)
                    assert not thread.is_alive()

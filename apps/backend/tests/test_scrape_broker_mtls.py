import csv
import hashlib
import http.client
import io
import ipaddress
import json
import os
import secrets
import socket
import ssl
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path

import psycopg
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from testcontainers.postgres import PostgresContainer

from autoaxe.application.scrape_broker import archive_needed, promote_reviewed, schedule_due
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.fedwatch_status import status as fedwatch_status
from autoaxe.entrypoints.scrape_broker import validate_candidates
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session, revoke


def test_candidate_schema_rejects_unrelated_and_trade_fields(cnn_details):
    stamp = (datetime.now(UTC) - timedelta(seconds=10)).isoformat()
    candidate = {
        "series_id": "CNN_FEAR_GREED_CNN",
        "value": "12",
        "category": "Fear",
        "source_event_at": stamp,
        "quality": "manual_review_required",
        "automated_trading_allowed": False,
        "details": cnn_details(stamp),
    }
    validate_candidates("cnn", [candidate])
    for bad in (
        candidate | {"raw_html": "untrusted"},
        candidate | {"automated_trading_allowed": True},
        candidate | {"value": "NaN"},
        candidate | {"series_id": "UST_2Y_NAVER"},
    ):
        with pytest.raises(ValueError):
            validate_candidates("cnn", [bad])


def broker_certificates(tmp_path):
    now = datetime.now(UTC)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "offline-test-ca")])

    def builder(name, issuer, key):
        return (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=2))
            .not_valid_after(now + timedelta(hours=1))
        )

    ca = (
        builder(ca_name, ca_name, ca_key)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    ca_path = tmp_path / "ca.pem"
    ca_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))

    def issue(name, server=False):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        leaf = builder(subject, ca_name, key).add_extension(
            x509.ExtendedKeyUsage(
                [ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH]
            ),
            critical=False,
        )
        if server:
            leaf = leaf.add_extension(
                x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                critical=False,
            )
        cert = leaf.sign(ca_key, hashes.SHA256())
        cert_path, key_path = tmp_path / f"{name}.pem", tmp_path / f"{name}.key"
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return (
            cert_path,
            key_path,
            hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest(),
        )

    server_cert, server_key, _ = issue("broker", server=True)
    worker_cert, worker_key, pin = issue("worker")
    other_cert, other_key, _ = issue("other")
    return ca_path, server_cert, server_key, worker_cert, worker_key, pin, other_cert, other_key


@contextmanager
def running_broker(tmp_path, market_dsn=None):
    ca_path, server_cert, server_key, worker_cert, worker_key, pin, other_cert, other_key = (
        broker_certificates(tmp_path)
    )
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    env = os.environ.copy()
    env.pop("AUTOAXE_SCRAPE_BROKER_MARKET_DSN", None)
    if market_dsn is not None:
        env["AUTOAXE_SCRAPE_BROKER_MARKET_DSN"] = market_dsn
    env.update(
        {
            "AUTOAXE_SCRAPE_BROKER_HOST": "127.0.0.1",
            "AUTOAXE_SCRAPE_BROKER_PORT": str(port),
            "AUTOAXE_SCRAPE_BROKER_CERT": str(server_cert),
            "AUTOAXE_SCRAPE_BROKER_KEY": str(server_key),
            "AUTOAXE_SCRAPE_BROKER_CLIENT_CA": str(ca_path),
            "AUTOAXE_SCRAPER_CERT_SHA256": pin,
        }
    )

    def request(cert=None, key=None, body=None, suffix="/claim"):
        ctx = ssl.create_default_context(cafile=str(ca_path))
        if cert:
            ctx.load_cert_chain(str(cert), str(key))
        conn = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=2)
        try:
            conn.request(
                "POST",
                "/internal/v1/scrape/jobs" + suffix,
                body=body if body is not None else json.dumps({"source_id": "pizzint"}),
                headers={"Content-Type": "application/json", "X-Client-Certificate": pin},
            )
            response = conn.getresponse()
            raw = response.read()
            return response.status, raw
        finally:
            conn.close()

    proc = subprocess.Popen(
        [sys.executable, "-m", "autoaxe.entrypoints.scrape_broker"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(80):
            if proc.poll() is not None:
                pytest.fail("broker exited during startup")
            try:
                status = request(worker_cert, worker_key)
            except (ConnectionRefusedError, TimeoutError):
                time.sleep(0.1)
                continue
            break
        else:
            pytest.fail("broker did not start")
        # Actual authenticated identity passes to source guard (no DB/provider call).
        assert status[0] == 403
        yield request, worker_cert, worker_key, other_cert, other_key, port
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_actual_mtls_peer_pin_and_body_limit(tmp_path):
    with running_broker(tmp_path) as (request, worker_cert, worker_key, other_cert, other_key, _):
        with pytest.raises((OSError, http.client.HTTPException)):
            request()  # no certificate, forged header cannot establish mTLS
        with pytest.raises((OSError, http.client.HTTPException)):
            request(other_cert, other_key)  # trusted CA, wrong leaf pin
        assert request(worker_cert, worker_key, b"X" * 262_145)[0] == 413


@pytest.mark.integration
@pytest.mark.parametrize(
    "browser_e2e",
    [
        False,
        pytest.param(
            True,
            marks=pytest.mark.skipif(
                not os.environ.get("AUTOAXE_TEST_FEDWATCH_BROWSER_PYTHON"),
                reason="explicit local Chromium integration opt-in",
            ),
        ),
    ],
)
def test_fedwatch_archive_real_mtls_to_disposable_db(tmp_path, monkeypatch, browser_e2e):
    """Exercise the actual HTTPS broker and database, with no external requests."""
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    image = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
    secret = secrets.token_urlsafe(24)
    source = "cme_fedwatch_archive"
    sid = "US_FED_RATE_PROBABILITY_ARCHIVE"
    with PostgresContainer(
        image, username="fixture_admin", password=secret, dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")
        market = psycopg.conninfo.make_conninfo(
            **opts,
            dbname="autoaxe_market",
            user="autoaxe_market_runtime",
            password=passwords["autoaxe_market_runtime"],
        )
        with running_broker(tmp_path, market) as (request, cert, key, _, _, port):

            def post(suffix, payload, expected=200):
                status, raw = request(cert, key, json.dumps(payload), suffix)
                assert status == expected
                return json.loads(raw)

            post("/claim", {"source_id": source}, 403)
            # This grant is restricted to this temporary DB and synthetic data.
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    source,
                    approved=True,
                    evidence="synthetic mTLS test only",
                    fetch=True,
                    storage=True,
                    trading=False,
                )
                version = conn.execute(
                    "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                    (source,),
                ).fetchone()[0]
                conn.execute(
                    """INSERT INTO ops.scrape_adapter_grants
                    (source_id,permission_version,adapter_version,schema_version,
                     mapping_versions,interval_seconds,evidence_ref)
                    VALUES (%s,%s,1,1,%s,3600,'synthetic mTLS test only')""",
                    (source, version, Jsonb({sid: 1})),
                )
            assert post("/claim", {"source_id": source}) is None
            primary_source = "cme_fedwatch"
            primary_sid = "US_FED_RATE_PROBABILITY"
            primary_version = None

            def run_primary(mode):
                # The child is the real scraper worker with a loopback-only
                # synthetic HTTPS origin, never the live CME server.
                script = (
                    Path(__file__).resolve().parents[2]
                    / "scraper"
                    / "tests"
                    / "fedwatch_worker_fixture.py"
                )
                python = os.environ["AUTOAXE_TEST_FEDWATCH_BROWSER_PYTHON"]
                env = {k: v for k, v in os.environ.items() if not k.startswith("AUTOAXE_")}
                subprocess.run(
                    [python, str(script), mode, str(port), str(tmp_path), str(primary_version)],
                    env=env,
                    check=True,
                    timeout=150,
                )

            if browser_e2e:
                with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                    set_permission(
                        conn,
                        primary_source,
                        approved=True,
                        evidence="synthetic browser only",
                        fetch=True,
                        storage=True,
                        trading=False,
                    )
                    primary_version = conn.execute(
                        "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                        (primary_source,),
                    ).fetchone()[0]
                    conn.execute(
                        """INSERT INTO ops.scrape_adapter_grants
                        (source_id,permission_version,adapter_version,schema_version,
                         mapping_versions,interval_seconds,evidence_ref)
                        VALUES (%s,%s,1,1,%s,900,'synthetic browser only')""",
                        (primary_source, primary_version, Jsonb({primary_sid: 1})),
                    )
                with psycopg.connect(market) as conn:
                    assert schedule_due(conn, source) == "not_due"
                    assert schedule_due(conn, primary_source) == "scheduled"
                run_primary("rate_limit")
                with psycopg.connect(market) as conn:
                    circuit = conn.execute(
                        """SELECT reason,retry_at>=clock_timestamp()+interval '29 minutes'
                           FROM ops.poll_circuits WHERE source_id=%s""",
                        (primary_source,),
                    ).fetchone()
                    assert circuit == ("http_429", True)
                    assert archive_needed(conn)
            with psycopg.connect(market) as conn:
                assert schedule_due(conn, source) == "scheduled"
            job = post("/claim", {"source_id": source})
            assert job["source_id"] == source and job["permission_version"] == version
            credentials = {k: job[k] for k in ("job_nonce", "lease_token")}
            prefix = "/" + job["job_id"]
            assert post(prefix + "/heartbeat", credentials) == {"status": "leased"}
            today = datetime.now(UTC).date()
            candidate = {
                "series_id": sid,
                "value": "7",
                "source_event_at": None,
                "quality": "manual_review_required",
                "automated_trading_allowed": False,
                "details": {
                    "snapshot_date": today.isoformat(),
                    "archive_format": "json",
                    "current_lower_bp": 375,
                    "current_upper_bp": 400,
                    "meetings": [
                        {
                            "meeting_date": (today + timedelta(days=10)).isoformat(),
                            "probabilities": [
                                {"lower_bp": 375, "upper_bp": 400, "probability": "93"},
                                {"lower_bp": 400, "upper_bp": 425, "probability": "7"},
                            ],
                        }
                    ],
                },
            }
            payload = {
                **credentials,
                "source_id": source,
                "adapter_version": 1,
                "candidates": [candidate],
            }
            assert post(prefix + "/result", payload) == {"status": "quarantined"}
            assert post(prefix + "/result", payload) == {"status": "duplicate"}
            with psycopg.connect(market) as conn:
                row = conn.execute(
                    "SELECT review_status,payload FROM ops.scrape_results WHERE job_id=%s",
                    (job["job_id"],),
                ).fetchone()
                assert row[0] == "quarantined" and row[1]["candidates"] == [candidate]

            # Reuse the actual isolated worker implementation, not a hand-built
            # broker result. Only the upstream bytes are synthetic.
            scraper_src = Path(__file__).resolve().parents[2] / "scraper" / "src"
            monkeypatch.syspath_prepend(str(scraper_src))
            archive = import_module("autoaxe_scraper.fedwatch_archive")
            worker = import_module("autoaxe_scraper.worker")
            history = io.StringIO()
            writer = csv.writer(history)
            writer.writerow(archive.HEADER)
            meetings = []
            for index in range(8):
                meeting_date = today + timedelta(days=10 + 42 * index)
                bands = [("375-400 (Current)", 93 - index), ("400-425", 7 + index)]
                for band, p in bands:
                    writer.writerow([today, meeting_date, band, p, "", "", "", "", "", "", ""])
                meetings.append(
                    {
                        "meeting_date": meeting_date.isoformat(),
                        "rate_probabilities": [{"range": band, "now": p} for band, p in bands],
                    }
                )
            daily = json.dumps(
                {
                    "snapshot_date": today.isoformat(),
                    "source_url": archive.ORIGIN,
                    "num_meetings": len(meetings),
                    "meetings": meetings,
                }
            ).encode()
            downloads = []

            def offline_download(name, *, permit):
                permit()
                downloads.append(name)
                if name == archive.HISTORY:
                    raw = history.getvalue().encode()
                else:
                    assert name == f"daily/{today}.json"
                    raw = daily
                permit()
                return raw

            monkeypatch.setattr(archive, "download", offline_download)
            monkeypatch.setenv("AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_VERIFIED", "1")
            # Move only the disposable test schedule, not a production clock.
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.scrape_schedule SET next_due_at="
                    "clock_timestamp()-interval '1 second'"
                    " WHERE source_id=%s",
                    (source,),
                )
            with psycopg.connect(market) as conn:
                assert schedule_due(conn, source) == "scheduled"
            client = worker.TLSBroker(
                "127.0.0.1", port, str(tmp_path / "ca.pem"), str(cert), str(key)
            )
            assert worker.run_once(client, source) == "quarantined"
            assert downloads == [archive.HISTORY]
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                job_id, digest, submitted, payload = conn.execute(
                    """SELECT j.id,r.result_hash,r.submitted_at,r.payload
                       FROM ops.scrape_jobs j JOIN ops.scrape_results r ON j.id=r.job_id
                       WHERE j.source_id=%s AND j.id<>%s ORDER BY j.created_at DESC LIMIT 1""",
                    (source, job["job_id"]),
                ).fetchone()
                assert len(payload["candidates"][0]["details"]["meetings"]) == 8
                # Explicit fixture-only reviewer, independent from worker.
                # The DB clock and Windows host clock can differ slightly.
                # Do not create a review which is in the future for the BFF.
                for _ in range(100):
                    db_now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
                    reviewed = min(db_now, datetime.now(UTC))
                    if reviewed >= submitted:
                        break
                    time.sleep(0.1)
                else:
                    pytest.fail("disposable database and host clocks disagree")
                conn.execute(
                    """INSERT INTO ops.scrape_reviews
                       (job_id,result_hash,decision,reviewer_ref,evidence_ref,units,reviewed_at)
                       VALUES (%s,%s,'checked','fixture reviewer','synthetic data only',%s,%s)""",
                    (job_id, digest, Jsonb({sid: "percent"}), reviewed),
                )
            with psycopg.connect(market) as conn:
                assert promote_reviewed(conn, str(job_id)) == "promoted"
                assert promote_reviewed(conn, str(job_id)) == "duplicate"
            if browser_e2e:
                # Advance only the synthetic cooldown and schedule in the
                # disposable DB. Never reset a production provider circuit.
                with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                    conn.execute(
                        "UPDATE ops.poll_circuits SET retry_at="
                        "clock_timestamp()-interval '1 second'"
                        " WHERE source_id=%s",
                        (primary_source,),
                    )
                    conn.execute(
                        "UPDATE ops.scrape_schedule SET next_due_at="
                        "clock_timestamp()-interval '1 second' WHERE source_id=%s",
                        (primary_source,),
                    )
                with psycopg.connect(market) as conn:
                    assert schedule_due(conn, primary_source) == "scheduled"
                run_primary("ok")
                with psycopg.connect(market) as conn:
                    assert archive_needed(conn)
                with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                    primary_job, digest, submitted, payload = conn.execute(
                        """SELECT j.id,r.result_hash,r.submitted_at,r.payload
                           FROM ops.scrape_jobs j JOIN ops.scrape_results r ON r.job_id=j.id
                           WHERE j.source_id=%s AND j.status='quarantined'""",
                        (primary_source,),
                    ).fetchone()
                    assert len(payload["candidates"][0]["details"]["meetings"]) == 8
                    for _ in range(100):
                        db_now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
                        reviewed = min(db_now, datetime.now(UTC))
                        if reviewed >= submitted:
                            break
                        time.sleep(0.1)
                    else:
                        pytest.fail("disposable database and host clocks disagree")
                    conn.execute(
                        """INSERT INTO ops.scrape_reviews
                        (job_id,result_hash,decision,reviewer_ref,evidence_ref,units,reviewed_at)
                        VALUES (%s,%s,'checked','fixture reviewer','synthetic data only',%s,%s)""",
                        (primary_job, digest, Jsonb({primary_sid: "percent"}), reviewed),
                    )
                with psycopg.connect(market) as conn:
                    assert promote_reviewed(conn, str(primary_job)) == "promoted"
                    assert not archive_needed(conn)
                    assert schedule_due(conn, source) == "not_due"
                with psycopg.connect(market) as conn:
                    report = fedwatch_status(conn)
                    assert all(
                        item["latest_checked_receipt"]["integrity_verified"]
                        for item in report["sources"]
                    )
            app_dsn = psycopg.conninfo.make_conninfo(
                **opts,
                dbname="autoaxe_app",
                user="autoaxe_app_runtime",
                password=passwords["autoaxe_app_runtime"],
            )
            read_dsn = psycopg.conninfo.make_conninfo(
                **opts,
                dbname="autoaxe_market",
                user="autoaxe_market_read",
                password=passwords["autoaxe_market_read"],
            )
            issuer = "https://idp.example.test/realms/fixture"
            owner = issuer + "|fixture-owner"
            with psycopg.connect(admin, dbname="autoaxe_app") as conn:
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes)"
                    " VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (owner,),
                )
            with psycopg.connect(app_dsn) as conn:
                session, _ = create_session(
                    conn,
                    owner,
                    issuer,
                    datetime.now(UTC) + timedelta(hours=1),
                )
            monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
            monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app_dsn)
            monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", read_dsn)
            path = "/api/v1/dashboard/authorized/market/" + sid
            with TestClient(create_app(), base_url="https://testserver") as api:
                assert api.get(path).status_code == 401
                api.cookies.set("__Host-autoaxe-sid", session)
                result = api.get(path)
                assert result.status_code == 200
                point = result.json()["data"][0]
                assert point["source_event_at"] is None
                assert point["fedwatch"]["snapshot_date"] == today.isoformat()
                assert len(point["fedwatch"]["meetings"]) == 8
                assert point["fedwatch"]["meetings"][0]["hike"] == "7"
                if browser_e2e:
                    direct = api.get("/api/v1/dashboard/authorized/market/" + primary_sid)
                    assert direct.status_code == 200
                    direct_point = direct.json()["data"][0]
                    assert direct_point["source_event_at"] is None
                    assert direct_point["fedwatch"]["snapshot_date"] is None
                    assert direct_point["fedwatch"]["captured_at"] is not None
                    assert datetime.fromisoformat(
                        direct_point["fedwatch"]["captured_at"]
                    ) <= datetime.fromisoformat(direct_point["received_at"])
                    assert len(direct_point["fedwatch"]["meetings"]) == 8
                    assert direct_point["fedwatch"]["meetings"][0]["hike"] == "7"
                with psycopg.connect(app_dsn) as conn:
                    revoke(conn, session)
                assert api.get(path).status_code == 401


@pytest.mark.integration
def test_cnn_worker_mtls_to_reviewed_graphs_and_bff(tmp_path, monkeypatch):
    """Real mTLS broker + isolated worker, offline CNN wire bytes, DB and BFF."""
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    image = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
    secret = secrets.token_urlsafe(24)
    with PostgresContainer(
        image, username="fixture_admin", password=secret, dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(database, role):
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=database, user=role, password=passwords[role]
            )

        market = dsn("autoaxe_market", "autoaxe_market_runtime")
        read = dsn("autoaxe_market", "autoaxe_market_read")
        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "cnn",
                approved=True,
                evidence="synthetic CNN mTLS fixture",
                fetch=True,
                storage=True,
                redistribution=False,
                trading=False,
            )
            version = conn.execute(
                "SELECT permission_version FROM catalog.source_registry WHERE source_id='cnn'"
            ).fetchone()[0]
            conn.execute(
                """INSERT INTO ops.scrape_adapter_grants
                (source_id,permission_version,adapter_version,schema_version,
                mapping_versions,interval_seconds,evidence_ref)
                VALUES ('cnn',%s,1,1,%s,300,'synthetic CNN mTLS fixture')""",
                (version, Jsonb({"CNN_FEAR_GREED_CNN": 1})),
            )
        with psycopg.connect(market) as conn:
            assert schedule_due(conn, "cnn") == "scheduled"

        scraper_src = Path(__file__).resolve().parents[2] / "scraper" / "src"
        monkeypatch.syspath_prepend(str(scraper_src))
        worker = import_module("autoaxe_scraper.worker")
        cnn = import_module("autoaxe_scraper.cnn_graphs")
        transport = import_module("autoaxe_scraper.transport")
        stamp = datetime.now(UTC) - timedelta(minutes=2)
        epoch = int(stamp.timestamp() * 1000)
        raw = {
            "fear_and_greed": {
                "score": 32,
                "rating": "fear",
                "timestamp": stamp.isoformat(),
                **dict.fromkeys(cnn.COMPARISONS, 40.5),
            }
        }
        for key in cnn.BLOCKS:
            raw[key] = {
                "timestamp": epoch,
                "data": [
                    {
                        "x": epoch - i * 86_400_000,
                        "y": 32 if key == cnn.BLOCKS[0] else 123.456,
                        "rating": "fear",
                    }
                    for i in range(2)
                ],
                **({} if key in cnn.MA else {"score": 32, "rating": "fear"}),
            }
        wire = json.dumps(raw).encode()

        def offline_fetch(*, permit):
            permit()
            parsed = transport.parse_cnn_json(wire)
            permit()
            return parsed

        monkeypatch.setattr(worker, "fetch_cnn_fear_greed", offline_fetch)
        with running_broker(tmp_path, market) as (_, cert, key, _, _, port):
            broker = worker.TLSBroker(
                "127.0.0.1", port, str(tmp_path / "ca.pem"), str(cert), str(key)
            )
            assert worker.run_once(broker, "cnn") == "quarantined"
            with psycopg.connect(market) as conn:
                row = conn.execute(
                    """SELECT j.id,r.result_hash,r.submitted_at FROM ops.scrape_jobs j
                    JOIN ops.scrape_results r ON r.job_id=j.id
                    WHERE j.source_id='cnn' AND j.status='quarantined'"""
                ).fetchone()
                assert row is not None
                assert conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id='CNN_FEAR_GREED_CNN'"
                ).fetchone() == (0,)
            job_id, digest, submitted = row
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                for _ in range(60):
                    reviewed = min(
                        conn.execute("SELECT clock_timestamp()").fetchone()[0], datetime.now(UTC)
                    )
                    if reviewed >= submitted:
                        break
                    time.sleep(0.1)
                else:
                    pytest.fail("fixture reviewer clock skew")
                conn.execute(
                    """INSERT INTO ops.scrape_reviews
                    (job_id,result_hash,decision,reviewer_ref,evidence_ref,units,reviewed_at)
                    VALUES (%s,%s,'checked','synthetic reviewer','fixture only',%s,%s)""",
                    (job_id, digest, Jsonb({"CNN_FEAR_GREED_CNN": "index"}), reviewed),
                )
            with psycopg.connect(market) as conn:
                assert promote_reviewed(conn, str(job_id)) == "promoted"
                assert conn.execute(
                    "SELECT count(*) FROM indicators.cnn_graph_points"
                ).fetchone() == (27,)

            # A real HTTP 418 was observed from the fixed CNN JSON endpoint.
            # Ensure the worker records the failure through mTLS while keeping
            # previously published readings and preventing automatic retries.
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.scrape_schedule SET "
                    "next_due_at=clock_timestamp()-interval '1 second' "
                    "WHERE source_id='cnn'"
                )
            with psycopg.connect(market) as conn:
                assert schedule_due(conn, "cnn") == "scheduled"

            def rejected_fetch(*, permit):
                permit()
                raise worker.ProviderHTTPError(418, None)

            monkeypatch.setattr(worker, "fetch_cnn_fear_greed", rejected_fetch)
            assert worker.run_once(broker, "cnn") == "failed"
            with psycopg.connect(market) as conn:
                assert conn.execute(
                    "SELECT blocked,retry_at,reason FROM ops.poll_circuits WHERE source_id='cnn'"
                ).fetchone() == (True, None, "http_418")
                assert conn.execute(
                    "SELECT status,reason FROM ops.collector_health "
                    "WHERE series_id='CNN_FEAR_GREED_CNN'"
                ).fetchone() == ("blocked", "http_418")
                assert schedule_due(conn, "cnn") == "blocked"
                assert conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id='CNN_FEAR_GREED_CNN'"
                ).fetchone() == (1,)
                assert conn.execute(
                    "SELECT count(*) FROM indicators.cnn_graph_points"
                ).fetchone() == (27,)

        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|cnn-owner"
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                """INSERT INTO identity.user_grants(subject_ref,role,scopes)
                VALUES (%s,'viewer','["indicators:read"]'::jsonb)""",
                (owner,),
            )
        with psycopg.connect(app) as conn:
            session, _ = create_session(conn, owner, issuer, datetime.now(UTC) + timedelta(hours=1))
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", read)
        with TestClient(create_app(), base_url="https://testserver") as api:
            assert api.get("/api/v1/dashboard/authorized/cnn").status_code == 401
            api.cookies.set("__Host-autoaxe-sid", session)
            response = api.get("/api/v1/dashboard/authorized/cnn")
            assert response.status_code == 200
            data = response.json()
            assert data["current"]["score"] == "32"
            assert data["current"]["rating"] == "Fear"
            assert len(data["graphs"]) == 17
            with psycopg.connect(app) as conn:
                revoke(conn, session)
            assert api.get("/api/v1/dashboard/authorized/cnn").status_code == 401

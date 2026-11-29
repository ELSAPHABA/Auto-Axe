import hashlib
import http.client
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
from pathlib import Path

import psycopg
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from psycopg.types.json import Jsonb
from testcontainers.postgres import PostgresContainer

from autoaxe.application.scrape_broker import schedule_due
from autoaxe.entrypoints.scrape_broker import validate_candidates
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission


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


@contextmanager
def running_broker(tmp_path, market_dsn=None):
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
        yield request, worker_cert, worker_key, other_cert, other_key
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_actual_mtls_peer_pin_and_body_limit(tmp_path):
    with running_broker(tmp_path) as (request, worker_cert, worker_key, other_cert, other_key):
        with pytest.raises((OSError, http.client.HTTPException)):
            request()  # no certificate, forged header cannot establish mTLS
        with pytest.raises((OSError, http.client.HTTPException)):
            request(other_cert, other_key)  # trusted CA, wrong leaf pin
        assert request(worker_cert, worker_key, b"X" * 262_145)[0] == 413


@pytest.mark.integration
def test_fedwatch_archive_real_mtls_to_disposable_db(tmp_path, monkeypatch):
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
        with running_broker(tmp_path, market) as (request, cert, key, _, _):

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

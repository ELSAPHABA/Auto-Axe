"""Opt-in real DRAM homepage -> Linux scheduler / mTLS worker -> PG17 quarantine."""

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from test_scrape_broker_mtls import broker_certificates
from testcontainers.postgres import PostgresContainer

from autoaxe.application.scrape_broker import SERIES, promote_reviewed, schedule_due
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.catalog import catalog
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
SOURCE = "dramexchange"
IDS = SERIES[SOURCE]


@pytest.mark.integration
@pytest.mark.skipif(
    not os.getenv("AUTOAXE_TEST_DRAM_LINUX_IMAGE")
    or not os.getenv("AUTOAXE_TEST_DRAM_BACKEND_IMAGE"),
    reason="explicit live Linux opt-in",
)
def test_dram_live_linux_usd_promotion(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    secret = secrets.token_urlsafe(24)
    scraper_image = os.environ["AUTOAXE_TEST_DRAM_LINUX_IMAGE"]
    backend_image = os.environ["AUTOAXE_TEST_DRAM_BACKEND_IMAGE"]
    ca, server_cert, server_key, worker_cert, worker_key, pin, _, _ = broker_certificates(tmp_path)
    server_dir, worker_dir = tmp_path / "server", tmp_path / "worker"
    server_dir.mkdir()
    worker_dir.mkdir()
    for path in (ca, server_cert, server_key):
        shutil.copyfile(path, server_dir / path.name)
    for path in (ca, worker_cert, worker_key):
        shutil.copyfile(path, worker_dir / path.name)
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
                SOURCE,
                approved=True,
                fetch=True,
                storage=True,
                trading=False,
                redistribution=False,
                evidence="disposable DRAM technical test only",
            )
            version = conn.execute(
                "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                (SOURCE,),
            ).fetchone()[0]
            conn.execute(
                """INSERT INTO ops.scrape_adapter_grants
                (source_id,permission_version,adapter_version,schema_version,mapping_versions,
                interval_seconds,evidence_ref)
                VALUES (%s,%s,1,1,%s,86400,'disposable DRAM technical test only')""",
                (SOURCE, version, Jsonb({sid: catalog()[sid].mapping_version for sid in IDS})),
            )
        manifest = json.loads(
            (ROOT / "docs/examples/dram-dom.contract.example.json").read_text(encoding="utf-8")
        )
        manifest.update(
            permission_version=version,
            expires_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            evidence_ref="disposable DRAM technical test only",
        )
        raw = json.dumps(manifest).encode()
        (worker_dir / "contract.json").write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        env = {k: v for k, v in os.environ.items() if not k.startswith("AUTOAXE_")}
        env["AUTOAXE_SCRAPE_BROKER_MARKET_DSN"] = dsn(
            "autoaxe_market", "autoaxe_market_runtime", host="127.0.0.1", port=5432
        )
        name = "autoaxe-dram-broker-" + secrets.token_hex(4)
        common = [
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
        ]
        broker_env = [
            "-e",
            "AUTOAXE_SCRAPE_BROKER_MARKET_DSN",
            "-e",
            "AUTOAXE_SCRAPE_BROKER_HOST=127.0.0.1",
            "-e",
            "AUTOAXE_SCRAPE_BROKER_PORT=8443",
            "-e",
            "AUTOAXE_SCRAPE_BROKER_CERT=/run/tls/broker.pem",
            "-e",
            "AUTOAXE_SCRAPE_BROKER_KEY=/run/tls/broker.key",
            "-e",
            "AUTOAXE_SCRAPE_BROKER_CLIENT_CA=/run/tls/ca.pem",
            "-e",
            "AUTOAXE_SCRAPER_CERT_SHA256=" + pin,
        ]
        worker_env = [
            "-e",
            "AUTOAXE_SCRAPE_BROKER_HOST=127.0.0.1",
            "-e",
            "AUTOAXE_SCRAPE_BROKER_PORT=8443",
            "-e",
            "AUTOAXE_SCRAPE_BROKER_CA=/run/worker/ca.pem",
            "-e",
            "AUTOAXE_SCRAPER_CERT=/run/worker/worker.pem",
            "-e",
            "AUTOAXE_SCRAPER_KEY=/run/worker/worker.key",
            "-e",
            "AUTOAXE_SCRAPE_DOM_CONTRACT=/run/worker/contract.json",
            "-e",
            "AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256=" + digest,
        ]

        def docker(*args, check=True, timeout=60):
            result = subprocess.run(
                ["docker", *args],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
            if check:
                assert result.returncode == 0, (result.stdout + result.stderr)[-2000:]
            return result

        def schedule():
            return docker(
                "run",
                "--rm",
                *common,
                "-e",
                "AUTOAXE_SCRAPE_BROKER_MARKET_DSN",
                backend_image,
                "/app/.venv/bin/python",
                "-m",
                "autoaxe.entrypoints.scrape_scheduler_cli",
                "schedule",
                "--sources",
                SOURCE,
            ).stdout

        def run_worker(*command):
            return docker(
                "run",
                "--rm",
                *common,
                *worker_env,
                "--mount",
                f"type=bind,source={worker_dir},target=/run/worker,readonly",
                scraper_image,
                "/app/.venv/bin/python",
                *command,
            ).stdout

        try:
            docker(
                "run",
                "-d",
                "--name",
                name,
                *common,
                *broker_env,
                "--mount",
                f"type=bind,source={server_dir},target=/run/tls,readonly",
                backend_image,
                "/app/.venv/bin/python",
                "-m",
                "autoaxe.entrypoints.scrape_broker",
            )
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                log = docker("logs", name).stderr
                if "Uvicorn running" in log:
                    break
                if docker("inspect", "-f", "{{.State.Running}}", name).stdout.strip() != "true":
                    pytest.fail("Linux broker exited: " + log[-1500:])
                time.sleep(0.3)
            else:
                pytest.fail("Linux broker startup timeout")
            assert "dramexchange: scheduled" in schedule()
            assert "scraper: quarantined" in run_worker(
                "-m",
                "autoaxe_scraper.worker",
                SOURCE,
            )
            with psycopg.connect(market) as conn:
                job, count, result_hash, submitted, payload = conn.execute(
                    """SELECT j.id,j.candidate_count,r.result_hash,r.submitted_at,r.payload
                    FROM ops.scrape_jobs j JOIN ops.scrape_results r ON r.job_id=j.id
                    WHERE j.source_id=%s AND j.status='quarantined'""",
                    (SOURCE,),
                ).fetchone()
                assert count == 2 and canonical_sha256(payload) == result_hash
                candidates = {r["series_id"]: r for r in payload["candidates"]}
                assert set(candidates) == set(IDS)
                assert len({r["source_event_at"] for r in candidates.values()}) == 1
                for row in candidates.values():
                    assert Decimal(row["value"]) > 0
                    assert datetime.fromisoformat(row["source_event_at"]) <= submitted
                    assert row["unit"] is None and row["unit_verified"] is False
                    assert row["quality"] == "manual_review_required"
                assert conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id=ANY(%s)",
                    (list(IDS),),
                ).fetchone() == (0,)
                assert schedule_due(conn, SOURCE) == "not_due"
                assert conn.execute(
                    "SELECT next_due_at-last_scheduled_at FROM ops.scrape_schedule "
                    "WHERE source_id=%s",
                    (SOURCE,),
                ).fetchone()[0] >= timedelta(days=1)
                assert conn.execute(
                    "SELECT count(*) FROM ops.collector_health WHERE series_id=ANY(%s) "
                    "AND status='manual_required'",
                    (list(IDS),),
                ).fetchone() == (2,)
            print("DRAM_REAL_CANDIDATES", json.dumps(candidates), flush=True)
            assert "scheduled" not in schedule()
            assert "scraper: idle" in run_worker("-m", "autoaxe_scraper.worker", SOURCE)
            # Independent test review applies the user's configured unit, not upstream evidence.
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                for _ in range(100):
                    reviewed = min(
                        conn.execute("SELECT clock_timestamp()").fetchone()[0], datetime.now(UTC)
                    )
                    if reviewed >= submitted:
                        break
                    time.sleep(0.1)
                else:
                    pytest.fail("fixture clock skew")
                conn.execute(
                    """INSERT INTO ops.scrape_reviews
                    (job_id,result_hash,decision,reviewer_ref,evidence_ref,units,reviewed_at)
                    VALUES (%s,%s,'checked','isolated-test-reviewer',
                    'user-configured USD/module; disposable technical review',%s,%s)""",
                    (job, result_hash, Jsonb(dict.fromkeys(IDS, "USD/module")), reviewed),
                )
            with psycopg.connect(market) as conn:
                assert promote_reviewed(conn, str(job)) == "promoted"
                assert promote_reviewed(conn, str(job)) == "duplicate"
                rows = conn.execute(
                    "SELECT series_id,value,source_event_at,quality,mapping_version,metadata "
                    "FROM market.observations WHERE series_id=ANY(%s)",
                    (list(IDS),),
                ).fetchall()
                assert len(rows) == 2
                for sid, value, stamp, quality, mapping, metadata in rows:
                    assert value == Decimal(candidates[sid]["value"])
                    assert stamp == datetime.fromisoformat(candidates[sid]["source_event_at"])
                    assert quality == "manual_checked" and mapping == 2
                    assert metadata["unit"] == "USD/module" and metadata["currency"] == "USD"
                    assert metadata["unit_basis"] == "user_configured"
                    assert metadata["source_unit_verified"] is False
                    assert metadata["automated_trading_allowed"] is False
            app = dsn("autoaxe_app", "autoaxe_app_runtime")
            reader = dsn("autoaxe_market", "autoaxe_market_read")
            issuer = "https://idp.example.test/realms/fixture"
            owner = issuer + "|dram-linux-test"
            with psycopg.connect(admin, dbname="autoaxe_app") as conn:
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (owner,),
                )
            with psycopg.connect(app) as conn:
                session, _ = create_session(
                    conn, owner, issuer, datetime.now(UTC) + timedelta(hours=1)
                )
            monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
            monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
            monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
            with TestClient(create_app(), base_url="https://testserver") as api:
                path = "/api/v1/dashboard/authorized/snapshot"
                assert api.get(path).status_code == 401
                api.cookies.set("__Host-autoaxe-sid", session)
                response = api.get(path)
                assert response.status_code == 200
                points = {r["series_id"]: r for r in response.json()["data"]}
                for sid in IDS:
                    assert Decimal(points[sid]["value"]) == Decimal(candidates[sid]["value"])
                    assert points[sid]["unit"] == "USD/module"
                    assert points[sid]["quality"] == "manual_checked"
                    assert points[sid]["collector_status"] == "manual_required"
                    history = api.get("/api/v1/dashboard/authorized/market/" + sid)
                    assert history.status_code == 200
                    body = history.json()
                    assert body["meta"]["unit"] == "USD/module"
                    assert body["meta"]["currency"] == "USD"
                    assert len(body["data"]) == 1
                    assert Decimal(body["data"][0]["value"]) == Decimal(candidates[sid]["value"])
                    assert body["data"][0]["quality"] == "manual_checked"
            # Simulate next due in disposable DB only; no extra live request.
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.scrape_schedule SET next_due_at=clock_timestamp()"
                    "-interval '1 second' WHERE source_id=%s",
                    (SOURCE,),
                )
            assert "dramexchange: scheduled" in schedule()
            failure = """
import os
from autoaxe_scraper import dram_fetcher, worker
from autoaxe_scraper.reviewed_dom import load_contract
def denied(*, permit):
    permit()
    raise worker.ProviderHTTPError(429, '90000')
dram_fetcher.fetch_dramexchange_html = denied
broker = worker.TLSBroker('127.0.0.1', 8443, os.environ['AUTOAXE_SCRAPE_BROKER_CA'],
    os.environ['AUTOAXE_SCRAPER_CERT'], os.environ['AUTOAXE_SCRAPER_KEY'])
print('SYNTHETIC_FAILURE', worker.run_once(broker, 'dramexchange',
    contract=load_contract('dramexchange')), flush=True)
"""
            assert "SYNTHETIC_FAILURE failed" in run_worker("-c", failure)
            with psycopg.connect(market) as conn:
                blocked, retry, reason = conn.execute(
                    "SELECT blocked,retry_at,reason FROM ops.poll_circuits WHERE source_id=%s",
                    (SOURCE,),
                ).fetchone()
                assert not blocked and reason == "http_429"
                assert retry > datetime.now(UTC) + timedelta(seconds=89900)
                assert schedule_due(conn, SOURCE) == "blocked"
                assert conn.execute(
                    "SELECT count(*) FROM ops.scrape_results WHERE job_id=%s",
                    (job,),
                ).fetchone() == (1,)
                assert conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id=ANY(%s)",
                    (list(IDS),),
                ).fetchone() == (2,)
            print("DRAM_LINUX_LIVE_USD_PROMOTION_PASS 2; USER_CONFIGURED_UNIT", flush=True)
        finally:
            docker("rm", "-f", name, check=False)

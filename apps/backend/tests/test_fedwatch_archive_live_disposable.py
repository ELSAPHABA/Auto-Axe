"""Explicit live archive opt-in: real worker, mTLS, PG17, private BFF."""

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
from psycopg.types.json import Jsonb
from test_scrape_broker_mtls import running_broker
from testcontainers.postgres import PostgresContainer

from autoaxe.application.scrape_broker import archive_needed, promote_reviewed, schedule_due
from autoaxe.domain.fedwatch import ARCHIVE_SID, ARCHIVE_SOURCE, validate_candidate
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.fedwatch_status import status as fedwatch_status
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("AUTOAXE_TEST_ARCHIVE_LIVE") != "1", reason="explicit live opt-in")
def test_archive_live_disposable(tmp_path, monkeypatch):
    python = (
        ROOT / "apps/scraper/.venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    if not python.is_file():
        pytest.skip("scraper venv unavailable")
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    secret = secrets.token_urlsafe(24)
    source, sid = ARCHIVE_SOURCE, ARCHIVE_SID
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
        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                source,
                approved=True,
                fetch=True,
                storage=True,
                trading=False,
                redistribution=False,
                evidence="disposable live test only",
            )
            version = conn.execute(
                "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                (source,),
            ).fetchone()[0]
            conn.execute(
                """INSERT INTO ops.scrape_adapter_grants
                (source_id,permission_version,adapter_version,schema_version,mapping_versions,interval_seconds,evidence_ref)
                VALUES (%s,%s,1,1,%s,3600,'disposable live test only')""",
                (source, version, Jsonb({sid: 1})),
            )
        with running_broker(tmp_path, market) as (_, cert, key, _, _, port):
            with psycopg.connect(market) as conn:
                assert archive_needed(conn)
                assert schedule_due(conn, source) == "scheduled"
            # Child is the actual scraper venv. Only failure simulation below
            # replaces the upstream adapter; the first worker fetch is live.
            script = """
import sys
from autoaxe_scraper import worker, fedwatch_archive as archive
mode, port, ca, cert, key = sys.argv[1:]
if mode == '429':
    def denied(*, permit):
        permit()
        raise worker.ProviderHTTPError(429, '3600')
    archive.fetch_archive = denied
broker = worker.TLSBroker('127.0.0.1', int(port), ca, cert, key)
print('WORKER_RESULT', worker.run_once(broker, archive.SOURCE), flush=True)
"""
            env = {k: v for k, v in os.environ.items() if not k.startswith("AUTOAXE_")}
            env.update(
                AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_VERIFIED="1",
                AUTOAXE_FEDWATCH_ARCHIVE_SCRAPLING_EGRESS_VERIFIED="1",
            )

            def run_worker(mode):
                result = subprocess.run(
                    [
                        str(python),
                        "-c",
                        script,
                        mode,
                        str(port),
                        str(tmp_path / "ca.pem"),
                        str(cert),
                        str(key),
                    ],
                    env=env,
                    cwd=ROOT,
                    capture_output=True,
                    timeout=60,
                    check=False,
                )
                assert result.returncode == 0, result.stderr.decode(errors="replace")[-1500:]
                return result.stdout.decode()

            assert "WORKER_RESULT quarantined" in run_worker("live")
            with psycopg.connect(market) as conn:
                job, digest, submitted, payload = conn.execute(
                    """SELECT j.id,r.result_hash,r.submitted_at,r.payload
                    FROM ops.scrape_jobs j JOIN ops.scrape_results r ON r.job_id=j.id
                    WHERE j.source_id=%s AND j.status='quarantined'""",
                    (source,),
                ).fetchone()
                assert conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id=%s", (sid,)
                ).fetchone() == (0,)
            candidate = payload["candidates"][0]
            validate_candidate(candidate, datetime.now(UTC).date(), archive=True)
            details = candidate["details"]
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
                            'disposable test only',%s,%s)""",
                    (job, digest, Jsonb({sid: "percent"}), reviewed),
                )
            with psycopg.connect(market) as conn:
                assert promote_reviewed(conn, str(job)) == "promoted"
                assert promote_reviewed(conn, str(job)) == "duplicate"
                value, event, stamp, quality, meta = conn.execute(
                    """SELECT value,source_event_key,
                    source_event_at,quality,metadata FROM market.observations WHERE series_id=%s""",
                    (sid,),
                ).fetchone()
                assert value == Decimal(candidate["value"])
                assert event == "archive:" + details["snapshot_date"]
                assert stamp is None and quality == "manual_checked"
                assert meta["fedwatch"] == details and meta["automated_trading_allowed"] is False
                assert schedule_due(conn, source) == "not_due"
                assert conn.execute(
                    "SELECT count(*) FROM market.observations "
                    "WHERE series_id='US_FED_RATE_PROBABILITY'"
                ).fetchone() == (0,)
            with psycopg.connect(market) as conn:
                assert fedwatch_status(conn)["sources"][1]["latest_checked_receipt"][
                    "integrity_verified"
                ]
            issuer = "https://idp.example.test/realms/fixture"
            owner = issuer + "|archive-live-disposable"
            other = issuer + "|archive-other-viewer"
            with psycopg.connect(admin, dbname="autoaxe_app") as conn:
                for subject in (owner, other):
                    conn.execute(
                        "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                        "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                        (subject,),
                    )
            with psycopg.connect(app) as conn:
                session, _ = create_session(
                    conn, owner, issuer, datetime.now(UTC) + timedelta(hours=1)
                )
                other_session, _ = create_session(
                    conn, other, issuer, datetime.now(UTC) + timedelta(hours=1)
                )
            monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
            monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
            monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
            with TestClient(create_app(), base_url="https://testserver") as api:
                path = "/api/v1/dashboard/authorized/market/" + sid
                assert api.get(path).status_code == 401
                api.cookies.set("__Host-autoaxe-sid", other_session)
                assert api.get(path).status_code == 403
                api.cookies.set("__Host-autoaxe-sid", session)
                response = api.get(path)
                assert response.status_code == 200
                point = response.json()["data"][0]
                assert point["source_event_at"] is None
                assert point["fedwatch"]["snapshot_date"] == details["snapshot_date"]
                assert len(point["fedwatch"]["meetings"]) == len(details["meetings"])
                for actual, expected in zip(
                    point["fedwatch"]["meetings"], details["meetings"], strict=True
                ):
                    assert actual["meeting_date"] == expected["meeting_date"]
                    assert [
                        (p["lower_bp"], p["upper_bp"], Decimal(p["probability"]))
                        for p in actual["probabilities"]
                    ] == [
                        (p["lower_bp"], p["upper_bp"], Decimal(p["probability"]))
                        for p in expected["probabilities"]
                    ]
                with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                    conn.execute(
                        "UPDATE ops.scrape_schedule SET next_due_at=clock_timestamp()"
                        "-interval '1 second' WHERE source_id=%s",
                        (source,),
                    )
                with psycopg.connect(market) as conn:
                    assert schedule_due(conn, source) == "scheduled"
                assert "WORKER_RESULT failed" in run_worker("429")
                with psycopg.connect(market) as conn:
                    assert schedule_due(conn, source) == "blocked"
                    assert conn.execute(
                        "SELECT count(*) FROM market.observations WHERE series_id=%s", (sid,)
                    ).fetchone() == (1,)
            print(
                "ARCHIVE_LIVE_DB_E2E_PASS",
                json.dumps(
                    {
                        "snapshot": details["snapshot_date"],
                        "meetings": len(details["meetings"]),
                        "outcomes": sum(len(m["probabilities"]) for m in details["meetings"]),
                    }
                ),
                flush=True,
            )

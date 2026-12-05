"""Opt-in Toss live candidate -> mTLS broker -> disposable DB -> dashboard.

No operational grants, orders or production DB access. Raw HTML is not saved.
"""

import json
import os
import secrets
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from importlib import import_module
from pathlib import Path
from types import ModuleType

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from test_scrape_broker_mtls import running_broker
from testcontainers.postgres import PostgresContainer

from autoaxe.application.scrape_broker import promote_reviewed, schedule_due
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.scrape_broker import validate_candidates
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
SID = "UST_2Y_TOSS"


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("AUTOAXE_TEST_TOSS_LIVE") != "1", reason="one-off live opt-in")
def test_toss_live_disposable(tmp_path, monkeypatch):
    scraper = ROOT / "apps" / "scraper"
    python = scraper / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        pytest.skip("Scraper venv unavailable")
    captured = subprocess.run(
        [
            str(python),
            "-c",
            "import json; from autoaxe_scraper.toss_browser import "
            "fetch_toss_two_year; print(json.dumps(fetch_toss_two_year(permit=lambda:None)))",
        ],
        cwd=ROOT,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert captured.returncode == 0, captured.stderr.decode(errors="replace")[-1600:]
    parsed = json.loads(captured.stdout)
    verify_candidate(parsed, tmp_path, monkeypatch)


@pytest.mark.integration
@pytest.mark.skipif(
    not os.getenv("AUTOAXE_TEST_TOSS_REPLAY_PATH"), reason="explicit candidate replay"
)
def test_toss_candidate_replay(tmp_path, monkeypatch):
    """Offline continuation of a captured candidate, not a new live fetch."""
    parsed = json.loads(
        Path(os.environ["AUTOAXE_TEST_TOSS_REPLAY_PATH"]).read_text(encoding="utf-8")
    )
    verify_candidate(parsed, tmp_path, monkeypatch)


def verify_candidate(parsed, tmp_path, monkeypatch):
    validate_candidates("toss", [parsed])
    assert parsed["series_id"] == SID and parsed["source_event_at"] is None
    print("TOSS_LIVE_CANDIDATE", json.dumps(parsed), flush=True)
    monkeypatch.syspath_prepend(str(ROOT / "apps/scraper/src"))
    worker = import_module("autoaxe_scraper.worker")
    # Only the browser boundary is replaced by the actual captured candidate.
    # Backend venv intentionally does not include Playwright or Scrapling.
    toss = ModuleType("autoaxe_scraper.toss_browser")
    monkeypatch.setitem(sys.modules, toss.__name__, toss)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_TOSS_EGRESS_VERIFIED", "1")
    secret = secrets.token_urlsafe(24)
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
        read = dsn("autoaxe_market", "autoaxe_market_read")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "toss",
                approved=True,
                fetch=True,
                storage=True,
                trading=True,
                redistribution=False,
                evidence="disposable technical test only",
            )
            version = conn.execute(
                "SELECT permission_version FROM catalog.source_registry WHERE source_id='toss'"
            ).fetchone()[0]
            conn.execute(
                """INSERT INTO ops.scrape_adapter_grants
                (source_id,permission_version,adapter_version,schema_version,mapping_versions,interval_seconds,evidence_ref)
                VALUES ('toss',%s,1,1,%s,900,'disposable technical test only')""",
                (version, Jsonb({SID: 1})),
            )
        with psycopg.connect(market) as conn:
            assert schedule_due(conn, "toss") == "scheduled"

        def live_fetch(*, permit):
            permit()
            return parsed

        monkeypatch.setattr(toss, "fetch_toss_two_year", live_fetch, raising=False)
        with running_broker(tmp_path, market) as (_, cert, key, _, _, port):
            broker = worker.TLSBroker(
                "127.0.0.1", port, str(tmp_path / "ca.pem"), str(cert), str(key)
            )
            assert worker.run_once(broker, "toss") == "quarantined"
            with psycopg.connect(market) as conn:
                job, digest, submitted = conn.execute("""SELECT j.id,r.result_hash,r.submitted_at
                    FROM ops.scrape_jobs j JOIN ops.scrape_results r ON r.job_id=j.id
                    WHERE j.source_id='toss' AND j.status='quarantined'""").fetchone()
                assert conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id=%s", (SID,)
                ).fetchone() == (0,)
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                for _ in range(80):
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
                    VALUES (%s,%s,'checked','isolated-test-reviewer',
                            'disposable test only',%s,%s)""",
                    (job, digest, Jsonb({SID: "percent"}), reviewed),
                )
            with psycopg.connect(market) as conn:
                assert promote_reviewed(conn, str(job)) == "promoted"
                assert promote_reviewed(conn, str(job)) == "duplicate"
                value, quality, source_at, metadata = conn.execute(
                    """SELECT value,quality,source_event_at,metadata
                    FROM market.observations WHERE series_id=%s""",
                    (SID,),
                ).fetchone()
                assert value == Decimal(parsed["value"]) and quality == "manual_checked"
                assert source_at is None and metadata["source_time_verified"] is False
                assert metadata["automated_trading_allowed"] is True
                assert schedule_due(conn, "toss") == "not_due"
            issuer = "https://idp.example.test/realms/fixture"
            owner = issuer + "|toss-live-disposable"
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
            monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", read)
            with TestClient(create_app(), base_url="https://testserver") as api:
                path = "/api/v1/dashboard/authorized/snapshot"
                assert api.get(path).status_code == 401
                api.cookies.set("__Host-autoaxe-sid", session)
                response = api.get(path)
                assert response.status_code == 200
                payload = response.json()
                point = next(p for p in payload["data"] if p["series_id"] == SID)
                assert Decimal(point["value"]) == Decimal(parsed["value"])
                assert point["source_event_at"] is None
                assert payload["meta"]["two_year_selected"] == SID
                with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                    conn.execute(
                        "UPDATE ops.scrape_schedule SET next_due_at=clock_timestamp()"
                        "-interval '1 second' WHERE source_id='toss'"
                    )
                with psycopg.connect(market) as conn:
                    assert schedule_due(conn, "toss") == "scheduled"

                def fail_fetch(*, permit):
                    permit()
                    raise worker.ProviderHTTPError(429, "900")

                monkeypatch.setattr(toss, "fetch_toss_two_year", fail_fetch)
                assert worker.run_once(broker, "toss") == "failed"
                with psycopg.connect(market) as conn:
                    assert schedule_due(conn, "toss") == "blocked"
                    assert conn.execute(
                        "SELECT count(*) FROM market.observations WHERE series_id=%s", (SID,)
                    ).fetchone() == (1,)
                assert api.get(path).json()["meta"]["two_year_selected"] != SID
    print("TOSS_CANDIDATE_DB_E2E_PASS", parsed["value"], flush=True)

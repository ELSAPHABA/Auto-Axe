"""Explicit opt-in: live CNN JSON -> disposable PostgreSQL -> BFF.

Never used by CI or production schedules. The browser fetch runs in the
Scraper venv, streams its source document through subprocess stdout directly
into memory, and sends no request from inside the DB test. Testcontainers
removes the temporary PostgreSQL instance after the test.
"""

import base64
import json
import os
import secrets
import subprocess
import time
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from test_scrape_broker_mtls import running_broker
from testcontainers.postgres import PostgresContainer

from autoaxe.application.scrape_broker import promote_reviewed, schedule_due
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session, revoke

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "apps" / "scraper" / "src"
URL = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"


@pytest.mark.integration
@pytest.mark.skipif(
    os.environ.get("AUTOAXE_TEST_CNN_LIVE") != "1",
    reason="requires explicit one-off live test opt-in",
)
def test_live_cnn_dynamic_through_disposable_review_and_bff(tmp_path, monkeypatch):
    """Actual live data, temporary fixture grant, independent test reviewer."""
    # An explicitly bounded single GET. No persistent JSON file, retries,
    # proxy, homepage navigation, or source-side DB credentials.
    fetch_script = """
import base64
import sys
from scrapling.fetchers import DynamicFetcher
from autoaxe_scraper.policy import fixed_target
from autoaxe_scraper.transport import MAX_JSON_BYTES
url = fixed_target("cnn").url
response = DynamicFetcher.fetch(
    url, headless=True, retries=1, timeout=15000, google_search=False,
    wait=0, load_dom=False, disable_resources=True,
    extra_headers={"Accept": "application/json"},
)
mime = next((v for k, v in response.headers.items() if k.lower() == "content-type"), "")
if response.status != 200 or response.url != url or mime.split(";")[0] != "application/json":
    sys.exit("CNN live response did not satisfy JSON contract")
if not 0 < len(response.body) <= MAX_JSON_BYTES:
    sys.exit("CNN body outside limit")
sys.stdout.write(base64.b64encode(response.body).decode("ascii"))
"""
    scraper_python = ROOT / "apps" / "scraper" / ".venv" / "Scripts" / "python.exe"
    if not scraper_python.is_file():
        pytest.skip("Scraper Python virtual environment unavailable")
    captured = subprocess.run(
        [str(scraper_python), "-c", fetch_script],
        cwd=ROOT,
        capture_output=True,
        check=True,
        timeout=40,
    )
    # Reject mixed logging / invalid frames; do not echo the full source.
    assert 0 < len(captured.stdout) < 400_000
    wire = base64.b64decode(captured.stdout, validate=True)

    monkeypatch.syspath_prepend(str(SRC))
    transport = import_module("autoaxe_scraper.transport")
    worker = import_module("autoaxe_scraper.worker")
    cnn = import_module("autoaxe_scraper.cnn_graphs")
    parsed = transport.parse_cnn_json(wire)
    assert parsed["series_id"] == "CNN_FEAR_GREED_CNN"
    assert parsed["quality"] == "manual_review_required"
    assert parsed["automated_trading_allowed"] is False
    assert set(parsed["details"]["blocks"]) == set(cnn.BLOCKS)
    expected_graph_points = sum(
        len(block["data"]) + (key != cnn.BLOCKS[0] and block["score"] is not None)
        for key, block in parsed["details"]["blocks"].items()
    )
    expected_graph_keys = len(cnn.BLOCKS) + sum(
        key != cnn.BLOCKS[0] and block["score"] is not None
        for key, block in parsed["details"]["blocks"].items()
    )
    # Backend schema independently validates every real point before storage.
    from autoaxe.entrypoints.scrape_broker import validate_candidates

    validate_candidates("cnn", [parsed])

    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    secret = secrets.token_urlsafe(24)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secret, dbname="postgres"
    ) as pg:
        opts = {"host": pg.get_container_host_ip(), "port": pg.get_exposed_port(5432)}
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, ROOT / "apps" / "backend" / "alembic.ini")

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
                "cnn",
                approved=True,
                evidence="TEMPORARY DISPOSABLE TEST ONLY - not CNN usage rights",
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
                VALUES ('cnn',%s,1,1,%s,300,'TEMPORARY DISPOSABLE TEST ONLY')""",
                (version, Jsonb({"CNN_FEAR_GREED_CNN": 1})),
            )
        with psycopg.connect(market) as conn:
            assert schedule_due(conn, "cnn") == "scheduled"

        def live_fetch(*, permit):
            permit()
            permit()
            return parsed

        monkeypatch.setattr(worker, "fetch_cnn_fear_greed", live_fetch)
        with running_broker(tmp_path, market) as (_, cert, key, _, _, port):
            broker = worker.TLSBroker(
                "127.0.0.1", port, str(tmp_path / "ca.pem"), str(cert), str(key)
            )
            assert worker.run_once(broker, "cnn") == "quarantined"
            with psycopg.connect(market) as conn:
                row = conn.execute(
                    """SELECT j.id,r.result_hash,r.submitted_at
                    FROM ops.scrape_jobs j JOIN ops.scrape_results r ON r.job_id=j.id
                    WHERE j.source_id='cnn' AND j.status='quarantined'"""
                ).fetchone()
                assert row is not None
                assert conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id='CNN_FEAR_GREED_CNN'"
                ).fetchone() == (0,)
            job_id, digest, submitted = row
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                for _ in range(80):
                    reviewed = min(
                        conn.execute("SELECT clock_timestamp()").fetchone()[0],
                        datetime.now(UTC),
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
                    'disposable technical test only',%s,%s)""",
                    (job_id, digest, Jsonb({"CNN_FEAR_GREED_CNN": "index"}), reviewed),
                )
            with psycopg.connect(market) as conn:
                assert promote_reviewed(conn, str(job_id)) == "promoted"
                assert conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id='CNN_FEAR_GREED_CNN'"
                ).fetchone() == (1,)
                point_count = conn.execute(
                    "SELECT count(*) FROM indicators.cnn_graph_points"
                ).fetchone()[0]
                assert point_count == expected_graph_points

            issuer = "https://idp.example.test/realms/fixture"
            owner = issuer + "|cnn-live-disposable"
            with psycopg.connect(admin, dbname="autoaxe_app") as conn:
                conn.execute(
                    """INSERT INTO identity.user_grants(subject_ref,role,scopes)
                    VALUES (%s,'viewer','["indicators:read"]'::jsonb)""",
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
                assert api.get("/api/v1/dashboard/authorized/cnn").status_code == 401
                api.cookies.set("__Host-autoaxe-sid", session)
                response = api.get("/api/v1/dashboard/authorized/cnn")
                assert response.status_code == 200
                data = response.json()
                assert data["current"]["score"] == parsed["value"]
                assert data["current"]["rating"] == parsed["category"]
                assert len(data["graphs"]) == expected_graph_keys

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
                        "SELECT blocked,retry_at,reason FROM ops.poll_circuits "
                        "WHERE source_id='cnn'"
                    ).fetchone() == (True, None, "http_418")
                    assert schedule_due(conn, "cnn") == "blocked"
                    assert conn.execute(
                        "SELECT count(*) FROM market.observations "
                        "WHERE series_id='CNN_FEAR_GREED_CNN'"
                    ).fetchone() == (1,)
                    assert conn.execute(
                        "SELECT count(*) FROM indicators.cnn_graph_points"
                    ).fetchone() == (expected_graph_points,)
                blocked = api.get("/api/v1/dashboard/authorized/cnn")
                assert blocked.status_code == 200
                assert blocked.json()["current"]["score"] == parsed["value"]
                with psycopg.connect(app) as conn:
                    revoke(conn, session)
                assert api.get("/api/v1/dashboard/authorized/cnn").status_code == 401
    # PostgresContainer stopped and its disposable volume removed here.
    print(
        "CNN LIVE DISPOSABLE E2E PASS:",
        json.dumps(
            {
                "score": parsed["value"],
                "rating": parsed["category"],
                "graph_points": expected_graph_points,
                "graph_keys": expected_graph_keys,
                "observations": 1,
                "http_418_block": True,
                "temporary_database_removed": True,
            }
        ),
    )

"""Opt-in: replay the actual 2026-12-08 CN capture through mTLS broker and PG17.

This test NEVER accesses CME or an operating database. It uses only the
SHA-pinned, already-collected local artifact, an ephemeral PG17, and a
loopback mTLS broker. Real operational permissions are not manufactured.
"""

import hashlib
import importlib
import json
import os
import secrets
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from test_scrape_broker_mtls import running_broker
from testcontainers.postgres import PostgresContainer

from autoaxe.application.scrape_broker import promote_reviewed, schedule_due
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.fedwatch import SID, SOURCE, validate_candidate
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.fedwatch_status import status as fedwatch_status
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
CAPTURE = ROOT / ".phase0-cache/fedwatch-cn-live-result.json"
AUDIT = ROOT / ".phase0-cache/fedwatch-cn-live-attempt.json"
DAILY = ROOT / ".phase0-cache/fedwatch-reference/daily/2026-12-07.json"
CAPTURE_SHA256 = "239897b68c62d121b453dec0ff1358e9172c6629fc725f94710f4e63f2d2d85a"
DAILY_SHA256 = "97e031bcecce62e0549a1924e3b9302eb59eca3e57edd738739853c110617d34"


def _actual_capture() -> dict:
    if not all(f.is_file() for f in (CAPTURE, AUDIT, DAILY)):
        pytest.skip("the original Git-ignored CN real-capture files are not mounted")
    if (
        hashlib.sha256(CAPTURE.read_bytes()).hexdigest() != CAPTURE_SHA256
        or hashlib.sha256(DAILY.read_bytes()).hexdigest() != DAILY_SHA256
    ):
        pytest.fail("local captured CME data changed; no import")
    audit = json.loads(AUDIT.read_text(encoding="utf-8"))
    raw = json.loads(DAILY.read_text(encoding="utf-8"))
    candidate = json.loads(CAPTURE.read_text(encoding="utf-8"))
    if (
        audit["portal"] != "cn"
        or audit["capture_ok"] is not True
        or audit["diagnostics"]["checkpoint"] != "complete"
        or audit["diagnostics"]["completed_meetings"] != 8
        or raw["source_url"] != "https://www.cmegroup.cn/fed-watch/"
        or raw["num_meetings"] != 8
        or len(raw["meetings"]) != 8
        or len(candidate["details"]["meetings"]) != 8
        or [x["meeting_date"] for x in raw["meetings"]]
        != [x["meeting_date"] for x in candidate["details"]["meetings"]]
        or candidate["source_event_at"] is not None
        or candidate["quality"] != "manual_review_required"
        or candidate["automated_trading_allowed"] is not False
    ):
        pytest.fail("captured CME proof and candidate mismatch")
    if date.today() > date.fromisoformat(raw["meetings"][0]["meeting_date"]):
        pytest.skip(
            "real snapshot is now historical: live candidate validation rejects old meetings"
        )
    validate_candidate(candidate, datetime.now(UTC).date())
    for observed, normalized in zip(raw["meetings"], candidate["details"]["meetings"], strict=True):
        assert len(observed["rate_probabilities"]) == len(normalized["probabilities"])
        assert [Decimal(x["now"]) for x in observed["rate_probabilities"]] == [
            Decimal(x["probability"]) for x in normalized["probabilities"]
        ]
    return candidate


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_TEST_FEDWATCH_CAPTURE_IMPORT") != "1",
    reason="explicit opt-in for real captured data into a disposable-only PostgreSQL",
)
def test_real_cme_capture_via_broker_review_and_owner_api(tmp_path, monkeypatch):
    candidate = _actual_capture()
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    secret = secrets.token_urlsafe(24)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secret, dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, ROOT / "apps/backend/alembic.ini")

        def dsn(db: str, role: str) -> str:
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=role, password=passwords[role]
            )

        market = dsn("autoaxe_market", "autoaxe_market_runtime")
        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                SOURCE,
                approved=True,
                fetch=True,
                storage=True,
                trading=False,
                redistribution=False,
                evidence="disposable replay of SHA-pinned actual CN capture only",
            )
            version = conn.execute(
                "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                (SOURCE,),
            ).fetchone()[0]
            conn.execute(
                """INSERT INTO ops.scrape_adapter_grants
                (source_id,permission_version,adapter_version,schema_version,
                 mapping_versions,interval_seconds,evidence_ref)
                VALUES (%s,%s,1,1,%s,21600,'disposable pinned real-capture replay')""",
                (SOURCE, version, Jsonb({SID: 1})),
            )
        with running_broker(tmp_path, market) as (_, cert, key, _, _, port):
            monkeypatch.syspath_prepend(str(ROOT / "apps/scraper/src"))
            importer = importlib.import_module("autoaxe_scraper.fedwatch_import")
            worker = importlib.import_module("autoaxe_scraper.worker")
            pinned, captured = importer.pinned_capture(ROOT / ".phase0-cache")
            assert pinned == candidate
            assert captured.isoformat().startswith("2026-12-07T15:57:")
            with psycopg.connect(market) as conn:
                assert schedule_due(conn, SOURCE) == "scheduled"
            broker = worker.TLSBroker(
                "127.0.0.1", port, str(tmp_path / "ca.pem"), str(cert), str(key)
            )
            # Actual operator importer uses the existing identity-pinned mTLS
            # claim/heartbeat/result workflow; no additional CME request.
            state, job_id = importer.stage_once(broker, candidate, captured=captured)
            assert state == "quarantined" and job_id
            assert importer.stage_once(broker, candidate) == (
                "no_scheduled_approved_job",
                None,
            )
            with psycopg.connect(market) as conn:
                assert conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id=%s", (SID,)
                ).fetchone() == (0,)
                result = conn.execute(
                    """SELECT j.id,r.result_hash,r.submitted_at,r.payload
                    FROM ops.scrape_jobs j JOIN ops.scrape_results r ON r.job_id=j.id
                    WHERE j.source_id=%s AND j.status='quarantined'""",
                    (SOURCE,),
                ).fetchone()
            assert result is not None
            job, digest, submitted, payload = result
            assert str(job) == job_id
            assert payload == {
                "source_id": SOURCE,
                "adapter_version": 1,
                "candidates": [
                    {
                        **candidate,
                        "details": {**candidate["details"], "captured_at": captured.isoformat()},
                    }
                ],
            }
            assert canonical_sha256(payload) == digest
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                for _ in range(100):
                    reviewed = min(
                        conn.execute("SELECT clock_timestamp()").fetchone()[0],
                        datetime.now(UTC),
                    )
                    if reviewed >= submitted:
                        break
                    time.sleep(0.1)
                else:
                    pytest.fail("disposable DB clock disagrees with host")
                conn.execute(
                    """INSERT INTO ops.scrape_reviews
                    (job_id,result_hash,decision,reviewer_ref,evidence_ref,units,reviewed_at)
                    VALUES (%s,%s,'checked','isolated-test-reviewer',
                            'SHA-pinned 2026-12-08 CN capture (disposable only)',%s,%s)""",
                    (job, digest, Jsonb({SID: "percent"}), reviewed),
                )
            with psycopg.connect(market) as conn:
                assert promote_reviewed(conn, str(job)) == "promoted"
                assert promote_reviewed(conn, str(job)) == "duplicate"
                observation = conn.execute(
                    """SELECT o.value,o.source_event_at,o.quality,o.received_at,o.metadata
                    FROM market.observations o WHERE o.series_id=%s""",
                    (SID,),
                ).fetchall()
                assert len(observation) == 1
                value, event, quality, received, metadata = observation[0]
                assert value == Decimal(candidate["value"])
                assert event is None and quality == "manual_checked"
                assert received >= submitted
                assert metadata["fedwatch"] == {
                    **candidate["details"],
                    "captured_at": captured.isoformat(),
                }
                assert metadata["automated_trading_allowed"] is False
                assert metadata["source_time_verified"] is False
                assert conn.execute(
                    "SELECT count(*) FROM ops.fedwatch_capture_starts WHERE job_id=%s", (job,)
                ).fetchone() == (1,)
            with psycopg.connect(market) as conn:
                report = fedwatch_status(conn)
                primary = report["sources"][0]
                assert primary["latest_checked_receipt"]["integrity_verified"]
            issuer = "https://idp.example.test/realms/disposable"
            owner = issuer + "|fedwatch-pinned-capture-owner"
            other = issuer + "|fedwatch-pinned-capture-unapproved"
            with psycopg.connect(admin, dbname="autoaxe_app") as conn:
                for subject in (owner, other):
                    conn.execute(
                        """INSERT INTO identity.user_grants(subject_ref,role,scopes)
                        VALUES (%s,'viewer','["indicators:read"]'::jsonb)""",
                        (subject,),
                    )
            with psycopg.connect(app) as conn:
                owner_cookie, _ = create_session(
                    conn, owner, issuer, datetime.now(UTC) + timedelta(hours=1)
                )
                unapproved_cookie, _ = create_session(
                    conn, other, issuer, datetime.now(UTC) + timedelta(hours=1)
                )
            monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
            monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
            monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
            with TestClient(create_app(), base_url="https://testserver") as api:
                uri = "/api/v1/dashboard/authorized/market/" + SID
                assert api.get(uri).status_code == 401
                api.cookies.set("__Host-autoaxe-sid", unapproved_cookie)
                assert api.get(uri).status_code == 403
                api.cookies.set("__Host-autoaxe-sid", owner_cookie)
                result = api.get(uri)
                assert result.status_code == 200
                points = result.json()["data"]
                assert len(points) == 1
                assert points[0]["source_event_at"] is None
                assert Decimal(points[0]["value"]) == Decimal(candidate["value"])
                assert points[0]["quality"] == "manual_checked"
                assert datetime.fromisoformat(points[0]["fedwatch"]["captured_at"]) == captured
                meetings = points[0]["fedwatch"]["meetings"]
                assert len(meetings) == 8
                assert [m["meeting_date"] for m in meetings] == [
                    m["meeting_date"] for m in candidate["details"]["meetings"]
                ]
                assert sum(len(m["probabilities"]) for m in meetings) == 48
                assert api.get(uri).json()["data"] == points  # no duplicate/revision
            print(
                "FEDWATCH_REAL_CAPTURE_DISPOSABLE_E2E_PASS",
                json.dumps(
                    {
                        "source": SOURCE,
                        "capture_sha256": CAPTURE_SHA256,
                        "meeting_count": len(meetings),
                        "rate_bins": 48,
                        "capture_utc": "2026-12-07T15:57:24Z",
                        "operational_db_written": False,
                    }
                ),
                flush=True,
            )

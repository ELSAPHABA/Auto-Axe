"""Run Phase 2 end-to-end against disposable Compose databases only.

All FedWatch observations are synthetic. No external source is contacted, and
no source, identity, or networking configuration escapes the fixture stack.
"""

import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
from autoaxe.application.scrape_broker import (
    SERIES,
    archive_needed,
    claim,
    complete,
    fail,
    promote_reviewed,
    schedule_due,
)
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session
from psycopg.types.json import Jsonb

DIRECT = "cme_fedwatch"
ARCHIVE = "cme_fedwatch_archive"
ISSUER = "https://idp.example.test/realms/fixture"


def candidate(archive: bool) -> dict:
    today = datetime.now(UTC).date()
    meetings = []
    for i in range(8):
        meetings.append(
            {
                "meeting_date": (today + timedelta(days=8 + i * 42)).isoformat(),
                "probabilities": [
                    {"lower_bp": 350, "upper_bp": 375, "probability": "0"},
                    {
                        "lower_bp": 375,
                        "upper_bp": 400,
                        "probability": "88" if archive else "93",
                    },
                    {
                        "lower_bp": 400,
                        "upper_bp": 425,
                        "probability": "12" if archive else "7",
                    },
                ],
            }
        )
    details = {"current_lower_bp": 375, "current_upper_bp": 400, "meetings": meetings}
    if archive:
        details.update(snapshot_date=today.isoformat(), archive_format="csv")
    return {
        "series_id": "US_FED_RATE_PROBABILITY_ARCHIVE"
        if archive
        else "US_FED_RATE_PROBABILITY",
        "value": "12" if archive else "7",
        "source_event_at": None,
        "quality": "manual_review_required",
        "automated_trading_allowed": False,
        "details": details,
    }


def prepare(admin_dsn: str) -> None:
    with psycopg.connect(admin_dsn, dbname="autoaxe_market") as admin:
        if admin.execute("SELECT current_database(),current_user").fetchone() != (
            "autoaxe_market",
            "fixture_admin",
        ):
            raise RuntimeError(
                "E2E initialization must use the disposable fixture database"
            )
        admin.execute(
            "UPDATE ops.scrape_jobs SET status='revoked' "
            "WHERE source_id IN (%s,%s) AND status IN ('queued','leased')",
            (DIRECT, ARCHIVE),
        )
        admin.execute(
            "DELETE FROM ops.poll_circuits WHERE source_id IN (%s,%s)",
            (DIRECT, ARCHIVE),
        )
        admin.execute("DELETE FROM ops.fedwatch_capture_starts")
        admin.execute(
            "UPDATE ops.scrape_schedule SET next_due_at=clock_timestamp()-interval '1 second' "
            "WHERE source_id IN (%s,%s)",
            (DIRECT, ARCHIVE),
        )
        for source in (DIRECT, ARCHIVE):
            set_permission(
                admin,
                source,
                approved=True,
                evidence="isolated synthetic E2E fixture",
                fetch=True,
                storage=True,
                trading=False,
            )
            version = admin.execute(
                "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                (source,),
            ).fetchone()[0]
            admin.execute(
                """INSERT INTO ops.scrape_adapter_grants
                   (source_id,permission_version,adapter_version,schema_version,
                    mapping_versions,interval_seconds,evidence_ref)
                   VALUES (%s,%s,1,1,%s,%s,'isolated synthetic E2E fixture')""",
                (
                    source,
                    version,
                    Jsonb(dict.fromkeys(SERIES[source], 1)),
                    21600 if source == DIRECT else 3600,
                ),
            )


def reserve(market_dsn: str, source: str):
    with psycopg.connect(market_dsn) as market:
        state = schedule_due(market, source)
        if state != "scheduled":
            raise RuntimeError(f"unexpected scheduler state {source}: {state}")
    with psycopg.connect(market_dsn) as market:
        result = claim(market, source=source, scheduled_only=True)
        if result is None:
            raise RuntimeError("scheduled fixture lease unavailable")
        return result


def publish(admin_dsn: str, market_dsn: str, lease, row: dict) -> None:
    with psycopg.connect(market_dsn) as market:
        assert (
            complete(
                market,
                lease.job_id,
                lease.source_id,
                lease.lease_token,
                lease.nonce,
                [row],
            )
            == "quarantined"
        )
    with psycopg.connect(admin_dsn, dbname="autoaxe_market") as admin:
        for _ in range(60):
            found = admin.execute(
                "SELECT result_hash,submitted_at FROM ops.scrape_results WHERE job_id=%s",
                (lease.job_id,),
            ).fetchone()
            assert found is not None
            reviewed = min(
                admin.execute("SELECT clock_timestamp()").fetchone()[0],
                datetime.now(UTC),
            )
            if reviewed >= found[1]:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("fixture clock drift exceeds review window")
        admin.execute(
            """INSERT INTO ops.scrape_reviews
               (job_id,result_hash,decision,reviewer_ref,evidence_ref,units,reviewed_at)
               VALUES (%s,%s,'checked','fixture reviewer','synthetic values',%s,%s)""",
            (lease.job_id, found[0], Jsonb({row["series_id"]: "percent"}), reviewed),
        )
    with psycopg.connect(market_dsn) as market:
        assert promote_reviewed(market, lease.job_id) == "promoted"


def main() -> None:
    if os.environ.get("AUTOAXE_DISPOSABLE_DB") != "true":
        raise RuntimeError("disposable fixture flag required")
    admin_dsn = os.environ["AUTOAXE_FIXTURE_ADMIN_DSN"]
    market_dsn = os.environ["AUTOAXE_FIXTURE_MARKET_WRITE_DSN"]
    app_dsn = os.environ["AUTOAXE_FIXTURE_APP_RUNTIME_DSN"]
    with psycopg.connect(admin_dsn, dbname="postgres") as admin:
        if admin.execute("SELECT current_database(),current_user").fetchone() != (
            "postgres",
            "fixture_admin",
        ):
            raise RuntimeError("unexpected fixture admin")
    prepare(admin_dsn)
    direct = reserve(market_dsn, DIRECT)
    publish(admin_dsn, market_dsn, direct, candidate(False))
    with psycopg.connect(market_dsn) as market:
        assert archive_needed(market) is False
        assert schedule_due(market, ARCHIVE) == "not_due"

    with psycopg.connect(admin_dsn, dbname="autoaxe_market") as admin:
        admin.execute(
            "UPDATE ops.scrape_schedule SET next_due_at=clock_timestamp()-interval '1 second' "
            "WHERE source_id=%s",
            (DIRECT,),
        )
    retry = reserve(market_dsn, DIRECT)
    with psycopg.connect(market_dsn) as market:
        assert (
            fail(
                market,
                retry.job_id,
                retry.source_id,
                retry.lease_token,
                retry.nonce,
                reason="transport",
            )
            == "failed"
        )
        assert archive_needed(market)
    archived = reserve(market_dsn, ARCHIVE)
    publish(admin_dsn, market_dsn, archived, candidate(True))

    subject = os.environ["AUTOAXE_OWNER_SUBJECT_REF"]
    with psycopg.connect(admin_dsn, dbname="autoaxe_app") as admin:
        admin.execute(
            """INSERT INTO identity.user_grants(subject_ref,role,scopes)
               VALUES (%s,'viewer','["indicators:read"]'::jsonb)
               ON CONFLICT(subject_ref) DO UPDATE SET revoked_at=NULL,
               scopes=EXCLUDED.scopes""",
            (subject,),
        )
    with psycopg.connect(app_dsn) as app:
        session, _ = create_session(
            app, subject, ISSUER, datetime.now(UTC) + timedelta(hours=1)
        )

    path = "/api/v1/dashboard/authorized/market/"
    with httpx.Client(
        base_url="http://api:8000", timeout=10, trust_env=False
    ) as client:
        assert client.get(path + "US_FED_RATE_PROBABILITY").status_code == 401
        assert client.get("/api/v1/auth/session").status_code == 401
        client.cookies.set("__Host-autoaxe-sid", session, path="/")
        assert client.get("/api/v1/auth/session").status_code == 200
        direct_response = client.get(path + "US_FED_RATE_PROBABILITY?limit=1")
        archive_response = client.get(path + "US_FED_RATE_PROBABILITY_ARCHIVE?limit=1")
        if direct_response.status_code != 200 or archive_response.status_code != 200:
            raise RuntimeError("authenticated BFF could not read fixture observations")
        direct_result, archive_result = direct_response.json(), archive_response.json()
        assert direct_result["data"][0]["fedwatch"]["meetings"][0]["hike"] == "7"
        assert archive_result["data"][0]["fedwatch"]["meetings"][0]["hike"] == "12"
        assert archive_result["data"][0]["fedwatch"]["archive_format"] == "csv"
        assert direct_result["meta"]["collector_status"] == "unknown"

    cache = Path(os.environ["AUTOAXE_E2E_CACHE"])
    cache.mkdir(parents=True, exist_ok=True)
    secret_path = cache / "phase2-local-e2e-session.json"
    secret_path.write_text(
        json.dumps({"session": session, "expected_hike": "12"}), encoding="utf-8"
    )
    secret_path.chmod(0o600)
    print(
        json.dumps(
            {
                "result": "PASS",
                "scope": "isolated-fixture-only",
                "direct": "quarantined-reviewed-persisted",
                "direct_failure": "stored",
                "archive": "quarantined-reviewed-persisted",
                "bff": "401_without_session;200_with_session",
                "primary_hike": "7",
                "fallback_hike": "12",
                "browser_session_saved": True,
            }
        )
    )


if __name__ == "__main__":
    main()

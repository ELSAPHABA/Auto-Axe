"""CNN-only end-to-end smoke against disposable PostgreSQL and running API.

Uses the actual JSON parser and PostgreSQL lease, quarantine and review
functions. The scraper worker and mTLS broker are tested separately. Source
requests are replaced by synthetic bytes. Never run in prod.
"""

import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg
from autoaxe.application.scrape_broker import (
    claim,
    complete,
    fail,
    heartbeat,
    promote_reviewed,
    schedule_due,
)
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session
from psycopg.types.json import Jsonb

sys.path.insert(0, "/run/scraper-src")
from autoaxe_scraper.cnn_graphs import BLOCKS, COMPARISONS, MA
from autoaxe_scraper.transport import parse_cnn_json

SOURCE = "cnn"
SERIES = "CNN_FEAR_GREED_CNN"
ISSUER = "https://idp.example.test/realms/fixture"


def wire_document() -> bytes:
    """Synthetic source-shaped JSON, not a real CNN response or capture."""
    stamp = datetime.now(UTC) - timedelta(minutes=3)
    epoch = int(stamp.timestamp() * 1000)
    data: dict[str, Any] = {
        "fear_and_greed": {
            "score": 32,
            "rating": "fear",
            "timestamp": stamp.isoformat(),
            **dict.fromkeys(COMPARISONS, 40.5),
        }
    }
    for key in BLOCKS:
        data[key] = {
            "timestamp": epoch,
            "data": [
                {
                    "x": epoch - i * 86_400_000,
                    "y": 32 if key == BLOCKS[0] else 123.456,
                    "rating": "fear",
                }
                for i in range(2)
            ],
            **({} if key in MA else {"score": 32, "rating": "fear"}),
        }
    return json.dumps(data, separators=(",", ":")).encode("utf-8")


def main() -> None:
    if os.environ.get("AUTOAXE_DISPOSABLE_DB") != "true":
        raise RuntimeError("fixture DB is mandatory")
    admin_dsn = os.environ["AUTOAXE_FIXTURE_ADMIN_DSN"]
    runtime_dsn = os.environ["AUTOAXE_FIXTURE_MARKET_WRITE_DSN"]
    app_dsn = os.environ["AUTOAXE_FIXTURE_APP_RUNTIME_DSN"]
    with psycopg.connect(admin_dsn) as admin:
        assert admin.execute("SELECT current_database(),current_user").fetchone() == (
            "postgres",
            "fixture_admin",
        )
    with psycopg.connect(admin_dsn, dbname="autoaxe_market") as admin:
        admin.execute(
            "UPDATE ops.scrape_jobs SET status='revoked' "
            "WHERE source_id=%s AND status IN ('queued','leased')",
            (SOURCE,),
        )
        admin.execute("DELETE FROM ops.poll_circuits WHERE source_id=%s", (SOURCE,))
        admin.execute(
            "UPDATE ops.scrape_schedule SET next_due_at=clock_timestamp()-interval '1 second' "
            "WHERE source_id=%s",
            (SOURCE,),
        )
        set_permission(
            admin,
            SOURCE,
            approved=True,
            evidence="synthetic CNN fixture E2E",
            fetch=True,
            storage=True,
            redistribution=False,
            trading=False,
        )
        version = admin.execute(
            "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
            (SOURCE,),
        ).fetchone()[0]
        admin.execute(
            """INSERT INTO ops.scrape_adapter_grants
               (source_id,permission_version,adapter_version,schema_version,
                mapping_versions,interval_seconds,evidence_ref)
               VALUES (%s,%s,1,1,%s,300,'synthetic CNN fixture E2E')""",
            (SOURCE, version, Jsonb({SERIES: 1})),
        )
    with psycopg.connect(runtime_dsn) as conn:
        assert schedule_due(conn, SOURCE) == "scheduled"

    # Exercise the same lease, parser and result code as the network worker.
    # Transport and worker control flow are tested in the scraper environment.
    parsed = parse_cnn_json(wire_document())
    assert parsed["value"] == "32" and parsed["category"] == "Fear"
    with psycopg.connect(runtime_dsn) as conn:
        lease = claim(conn, source=SOURCE, scheduled_only=True)
        assert lease is not None
    with psycopg.connect(runtime_dsn) as conn:
        assert heartbeat(conn, lease.job_id, lease.lease_token, lease.nonce)
        assert (
            complete(
                conn, lease.job_id, SOURCE, lease.lease_token, lease.nonce, [parsed]
            )
            == "quarantined"
        )
    with psycopg.connect(runtime_dsn) as conn:
        job, digest, submitted = conn.execute(
            """SELECT j.id,r.result_hash,r.submitted_at FROM ops.scrape_jobs j
               JOIN ops.scrape_results r ON r.job_id=j.id
               WHERE j.source_id=%s AND j.status='quarantined'
               ORDER BY j.created_at DESC LIMIT 1""",
            (SOURCE,),
        ).fetchone()
        assert (
            conn.execute(
                "SELECT count(*) FROM market.observations WHERE series_id=%s "
                "AND permission_version=%s",
                (SERIES, version),
            ).fetchone()[0]
            == 0
        )
        try:
            promote_reviewed(conn, str(job))
        except ValueError:
            pass
        else:
            raise AssertionError("unreviewed CNN result cannot be promoted")
    with psycopg.connect(admin_dsn, dbname="autoaxe_market") as admin:
        for _ in range(60):
            reviewed = min(
                admin.execute("SELECT clock_timestamp()").fetchone()[0],
                datetime.now(UTC),
            )
            if reviewed >= submitted:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("clock skew prevented review")
        admin.execute(
            """INSERT INTO ops.scrape_reviews
               (job_id,result_hash,decision,reviewer_ref,evidence_ref,units,reviewed_at)
               VALUES (%s,%s,'checked','synthetic fixture reviewer','synthetic only',%s,%s)""",
            (job, digest, Jsonb({SERIES: "index"}), reviewed),
        )
    with psycopg.connect(runtime_dsn) as conn:
        assert promote_reviewed(conn, str(job)) == "promoted"
        assert promote_reviewed(conn, str(job)) == "duplicate"
        assert (
            conn.execute(
                "SELECT count(*) FROM indicators.cnn_graph_points WHERE permission_version=%s",
                (version,),
            ).fetchone()[0]
            == 27
        )

    subject = os.environ["AUTOAXE_OWNER_SUBJECT_REF"]
    with psycopg.connect(admin_dsn, dbname="autoaxe_app") as admin:
        admin.execute(
            """INSERT INTO identity.user_grants(subject_ref,role,scopes)
               VALUES (%s,'viewer','["indicators:read"]'::jsonb)
               ON CONFLICT(subject_ref) DO UPDATE SET revoked_at=NULL,
               scopes=EXCLUDED.scopes""",
            (subject,),
        )
    with psycopg.connect(app_dsn) as conn:
        session, _ = create_session(
            conn, subject, ISSUER, datetime.now(UTC) + timedelta(hours=1)
        )
    with httpx.Client(
        base_url="http://api:8000", trust_env=False, timeout=10
    ) as client:
        assert client.get("/api/v1/dashboard/authorized/cnn").status_code == 401
        client.cookies.set("__Host-autoaxe-sid", session, path="/")
        snapshot = client.get("/api/v1/dashboard/authorized/snapshot")
        assert snapshot.status_code == 200
        assert any(p["series_id"] == SERIES for p in snapshot.json()["data"])
        response = client.get("/api/v1/dashboard/authorized/cnn")
        assert response.status_code == 200
        body = response.json()
        assert body["current"]["score"] == "32"
        assert body["current"]["rating"] == "Fear"
        assert len(body["graphs"]) == 17
        assert body["graphs"]["market_volatility_vix"][-1]["value"] == "123.456"

    # Verify a genuine persistent source circuit for a later failed job.
    with psycopg.connect(admin_dsn, dbname="autoaxe_market") as admin:
        admin.execute(
            "UPDATE ops.scrape_schedule SET next_due_at=clock_timestamp()-interval '1 second' "
            "WHERE source_id=%s",
            (SOURCE,),
        )
    with psycopg.connect(runtime_dsn) as conn:
        assert schedule_due(conn, SOURCE) == "scheduled"

    with psycopg.connect(runtime_dsn) as conn:
        second = claim(conn, source=SOURCE, scheduled_only=True)
        assert second is not None
        assert (
            fail(
                conn,
                second.job_id,
                SOURCE,
                second.lease_token,
                second.nonce,
                reason="http",
                http_status=429,
                retry_header="900",
            )
            == "failed"
        )
    with psycopg.connect(runtime_dsn) as conn:
        assert (
            conn.execute(
                "SELECT reason FROM ops.poll_circuits WHERE source_id=%s", (SOURCE,)
            ).fetchone()[0]
            == "http_429"
        )
        assert schedule_due(conn, SOURCE) == "blocked"

    # Fixture-only clock advance to test the actual HTTP 418 observed from
    # CNN: unlike 429, it must require intervention, never a timed retry.
    with psycopg.connect(admin_dsn, dbname="autoaxe_market") as admin:
        admin.execute(
            "UPDATE ops.poll_circuits SET retry_at=clock_timestamp()-interval '1 second' "
            "WHERE source_id=%s",
            (SOURCE,),
        )
        admin.execute(
            "UPDATE ops.scrape_schedule SET next_due_at=clock_timestamp()-interval '1 second' "
            "WHERE source_id=%s",
            (SOURCE,),
        )
    with psycopg.connect(runtime_dsn) as conn:
        assert schedule_due(conn, SOURCE) == "scheduled"
    with psycopg.connect(runtime_dsn) as conn:
        third = claim(conn, source=SOURCE, scheduled_only=True)
        assert third is not None
        assert (
            fail(
                conn,
                third.job_id,
                SOURCE,
                third.lease_token,
                third.nonce,
                reason="http",
                http_status=418,
            )
            == "failed"
        )
    with psycopg.connect(runtime_dsn) as conn:
        assert conn.execute(
            "SELECT blocked,retry_at,reason FROM ops.poll_circuits WHERE source_id=%s",
            (SOURCE,),
        ).fetchone() == (True, None, "http_418")
        assert schedule_due(conn, SOURCE) == "blocked"
        assert conn.execute(
            "SELECT status,reason FROM ops.collector_health WHERE series_id=%s",
            (SERIES,),
        ).fetchone() == ("blocked", "http_418")
        assert (
            conn.execute(
                "SELECT count(*) FROM market.observations WHERE series_id=%s "
                "AND permission_version=%s",
                (SERIES, version),
            ).fetchone()[0]
            == 1
        )

    with httpx.Client(
        base_url="http://api:8000", trust_env=False, timeout=10
    ) as client:
        client.cookies.set("__Host-autoaxe-sid", session, path="/")
        response = client.get("/api/v1/dashboard/authorized/snapshot")
        assert response.status_code == 200
        point = next(
            row for row in response.json()["data"] if row["series_id"] == SERIES
        )
        assert point["value"] == "32" and point["collector_status"] == "blocked"

    cache = Path(os.environ["AUTOAXE_E2E_CACHE"])
    cache.mkdir(parents=True, exist_ok=True)
    secret_path = cache / "phase2-cnn-e2e-session.json"
    secret_path.write_text(json.dumps({"session": session}), encoding="utf-8")
    secret_path.chmod(0o600)
    print(
        json.dumps(
            {
                "result": "PASS",
                "source": SOURCE,
                "synthetic_score": "32",
                "graph_keys": 17,
                "graph_points": 27,
                "bff": "401/200",
                "failed_request_circuit": "429:900;418:persistent_block",
                "browser_session_saved": True,
            }
        )
    )


if __name__ == "__main__":
    main()

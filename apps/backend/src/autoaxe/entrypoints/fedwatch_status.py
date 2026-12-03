"""Read-only operator evidence for the existing FedWatch collection database.

Reports workflow metadata, not market data or credentials.
Never schedules a collection, alters a circuit or promotes data.
"""

import json
import os
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection

from autoaxe.application.scrape_broker import (
    FEDWATCH_CAPTURES_PER_24H,
    adapter_grant,
    archive_needed,
    fedwatch_window,
    permission,
)
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.fedwatch import ARCHIVE_SID, ARCHIVE_SOURCE, SID
from autoaxe.infrastructure.market_store import PermissionDenied


def inspect_source(conn: Connection[Any], source: str, series: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "source": source,
        "scheduler_ready": False,
        "latest_job": None,
        "latest_checked_receipt": None,
    }
    try:
        version = permission(conn, source)
    except PermissionDenied:
        return result
    try:
        result["interval_seconds"] = adapter_grant(conn, source, version)
        result["scheduler_ready"] = True
    except PermissionDenied:
        pass
    job = conn.execute(
        """SELECT j.id,j.status,j.created_at,r.review_status,r.result_hash,r.submitted_at
           FROM ops.scrape_jobs j LEFT JOIN ops.scrape_results r ON r.job_id=j.id
           WHERE j.source_id=%s AND j.permission_version=%s
           AND j.schedule_interval_seconds IS NOT NULL
           ORDER BY j.created_at DESC,j.id DESC LIMIT 1""",
        (source, version),
    ).fetchone()
    if job:
        result["latest_job"] = {
            "id": str(job[0]),
            "status": job[1],
            "created_at": job[2].isoformat(),
            "review_status": job[3],
            "result_sha256": job[4],
            "submitted_at": job[5].isoformat() if job[5] else None,
        }
    # A checked label alone is insufficient: require the independent review,
    # matching payload hash, promotion receipt and actual persisted observation.
    receipt = conn.execute(
        """SELECT j.id,j.result_hash,r.result_hash,v.result_hash,p.result_hash,
                  r.payload,p.observation_ids,p.promoted_at,r.submitted_at,v.reviewed_at
           FROM ops.scrape_jobs j
           JOIN ops.scrape_results r ON r.job_id=j.id
           JOIN ops.scrape_reviews v ON v.job_id=j.id
           JOIN ops.scrape_promotions p ON p.job_id=j.id
           WHERE j.source_id=%s AND j.permission_version=%s
           AND j.schedule_interval_seconds IS NOT NULL AND j.status='succeeded'
           AND r.review_status='checked' AND v.decision='checked'
           ORDER BY p.promoted_at DESC,j.id DESC LIMIT 1""",
        (source, version),
    ).fetchone()
    if receipt:
        payload, ids = receipt[5], receipt[6]
        candidates = payload.get("candidates", []) if isinstance(payload, dict) else []
        valid = (
            receipt[1] == receipt[2] == receipt[3] == receipt[4] == canonical_sha256(payload)
            and receipt[8] <= receipt[9] <= receipt[7]
            and isinstance(ids, list)
            and len(ids) == 1
            and isinstance(candidates, list)
            and len(candidates) == 1
            and isinstance(candidates[0], dict)
            and payload.get("source_id") == source
            and candidates[0].get("series_id") == series
        )
        persisted = False
        if valid:
            try:
                candidate = candidates[0]
                observation_id = UUID(str(ids[0]))
                value = Decimal(candidate["value"])
            except (ValueError, TypeError, KeyError, InvalidOperation):
                valid = False
            else:
                row = conn.execute(
                    """SELECT o.value,o.source_event_at,o.quality,o.metadata
                       FROM market.source_events e JOIN market.observations o
                       USING (partition_at,observation_id)
                       WHERE e.observation_id=%s AND o.series_id=%s
                       AND o.permission_version=%s""",
                    (observation_id, series, version),
                ).fetchone()
                if row:
                    persisted = bool(
                        value.is_finite()
                        and row[0] is not None
                        and row[0] == value
                        and row[1] is None
                        and row[2] == "manual_checked"
                        and isinstance(row[3], dict)
                        and row[3].get("automated_trading_allowed") is False
                        and row[3].get("fedwatch") == candidate.get("details")
                    )
        result["latest_checked_receipt"] = {
            "job_id": str(receipt[0]),
            "promoted_at": receipt[7].isoformat(),
            "integrity_verified": bool(valid and persisted),
        }
    return result


def status(conn: Connection[Any]) -> dict[str, Any]:
    # Must be the first statement on a new connection.
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    if conn.execute("SELECT current_database(),current_user").fetchone() != (
        "autoaxe_market",
        "autoaxe_market_runtime",
    ):
        raise PermissionDenied("wrong operational database or role")
    used, oldest = fedwatch_window(conn)
    return {
        "scope": "existing_database_read_only",
        "capture_window_24h": {
            "used": used,
            "remaining": max(0, FEDWATCH_CAPTURES_PER_24H - used),
            "next_available_at": (
                (oldest + timedelta(hours=24)).isoformat()
                if oldest is not None and used >= FEDWATCH_CAPTURES_PER_24H
                else None
            ),
        },
        "fallback_needed_by_primary": archive_needed(conn),
        "sources": [
            inspect_source(conn, "cme_fedwatch", SID),
            inspect_source(conn, ARCHIVE_SOURCE, ARCHIVE_SID),
        ],
    }


def main() -> None:
    try:
        with psycopg.connect(
            os.environ["AUTOAXE_SCRAPE_BROKER_MARKET_DSN"], connect_timeout=3
        ) as conn:
            conn.execute("SET statement_timeout = '5s'")
            # SET outside the status transaction; no persistent DB change.
            conn.commit()
            report = status(conn)
    except Exception:
        raise SystemExit(
            "FedWatch read-only database status unavailable; inspect privately"
        ) from None
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

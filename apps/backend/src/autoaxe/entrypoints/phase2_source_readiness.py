"""Read-only Phase 2 source inventory. Never enables a source or verifies rights.

Explicitly opt into inspecting an already-authorized market read connection.
Only registry facts and current latest-head coverage are reported, not market
values, evidence references, DSNs or other private payloads. Typed/event
ledgers and independent provider, SEC, freshness and operating proofs remain
separate acceptance requirements.
"""

import argparse
import json
import os
from datetime import datetime
from typing import Any

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row

from autoaxe.domain.catalog import SOURCE_URLS, catalog
from autoaxe.domain.types import utc_string
from autoaxe.infrastructure.market_store import verify_connection


def summarize(rows: list[dict[str, Any]], cutoff: datetime) -> dict[str, Any]:
    expected: dict[str, set[str]] = {source: set() for source in SOURCE_URLS}
    for series in catalog().values():
        expected[series.source_id].add(series.id)
    found = {row["source_id"]: row for row in rows}
    sources = []
    for source, series_ids in sorted(expected.items()):
        row = found.get(source)
        if row is None:
            sources.append(
                {
                    "source_id": source,
                    "registry_status": "missing",
                    "expected_catalog_series": len(series_ids),
                    "registered_expected_catalog_series": 0,
                    "current_nonnull_market_heads": 0,
                    "rights_independently_verified": False,
                }
            )
            continue
        registered = set(row["registered_series"] or ())
        heads = set(row["current_heads"] or ()) & registered & series_ids
        configured = (
            row["permission_status"] == "approved"
            and row["enabled"]
            and row["free_only"]
            and row["allow_fetch"]
            and row["allow_storage"]
            and row["evidence_present"]
            and row["verified_at"] is not None
            and row["verified_at"] <= cutoff
        )
        sources.append(
            {
                "source_id": source,
                "registry_status": row["permission_status"],
                "enabled": row["enabled"],
                "free_only": row["free_only"],
                "permission_version": row["permission_version"],
                "configured_fetch": row["allow_fetch"],
                "configured_storage": row["allow_storage"],
                "configured_redistribution": row["allow_redistribution"],
                "configured_trading": row["allow_trading"],
                "evidence_reference_present": row["evidence_present"],
                "fetch_storage_configuration_complete": bool(configured),
                "expected_catalog_series": len(series_ids),
                "registered_expected_catalog_series": len(registered & series_ids),
                "current_nonnull_market_heads": len(heads),
                "rights_independently_verified": False,
            }
        )
    return {
        "status": "inventory_only",
        "snapshot_utc": utc_string(cutoff),
        "scope": "registry_and_current_nonnull_market_heads",
        "source_count": len(sources),
        "unexpected_registry_source_count": len(found.keys() - expected.keys()),
        "sources": sources,
        "phase2_acceptance": "VALIDATION_PENDING",
        "provider_requests": 0,
        "database_mutations": 0,
    }


def inspect(conn: Connection[Any]) -> dict[str, Any]:
    # First transaction statement: no mutation possible even if DB policy drifts.
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    conn.execute("SET LOCAL statement_timeout = '5s'")
    conn.execute("SET LOCAL lock_timeout = '1s'")
    verify_connection(conn, write=False)
    clock = conn.execute("SELECT transaction_timestamp()").fetchone()
    assert clock is not None
    cutoff = clock[0]
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            """SELECT r.source_id,r.permission_status,r.enabled,r.free_only,
                 r.permission_version,r.allow_fetch,r.allow_storage,
                 r.allow_redistribution,r.allow_trading,r.verified_at,
                 COALESCE(r.evidence_ref ~ '[^[:space:]]',false) AS evidence_present,
                 array_agg(s.series_id) FILTER (WHERE s.series_id IS NOT NULL)
                   AS registered_series,
                 array_agg(s.series_id) FILTER (WHERE o.observation_id IS NOT NULL
                   AND o.permission_version=r.permission_version
                   AND o.mapping_version=s.mapping_version
                   AND o.available_at<=%s AND o.ingested_at<=%s
                   AND o.value IS NOT NULL) AS current_heads
               FROM catalog.source_registry r
               LEFT JOIN catalog.series s USING(source_id)
               LEFT JOIN market.latest_observations l USING(series_id)
               LEFT JOIN market.observations o ON o.partition_at=l.partition_at
                 AND o.observation_id=l.observation_id AND o.series_id=s.series_id
               GROUP BY r.source_id ORDER BY r.source_id""",
            (cutoff, cutoff),
        ).fetchall()
    return summarize(rows, cutoff)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--inspect-db",
        action="store_true",
        help="Use existing AUTOAXE_MARKET_READ_DSN, read-only; no grants",
    )
    args = parser.parse_args()
    dsn = os.getenv("AUTOAXE_MARKET_READ_DSN")
    if not args.inspect_db or not dsn:
        print(
            json.dumps(
                {
                    "status": "blocked",
                    "reason": "explicit_read_only_opt_in_and_configured_dsn_required",
                    "phase2_acceptance": "VALIDATION_PENDING",
                    "provider_requests": 0,
                    "database_mutations": 0,
                }
            )
        )
        raise SystemExit(2)
    try:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            report = inspect(conn)
    except Exception:
        # Driver errors can include secrets or infrastructure addresses.
        raise SystemExit("readiness inspection refused or unavailable; inspect privately") from None
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()

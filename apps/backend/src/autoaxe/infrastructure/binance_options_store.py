"""Append-only authorized contract snapshots and cutoff-based inventory reads."""

from datetime import datetime
from typing import Any
from uuid import uuid4

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from autoaxe.domain.binance_options import SOURCE, OptionSnapshot
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.types import utc_datetime
from autoaxe.infrastructure.event_store import require_event_permission
from autoaxe.infrastructure.market_store import PermissionDenied, verify_connection


def store_snapshot(conn: Connection[Any], snapshot: OptionSnapshot, version: int) -> bool:
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("source:" + SOURCE,))
    if require_event_permission(conn, SOURCE) != version:
        raise PermissionDenied("options grant changed")
    rows = list(snapshot.contracts)
    inserted = conn.execute(
        """INSERT INTO indicators.binance_options_snapshots
           (id,source_id,permission_version,server_at,captured_at,available_at,
            raw_sha256,content_hash,contracts)
           VALUES (%s,%s,%s,%s,%s,GREATEST(clock_timestamp(),%s::timestamptz),%s,%s,%s)
           ON CONFLICT(source_id,permission_version,raw_sha256) DO NOTHING RETURNING id""",
        (
            str(uuid4()),
            SOURCE,
            version,
            snapshot.server_at,
            snapshot.captured_at,
            # Preserve the observed receipt clock. If the DB clock lags, keep
            # the row invisible until the later time; never backdate availability.
            snapshot.captured_at,
            snapshot.raw_sha256,
            canonical_sha256(rows),
            Jsonb(rows),
        ),
    ).fetchone()
    return inserted is not None


def query_snapshot(
    conn: Connection[Any],
    cutoff: datetime,
    *,
    private_use: bool,
    underlying: str | None,
    offset: int,
    limit: int,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], int]:
    verify_connection(conn, write=False)
    cutoff = utc_datetime(cutoff)
    if not 0 <= offset <= 10000 or not 1 <= limit <= 200:
        raise ValueError("invalid options page")
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            """SELECT s.id::text AS snapshot_id,s.server_at,s.captured_at,
                  s.available_at,s.raw_sha256,s.content_hash,s.contracts
               FROM indicators.binance_options_snapshots s
               JOIN catalog.source_registry r USING(source_id,permission_version)
               WHERE s.available_at<=%s AND r.permission_status='approved' AND r.enabled
                 AND r.free_only AND r.allow_fetch AND r.allow_storage
                 AND r.verified_at<=clock_timestamp()
                 AND r.evidence_ref ~ '[^[:space:]]'
                 AND (r.allow_redistribution OR %s::boolean)
               ORDER BY s.available_at DESC,s.id DESC LIMIT 1""",
            (cutoff, private_use),
        ).fetchone()
    if row is None:
        return None, [], 0
    contracts = row.pop("contracts")
    if canonical_sha256(contracts) != row["content_hash"]:
        raise PermissionDenied("options snapshot hash mismatch")
    row["contract_count"] = len(contracts)
    selected = [c for c in contracts if underlying is None or c["underlying"] == underlying]
    page = []
    for item in selected[offset : offset + limit]:
        expiry = datetime.fromisoformat(item["expiry_at"])
        # Countdown refers to the captured contract's nominal expiry only.
        page.append(
            {
                **item,
                "calendar_days_to_expiry": (expiry.date() - cutoff.date()).days
                if expiry >= cutoff
                else None,
            }
        )
    return row, page, len(selected)

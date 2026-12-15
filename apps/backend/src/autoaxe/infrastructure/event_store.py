"""PIT revision persistence for approved official economic events.

No inferred publication time, no overwrite of historical actuals, and no
implicit permission escalation. Caller owns the transaction.
"""

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from autoaxe.domain.calendars import (
    CalendarEvidence,
    EventRevision,
    FredRealtimeWindow,
    PolicyReviewEvidence,
)
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.economic_linkage import LinkResult, actual_identity, link_actuals
from autoaxe.domain.policy_decision_scope import KINDS, METRICS
from autoaxe.domain.types import utc_datetime
from autoaxe.infrastructure.market_store import PermissionDenied, verify_connection

OFFICIAL_EVENT_SOURCES = frozenset(
    {"bls", "bea", "census", "fed", "sec_edgar", "fred", "boj", "boe", "ecb"}
)


def require_event_permission(conn: Connection[Any], source_id: str) -> int:
    """Official release persistence is allowed only by a versioned admin grant."""
    verify_connection(conn, write=True)
    if source_id not in OFFICIAL_EVENT_SOURCES and source_id not in ("nvda_ir", "binance_options"):
        raise PermissionDenied("unrecognized official event source")
    row = conn.execute(
        """SELECT permission_status,enabled,free_only,allow_fetch,allow_storage,
                  verified_at<=clock_timestamp(),evidence_ref,permission_version
           FROM catalog.source_registry WHERE source_id=%s""",
        (source_id,),
    ).fetchone()
    if (
        not row
        or tuple(row[:5]) != ("approved", True, True, True, True)
        or row[5] is not True
        or not row[6]
        or not row[6].strip()
    ):
        raise PermissionDenied("official event source not approved")
    return int(row[7])


def persist_event(
    conn: Connection[Any],
    event: EventRevision,
    *,
    expected_permission_version: int | None = None,
) -> tuple[EventRevision, bool]:
    """Serialize source/event revisions using an advisory transaction lock.

    A correction with identical semantic content is a no-op. The new revision
    receives its own observed first_seen_at, never the original release date.
    """
    verify_connection(conn, write=True)
    if event.source_id not in OFFICIAL_EVENT_SOURCES:
        raise PermissionDenied("unrecognized official event source")
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
        (f"source:{event.source_id}",),
    )
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
        (f"event:{event.source_id}:{event.event_key}",),
    )
    permission_version = require_event_permission(conn, event.source_id)
    if (
        expected_permission_version is not None
        and expected_permission_version != permission_version
    ):
        raise PermissionDenied("official source approval changed during collection")
    if (
        event.capture_permission_version is not None
        and event.capture_permission_version != permission_version
    ):
        raise PermissionDenied("official response grant mismatch")
    metric = event.event_key.partition(":")[0]
    if any(metric in metrics for metrics in METRICS.values()) and metric not in METRICS.get(
        event.source_id, {}
    ):
        raise PermissionDenied("policy decision source mismatch")
    if metric in METRICS.get(event.source_id, {}):
        proof = event.policy_review
        if proof is None:
            raise PermissionDenied("independent policy review required")
        review = conn.execute(
            """SELECT candidate,candidate_hash,reviewed_at
               FROM ops.official_document_reviews
               WHERE id=%s AND source_id=%s AND permission_version=%s""",
            (proof.review_id, event.source_id, permission_version),
        ).fetchone()
        if (
            not review
            or canonical_sha256(review[0]) != proof.candidate_hash
            or review[1] != proof.candidate_hash
        ):
            raise PermissionDenied("policy review evidence mismatch")
        candidate = review[0]
        endpoint, _, day = event.event_key.partition(":")
        bound = METRICS[event.source_id][endpoint]
        if (
            KINDS.get(candidate.get("kind")) != event.source_id
            or candidate.get("decision_date") != day
            or candidate.get("source_url") != event.source_url
            or candidate.get("document_sha256") != proof.document_sha256
            or candidate.get("effective_date")
            != (proof.effective_date.isoformat() if proof.effective_date else None)
            or event.actual != candidate.get(bound)
            or event.unit != "percent"
            or event.scheduled_at is not None
            or event.forecast is not None
            or event.previous is not None
            or event.first_seen_at != datetime.fromisoformat(candidate["first_seen_at"])
            or event.released_at
            != (
                datetime.fromisoformat(candidate["issued_at"])
                if candidate.get("issued_at")
                else None
            )
            or not event.first_seen_at <= review[2] <= event.available_at
        ):
            raise PermissionDenied("policy review candidate mismatch")
    data: dict[str, Any] = {
        "scheduled_at": event.scheduled_at.isoformat() if event.scheduled_at else None,
        "released_at": event.released_at.isoformat() if event.released_at else None,
        "actual": event.actual,
        "forecast": event.forecast,
        "previous": event.previous,
        "unit": event.unit,
        "source_url": event.source_url,
    }
    if event.calendar is not None:
        data["calendar"] = {
            "title": event.calendar.title,
            "date_only": event.calendar.date_only.isoformat() if event.calendar.date_only else None,
            "status": event.calendar.status,
        }
    if event.policy_review is not None:
        # Document content changes are meaningful, even at an unchanged rate.
        # Review ID and receipt timestamps are not economic content identity.
        data["policy_document_sha256"] = event.policy_review.document_sha256
        if event.policy_review.effective_date is not None:
            data["policy_effective_date"] = event.policy_review.effective_date.isoformat()
    content_hash = canonical_sha256(data)
    with conn.cursor(row_factory=dict_row) as cur:
        previous = cur.execute(
            """SELECT * FROM indicators.event_calendar
               WHERE source_id=%s AND event_uid=%s
               ORDER BY revision DESC LIMIT 1""",
            (event.source_id, event.event_key),
        ).fetchone()
    if previous and previous["provenance"].get("content_hash") == content_hash:
        return _event_from_row(previous), False
    if previous and (
        event.first_seen_at < previous["first_seen_at"]
        or event.available_at < previous["available_at"]
    ):
        raise ValueError("official correction regresses observation time")
    revision = (int(previous["revision"]) if previous else 0) + 1
    result = replace(
        event,
        revision=revision,
        capture_permission_version=permission_version if event.response_sha256 else None,
    )
    conn.execute(
        """INSERT INTO indicators.event_calendar(
           id,source_id,event_uid,revision,scheduled_at,released_at,first_seen_at,
           available_at,actual,forecast,previous,unit,source_url,provenance)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            str(uuid4()),
            event.source_id,
            event.event_key,
            revision,
            event.scheduled_at,
            event.released_at,
            event.first_seen_at,
            event.available_at,
            Decimal(event.actual) if event.actual else None,
            Decimal(event.forecast) if event.forecast else None,
            Decimal(event.previous) if event.previous else None,
            event.unit,
            event.source_url,
            Jsonb(
                {
                    "content_hash": content_hash,
                    "permission_version": permission_version,
                    **(
                        {"response_sha256": event.response_sha256}
                        if event.response_sha256 is not None
                        else {}
                    ),
                    **(
                        {
                            "policy_review": {
                                "review_id": event.policy_review.review_id,
                                "candidate_hash": event.policy_review.candidate_hash,
                                "document_sha256": event.policy_review.document_sha256,
                                "effective_date": event.policy_review.effective_date.isoformat()
                                if event.policy_review.effective_date is not None
                                else None,
                            },
                        }
                        if event.policy_review is not None
                        else {}
                    ),
                    **({"calendar": data["calendar"]} if event.calendar is not None else {}),
                    **(
                        {
                            "fred_realtime_window": {
                                "start": event.fred_realtime_window.start.isoformat(),
                                "end": event.fred_realtime_window.end.isoformat(),
                            }
                        }
                        if event.fred_realtime_window is not None
                        else {}
                    ),
                }
            ),
        ),
    )
    return result, True


def _event_from_row(row: dict[str, Any]) -> EventRevision:
    metadata = row["provenance"].get("calendar")
    calendar = None
    if metadata is not None:
        if not isinstance(metadata, dict) or set(metadata) != {"title", "date_only", "status"}:
            raise ValueError("invalid persisted calendar evidence")
        calendar = CalendarEvidence(
            metadata["title"],
            date.fromisoformat(metadata["date_only"]) if metadata["date_only"] else None,
            metadata["status"],
        )
    window = row["provenance"].get("fred_realtime_window")
    review = row["provenance"].get("policy_review")
    return EventRevision(
        row["event_uid"],
        row["source_id"],
        row["scheduled_at"],
        row["released_at"],
        row["first_seen_at"],
        row["available_at"],
        str(row["actual"]) if row["actual"] is not None else None,
        str(row["forecast"]) if row["forecast"] is not None else None,
        str(row["previous"]) if row["previous"] is not None else None,
        row["unit"],
        int(row["revision"]),
        row["source_url"],
        calendar,
        FredRealtimeWindow(date.fromisoformat(window["start"]), date.fromisoformat(window["end"]))
        if window is not None
        else None,
        PolicyReviewEvidence(
            review["review_id"],
            review["candidate_hash"],
            review["document_sha256"],
            date.fromisoformat(review["effective_date"]) if review.get("effective_date") else None,
        )
        if review is not None
        else None,
        row["provenance"].get("response_sha256"),
        row["provenance"].get("permission_version")
        if row["provenance"].get("response_sha256") is not None
        else None,
    )


def query_events(
    conn: Connection[Any],
    *,
    cutoff: datetime,
    source_id: str | None = None,
    limit: int = 100,
    private_use: bool = False,
) -> list[EventRevision]:
    """Latest revision visible at cutoff, not the latest revision known today."""
    verify_connection(conn, write=False)
    utc_datetime(cutoff)
    if source_id is not None and source_id not in OFFICIAL_EVENT_SOURCES:
        raise ValueError("unsupported source")
    if not 1 <= limit <= 200:
        raise ValueError("invalid event query limit")
    # Gate visible rows on CURRENT authorization as well as historical evidence.
    sql = """
    SELECT * FROM (
      SELECT DISTINCT ON (e.source_id,e.event_uid)
        e.source_id,e.event_uid,e.revision,e.scheduled_at,e.released_at,
        e.first_seen_at,e.available_at,e.actual,e.forecast,e.previous,
        e.unit,e.source_url,e.provenance
      FROM indicators.event_calendar e
      JOIN catalog.source_registry r ON r.source_id=e.source_id
      WHERE e.available_at<=%s
        AND r.permission_status='approved' AND r.enabled
        AND r.free_only AND r.allow_storage
        AND (r.allow_redistribution OR %s::boolean)
        AND r.verified_at<=clock_timestamp() AND r.evidence_ref ~ '[^[:space:]]'
        AND (%s::text IS NULL OR e.source_id=%s)
      ORDER BY e.source_id,e.event_uid,e.revision DESC
    ) current_rows ORDER BY available_at DESC,source_id,
      CASE WHEN source_id='bls' AND event_uid ~
        '^(US_CPI|US_NONFARM_PAYROLL|US_UNEMPLOYMENT):[0-9]{4}-(0[1-9]|1[0-2])$'
        THEN right(event_uid,7)
        WHEN ((source_id='ecb' AND split_part(event_uid,':',1)='ECB_DFR')
           OR (source_id='boj' AND split_part(event_uid,':',1)='BOJ_EFFECTIVE_CALL_RATE')
           OR (source_id='boe' AND split_part(event_uid,':',1)='BOE_BANK_RATE'))
        AND event_uid ~ ':[0-9]{4}-[0-9]{2}-[0-9]{2}$'
        THEN right(event_uid,10) END DESC NULLS LAST,
      event_uid LIMIT %s
    """
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(sql, (cutoff, private_use, source_id, source_id, limit)).fetchall()
    return [_event_from_row(row) for row in rows]


def query_event_links(
    conn: Connection[Any],
    *,
    events: list[EventRevision],
    cutoff: datetime,
    private_use: bool = False,
) -> dict[tuple[str, str], LinkResult]:
    """Find authorized PIT schedule context independently of the actual page limit.

    Never silently select the newest candidate when a bounded context overflows.
    Caller should use the same read-only repeatable-read transaction as query_events.
    """
    verify_connection(conn, write=False)
    utc_datetime(cutoff)
    sources = sorted({event.source_id for event in events if actual_identity(event) is not None})
    schedules: list[EventRevision] = []
    incomplete: set[str] = set()
    for source in sources:
        with conn.cursor(row_factory=dict_row) as cur:
            rows = cur.execute(
                """SELECT * FROM (
                  SELECT DISTINCT ON(e.event_uid) e.source_id,e.event_uid,e.revision,
                    e.scheduled_at,e.released_at,e.first_seen_at,e.available_at,e.actual,
                    e.forecast,e.previous,e.unit,e.source_url,e.provenance
                  FROM indicators.event_calendar e JOIN catalog.source_registry r
                    ON r.source_id=e.source_id
                  WHERE e.source_id=%s AND e.available_at<=%s
                    AND r.permission_status='approved' AND r.enabled
                    AND r.free_only AND r.allow_storage
                    AND (r.allow_redistribution OR %s::boolean)
                    AND r.verified_at<=clock_timestamp() AND r.evidence_ref ~ '[^[:space:]]'
                  ORDER BY e.event_uid,e.revision DESC
                ) latest WHERE unit='event' LIMIT 2001""",
                (source, cutoff, private_use),
            ).fetchall()
        if len(rows) > 2000:
            incomplete.add(source)
        else:
            schedules.extend(_event_from_row(row) for row in rows)
    return link_actuals(events, schedules, cutoff, incomplete_sources=frozenset(incomplete))

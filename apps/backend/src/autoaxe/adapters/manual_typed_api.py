"""Read-only, current-grant and independent-review fenced manual reference API."""

import os
from typing import Annotated

import psycopg
from fastapi import APIRouter, Cookie, HTTPException, Query, Request
from psycopg.rows import dict_row

from autoaxe.adapters.contracts import Contract, Identifier, UtcTime
from autoaxe.domain.catalog import catalog
from autoaxe.domain.manual_typed import TYPED_MANUAL, ManualDetails, validate_details
from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.entrypoints.auth import SESSION_COOKIE
from autoaxe.entrypoints.auth import _dsn as identity_dsn
from autoaxe.infrastructure.market_store import PermissionDenied, verify_connection
from autoaxe.infrastructure.sessions import authorize

router = APIRouter(prefix="/api/v1/dashboard/authorized", tags=["dashboard-authorized"])


class ManualReference(Contract):
    event_key: str
    revision: int
    details: ManualDetails
    source_url: str
    source_event_at: UtcTime | None
    received_at: UtcTime
    reviewed_at: UtcTime
    available_at: UtcTime


class ManualMeta(Contract):
    request_id: Identifier
    series_id: Identifier
    as_of: UtcTime


class ManualPage(Contract):
    data: list[ManualReference]
    meta: ManualMeta


def _manual_permission(conn: psycopg.Connection, series_id: str) -> int:
    if series_id not in TYPED_MANUAL:
        raise PermissionDenied("manual source not approved")
    series = catalog()[series_id]
    permission = conn.execute(
        """SELECT r.permission_version FROM catalog.source_registry r
        JOIN catalog.series s USING(source_id) WHERE s.series_id=%s AND s.source_id=%s
        AND s.mapping_version=%s AND r.enabled AND r.free_only
        AND r.allow_fetch AND r.allow_storage AND r.permission_status='approved'
        AND r.verified_at<=clock_timestamp()
        AND r.evidence_ref ~ '[^[:space:]]'""",
        (series_id, series.source_id, series.mapping_version),
    ).fetchone()
    if not permission:
        raise PermissionDenied("manual source not approved")
    return int(permission[0])


@router.get(
    "/manual/{series_id}", response_model=ManualPage, operation_id="getAuthorizedManualReference"
)
def manual_reference(
    series_id: str,
    request: Request,
    session_id: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
    as_of: UtcTime | None = None,
    limit: int = Query(100, ge=1, le=200),
) -> ManualPage:
    if series_id not in TYPED_MANUAL:
        raise HTTPException(404, "unknown typed manual series")
    dsn = os.environ.get("AUTOAXE_MARKET_READ_DSN")
    if not dsn:
        raise HTTPException(503, "market read authority not configured")
    try:
        with psycopg.connect(identity_dsn(), connect_timeout=3) as app:
            grant = authorize(app, session_id, required_scope="indicators:read")
        if not is_configured_owner(grant.subject_ref):
            raise PermissionDenied("private manual reference")
        with psycopg.connect(dsn, connect_timeout=3) as market:
            market.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            market.execute("SET LOCAL statement_timeout = '5s'")
            verify_connection(market, write=False)
            clock = market.execute("SELECT transaction_timestamp()").fetchone()
            assert clock is not None
            cutoff = as_of or clock[0]
            if cutoff > clock[0]:
                raise HTTPException(400, "future cutoff")
            permission = _manual_permission(market, series_id)
            with market.cursor(row_factory=dict_row) as cur:
                rows = cur.execute(
                    """WITH latest AS (
                    SELECT DISTINCT ON(source_event_key) * FROM market.observations
                    WHERE series_id=%s AND permission_version=%s AND mapping_version=%s
                    AND available_at<=%s AND ingested_at<=%s
                    ORDER BY source_event_key,revision DESC)
                    SELECT o.*, r.reviewed_at FROM latest o JOIN LATERAL (
                      SELECT status,reviewed_at,reviewer FROM market.manual_reviews
                      WHERE observation_id=o.observation_id AND reviewed_at<=%s
                      ORDER BY reviewed_at DESC,review_id DESC LIMIT 1
                    ) r ON r.status='checked' AND r.reviewer<>o.metadata->>'operator'
                    WHERE o.quality='manual_unverified' AND o.value IS NULL
                    AND o.metadata ? 'manual_details'
                    AND r.reviewed_at>=GREATEST(o.available_at,o.ingested_at)
                    ORDER BY r.reviewed_at DESC,o.series_version DESC LIMIT %s""",
                    (
                        series_id,
                        permission,
                        catalog()[series_id].mapping_version,
                        cutoff,
                        cutoff,
                        cutoff,
                        limit,
                    ),
                ).fetchall()
            data = []
            for row in rows:
                details = validate_details(
                    series_id,
                    row["metadata"]["manual_details"],
                    row["metadata"]["source_url"],
                    row["received_at"],
                )
                data.append(
                    ManualReference(
                        event_key=row["source_event_key"],
                        revision=row["revision"],
                        details=details,
                        source_url=row["metadata"]["source_url"],
                        source_event_at=row["source_event_at"],
                        received_at=row["received_at"],
                        reviewed_at=row["reviewed_at"],
                        available_at=max(
                            row["available_at"], row["ingested_at"], row["reviewed_at"]
                        ),
                    )
                )
    except PermissionError as exc:
        raise HTTPException(401, "session invalid or insufficient scope") from exc
    except PermissionDenied as exc:
        raise HTTPException(403, "manual reference access denied") from exc
    except (ValueError, KeyError, TypeError, psycopg.Error) as exc:
        raise HTTPException(503, "manual reference authority unavailable") from exc
    return ManualPage(
        data=data,
        meta=ManualMeta(request_id=request.state.request_id, series_id=series_id, as_of=cutoff),
    )

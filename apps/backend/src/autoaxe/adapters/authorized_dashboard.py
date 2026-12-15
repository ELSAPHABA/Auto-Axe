"""Authenticated committed market snapshot and bounded durable version replay.

The durable per-series version is written with the ledger/outbox transaction.
The reader never needs relay or write permission; no global event cursor is
assumed. SSE is an invalidation channel, not a replacement for the ledger.
"""

import asyncio
import json
import logging
import os
import re
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass, field
from threading import BoundedSemaphore
from typing import Annotated

import psycopg
from anyio import CancelScope
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from psycopg.rows import dict_row
from pydantic import Field
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from autoaxe.adapters.contracts import Contract, Identifier, UtcTime
from autoaxe.adapters.rest_disconnect import stop_before_market, watch_rest_disconnect
from autoaxe.domain.catalog import catalog
from autoaxe.domain.equity_cache import displayable_daily
from autoaxe.domain.manual_typed import TYPED_MANUAL
from autoaxe.domain.market import YAHOO_DELAYED_BAR_IDS, yahoo_treasury_display_quality
from autoaxe.domain.owner_access import PRIVATE_MARKET_SOURCES, is_configured_owner
from autoaxe.entrypoints.auth import SESSION_COOKIE
from autoaxe.entrypoints.auth import _dsn as identity_dsn
from autoaxe.infrastructure.bff_pool import BffPool, request_pool
from autoaxe.infrastructure.event_store import OFFICIAL_EVENT_SOURCES
from autoaxe.infrastructure.market_store import PermissionDenied, two_year_usable, verify_connection
from autoaxe.infrastructure.sessions import authorize

router = APIRouter(prefix="/api/v1/dashboard/authorized", tags=["dashboard-authorized"])
_connections = BoundedSemaphore(8)
POLL_SECONDS = 2
MAX_POLLS = 450
MAX_REPLAY = 256
logger = logging.getLogger(__name__)


def database_failure_code(error: psycopg.Error) -> str:
    """Bounded diagnostic only; never log a connection string or raw exception."""
    state = error.sqlstate
    if state and re.fullmatch(r"[0-9A-Z]{5}", state):
        return state
    # libpq on Windows can put a Winsock code only in its error text.
    for code in ("10048", "10054", "10060", "10061", "10055"):
        if re.search(r"\b" + code + r"\b", str(error)):
            return "winsock_" + code
    return "operational" if isinstance(error, psycopg.OperationalError) else "database"


class SnapshotPoint(Contract):
    series_id: Identifier
    source_id: Identifier
    unit: str
    version: int
    value: str | None
    quality: str
    source_event_at: UtcTime | None
    received_at: UtcTime | None
    collector_status: str | None
    collector_checked_at: UtcTime | None


class SnapshotMeta(Contract):
    request_id: Identifier
    as_of: UtcTime
    schema_version: int = 1
    mode: str = "market_read"
    versions: dict[str, int]
    oil_selected: dict[str, str | None] = Field(default_factory=dict)
    two_year_selected: str | None = None


class AuthorizedSnapshot(Contract):
    data: list[SnapshotPoint]
    meta: SnapshotMeta


@dataclass(frozen=True)
class SnapshotState:
    snapshot: AuthorizedSnapshot
    authority: tuple[str, int, bool]
    permissions: dict[str, int]
    replay: tuple[tuple[str, int], ...] | None = None
    manual_review_count: int = 0
    official_permissions: dict[str, int] = field(default_factory=dict)
    official_revision_counts: dict[str, int] = field(default_factory=dict)
    guidance_permissions: dict[str, int] = field(default_factory=dict)
    guidance_counts: dict[str, int] = field(default_factory=dict)
    expiry_permissions: dict[str, int] = field(default_factory=dict)
    expiry_counts: dict[str, tuple[int, int, int, int]] = field(default_factory=dict)
    options_permission: int | None = None
    options_snapshot_id: str | None = None
    seibro_permission: int | None = None
    seibro_state: tuple[int, int, bool, bool] | None = None


def read_snapshot(
    sid: str | None,
    request_id: str,
    *,
    touch: bool,
    previous: SnapshotState | None = None,
    pool: BffPool | None = None,
) -> SnapshotState:
    dsn = os.environ.get("AUTOAXE_MARKET_READ_DSN")
    if not dsn:
        raise HTTPException(503, "read-only market authority not configured")
    stage = "identity"
    try:
        with (
            pool.lease("identity", identity_dsn())
            if pool is not None
            else psycopg.connect(identity_dsn(), connect_timeout=3)
        ) as app:
            grant = authorize(app, sid, required_scope="indicators:read", touch=touch)
        stop_before_market()
        private = is_configured_owner(grant.subject_ref)
        entries = catalog()
        stage = "market"
        with (
            pool.lease("market_read", dsn)
            if pool is not None
            else psycopg.connect(dsn, connect_timeout=3)
        ) as market:
            market.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            market.execute("SET LOCAL statement_timeout = '3s'")
            verify_connection(market, write=False)
            clock = market.execute("SELECT transaction_timestamp()").fetchone()
            assert clock is not None
            as_of = clock[0]
            with market.cursor(row_factory=dict_row) as cur:
                rows = cur.execute(
                    """SELECT s.series_id,s.source_id,s.mapping_version,s.unit,
                       r.permission_version,COALESCE(v.version,0) AS version,
                       o.value,o.quality,o.source_event_at,o.received_at,o.metadata,o.source_event_key,
                       h.status,h.checked_at,h.reason
                       FROM catalog.series s JOIN catalog.source_registry r USING(source_id)
                       LEFT JOIN market.series_versions v USING(series_id)
                       LEFT JOIN market.latest_observations l USING(series_id)
                       LEFT JOIN market.observations o ON o.partition_at=l.partition_at
                         AND o.observation_id=l.observation_id
                         AND o.mapping_version=s.mapping_version
                         AND ((s.series_id NOT IN
                              ('UST_2Y_TOSS','UST_2Y_TREASURY','US_FED_RATE_PROBABILITY',
                               'US_FED_RATE_PROBABILITY_ARCHIVE','VIX_YAHOO_WS','VIX_YAHOO_HISTORY',
                               'WTI_YAHOO_FUTURES_WS','BRENT_YAHOO_FUTURES_WS',
                               'WTI_YAHOO_FUTURES_HISTORY','BRENT_YAHOO_FUTURES_HISTORY')
                              AND NOT (s.source_id=ANY(%s)))
                              OR o.permission_version=r.permission_version)
                         AND o.available_at<=%s AND o.ingested_at<=%s
                       LEFT JOIN ops.collector_health h ON h.series_id=s.series_id
                       WHERE r.permission_status='approved' AND r.enabled AND r.free_only
                         AND r.allow_fetch AND r.allow_storage
                         AND (r.allow_redistribution OR %s::boolean)
                         AND (NOT (s.source_id=ANY(%s))
                              OR %s::boolean)
                         AND r.verified_at<=clock_timestamp() AND r.evidence_ref ~ '[^[:space:]]'
                         AND s.source_id <> 'fixture'
                       ORDER BY s.series_id""",
                    (
                        sorted(PRIVATE_MARKET_SOURCES),
                        as_of,
                        as_of,
                        private,
                        sorted(PRIVATE_MARKET_SOURCES),
                        private,
                    ),
                ).fetchall()
                oil_selections = cur.execute(
                    """SELECT DISTINCT ON(indicator_id) indicator_id,series_id
                    FROM market.source_selections
                    WHERE indicator_id IN ('WTI_BINANCE_PERP','BRENT_BINANCE_PERP')
                    AND selected_at<=%s ORDER BY indicator_id,selection_id DESC""",
                    (as_of,),
                ).fetchall()
                replay: tuple[tuple[str, int], ...] | None = None
                if previous is not None:
                    wanted = {
                        row["series_id"]: row["version"]
                        for row in rows
                        if row["series_id"] in previous.permissions
                        and row["permission_version"] == previous.permissions[row["series_id"]]
                        and row["series_id"] in entries
                        and row["mapping_version"] == entries[row["series_id"]].mapping_version
                    }
                    baseline = previous.snapshot.meta.versions
                    ranges = [
                        (sid_, baseline[sid_], version)
                        for sid_, version in wanted.items()
                        if sid_ in baseline and version > baseline[sid_]
                    ]
                    if sum(end - start for _, start, end in ranges) <= MAX_REPLAY:
                        if ranges:
                            items = cur.execute(
                                """SELECT o.series_id,o.series_version
                                   FROM unnest(%s::text[],%s::bigint[],%s::bigint[])
                                      AS bounds(sid,lo,hi)
                                   JOIN market.observations o ON o.series_id=bounds.sid
                                     AND o.series_version>bounds.lo AND o.series_version<=bounds.hi
                                   JOIN catalog.series s ON s.series_id=o.series_id
                                     AND s.mapping_version=o.mapping_version
                                   ORDER BY o.series_id,o.series_version LIMIT %s""",
                                (
                                    [r[0] for r in ranges],
                                    [r[1] for r in ranges],
                                    [r[2] for r in ranges],
                                    MAX_REPLAY + 1,
                                ),
                            ).fetchall()
                            # The snapshot vector is the durable committed head,
                            # not a PIT-visible value version. Replay only authorized
                            # committed identities (no values/timestamps). Applying
                            # the PIT cutoff here would turn clock skew into a false
                            # version gap. The REST value join retains both time
                            # predicates; market.refresh signals later visibility.
                            # PostgreSQL's locale-dependent text ordering may differ
                            # from Python's canonical series-id ordering in changes().
                            # Sort the bounded replay identically, without dropping
                            # duplicates or relaxing the exact gap comparison.
                            replay = tuple(
                                sorted((r["series_id"], r["series_version"]) for r in items)
                            )
                        else:
                            replay = ()
                # Reviews are append-only and do not increment observation
                # versions. A metadata-only refresh keeps private panels fresh.
                manual_review_count = 0
                manual_ids = [r["series_id"] for r in rows if r["series_id"] in TYPED_MANUAL]
                if manual_ids:
                    review_count = market.execute(
                        """SELECT count(*) FROM market.manual_reviews m
                        JOIN market.observations o USING(observation_id)
                        JOIN catalog.series s ON s.series_id=o.series_id
                        JOIN catalog.source_registry r USING(source_id)
                        WHERE o.series_id=ANY(%s) AND o.mapping_version=s.mapping_version
                        AND o.permission_version=r.permission_version AND m.reviewed_at<=%s
                        AND o.available_at<=%s AND o.ingested_at<=%s""",
                        (manual_ids, as_of, as_of, as_of),
                    ).fetchone()
                    assert review_count is not None
                    manual_review_count = review_count[0]
                # Official event revisions live outside market.observations.
                # Use the same current audience gate as query_events, and count
                # only PIT-visible append-only revisions. No values enter SSE.
                official_rows = cur.execute(
                    """SELECT r.source_id,r.permission_version,count(e.id) AS revision_count
                       FROM catalog.source_registry r
                       LEFT JOIN indicators.event_calendar e
                         ON e.source_id=r.source_id AND e.available_at<=%s
                       WHERE r.source_id=ANY(%s) AND r.permission_status='approved'
                         AND r.enabled AND r.free_only AND r.allow_storage
                         AND (r.allow_redistribution OR %s::boolean)
                         AND r.verified_at<=clock_timestamp() AND r.evidence_ref ~ '[^[:space:]]'
                       GROUP BY r.source_id,r.permission_version""",
                    (as_of, sorted(OFFICIAL_EVENT_SOURCES), private),
                ).fetchall()
                # Guidance has its own immutable, reviewed document ledger.
                # Mirror query_guidance's audience and grant-version rules,
                # including the established SEC historical-read exception.
                guidance_rows = cur.execute(
                    """SELECT r.source_id,r.permission_version,count(g.id) AS row_count
                       FROM catalog.source_registry r
                       LEFT JOIN indicators.corporate_guidance g
                         ON g.source_id=r.source_id AND g.available_at<=%s
                         AND g.review_id IS NOT NULL AND g.review_status='checked'
                         AND (g.source_id='sec_edgar' OR g.permission_version=r.permission_version)
                       WHERE r.source_id IN ('sec_edgar','nvda_ir')
                         AND r.permission_status='approved' AND r.enabled AND r.free_only
                         AND r.allow_fetch AND r.allow_storage
                         AND (r.allow_redistribution OR %s::boolean)
                         AND r.verified_at<=clock_timestamp() AND r.evidence_ref ~ '[^[:space:]]'
                       GROUP BY r.source_id,r.permission_version""",
                    (as_of, private),
                ).fetchall()
                # Expiry claims and product calendars are independent ledgers.
                # Pending revisions can suppress formerly checked evidence, so
                # track both submissions and reviews (not just checked rows).
                # Only current-grant, audience-authorized rows enter this state.
                expiry_rows = cur.execute(
                    """SELECT r.source_id,r.permission_version,
                       (SELECT count(*) FROM indicators.expiry_evidence e
                        WHERE e.source_id=r.source_id AND e.permission_version=r.permission_version
                        AND e.first_seen_at<=%s) AS claim_count,
                       (SELECT count(*) FROM indicators.expiry_review v
                        JOIN indicators.expiry_evidence e ON e.id=v.evidence_id
                        WHERE e.source_id=r.source_id AND e.permission_version=r.permission_version
                        AND e.first_seen_at<=%s AND v.reviewed_at<=%s) AS review_count,
                       (SELECT count(*) FROM indicators.expiry_product_calendar c
                        WHERE c.source_id=r.source_id AND c.permission_version=r.permission_version
                        AND c.first_seen_at<=%s) AS calendar_count,
                       (SELECT count(*) FROM indicators.expiry_product_calendar_review v
                        JOIN indicators.expiry_product_calendar c ON c.id=v.calendar_id
                        WHERE c.source_id=r.source_id AND c.permission_version=r.permission_version
                        AND c.first_seen_at<=%s AND v.reviewed_at<=%s) AS calendar_review_count
                       FROM catalog.source_registry r
                       WHERE r.source_id IN ('occ','cme','cboe_expiry')
                         AND r.permission_status='approved' AND r.free_only AND r.allow_storage
                         AND r.verified_at<=clock_timestamp() AND r.evidence_ref ~ '[^[:space:]]'
                         AND (r.allow_redistribution OR %s::boolean)""",
                    (as_of, as_of, as_of, as_of, as_of, as_of, private),
                ).fetchall()
                # Match query_snapshot's current grant and PIT fence. Only the
                # latest inventory identity matters; do not scan its contracts.
                options_row = cur.execute(
                    """SELECT r.permission_version,s.id::text AS snapshot_id
                       FROM catalog.source_registry r
                       LEFT JOIN LATERAL (
                         SELECT id FROM indicators.binance_options_snapshots s
                         WHERE s.source_id=r.source_id AND s.permission_version=r.permission_version
                           AND s.available_at<=%s
                         ORDER BY s.available_at DESC,s.id DESC LIMIT 1
                       ) s ON true
                       WHERE r.source_id='binance_options' AND r.permission_status='approved'
                         AND r.enabled AND r.free_only AND r.allow_fetch AND r.allow_storage
                         AND r.verified_at<=clock_timestamp() AND r.evidence_ref ~ '[^[:space:]]'
                         AND (r.allow_redistribution OR %s::boolean)""",
                    (as_of, private),
                ).fetchone()
                # Match SEIBro's storage-only read gate. Revalidation of an
                # identical snapshot changes its validation receipt, not its
                # observation identity. Adapter revocation can also remove
                # trading eligibility without changing the source version.
                seibro_row = cur.execute(
                    """SELECT r.permission_version,
                       (SELECT count(*) FROM indicators.seibro_top50_snapshots s
                        WHERE s.permission_version=r.permission_version
                          AND s.available_at<=%s) AS snapshot_count,
                       (SELECT count(*) FROM ops.seibro_daily_batches b
                        WHERE b.permission_version=r.permission_version
                          AND b.available_at<=%s) AS batch_count,
                       (r.enabled AND r.allow_fetch AND r.allow_trading
                        AND r.verified_at<=clock_timestamp()) AS trading,
                       EXISTS (SELECT 1 FROM ops.seibro_adapter_grants g
                        WHERE g.source_id=r.source_id AND g.permission_version=r.permission_version
                          AND g.adapter_version=1 AND g.schema_version=1
                          AND g.verified_at<=clock_timestamp()
                          AND g.evidence_present IS TRUE) AS adapter
                       FROM catalog.source_registry r WHERE r.source_id='seibro'
                         AND r.permission_status='approved' AND r.free_only AND r.allow_storage
                         AND r.verified_at<=clock_timestamp() AND r.evidence_ref ~ '[^[:space:]]'
                         AND (r.allow_redistribution OR %s::boolean)""",
                    (as_of, as_of, private),
                ).fetchone()
        points: list[SnapshotPoint] = []
        permissions: dict[str, int] = {}
        for row in rows:
            series_id = row["series_id"]
            series = entries.get(series_id)
            if (
                series is None
                or series.source_id != row["source_id"]
                or series.mapping_version != row["mapping_version"]
            ):
                continue
            quality = row["quality"] or "no_data"
            value = row["value"]
            if series_id in TYPED_MANUAL:
                value = None
            if (
                series_id.endswith("_DAILY_OHLCV")
                and value is not None
                and not displayable_daily(row["metadata"], value, row["source_event_key"])
            ):
                value = None
                quality = "unknown"
            stamp = row["source_event_at"]
            if series_id in YAHOO_DELAYED_BAR_IDS:
                quality = yahoo_treasury_display_quality(quality, stamp, as_of)
            if (
                series_id
                in {
                    "VIX",
                    "VIX_YAHOO_WS",
                    "VIX_YAHOO_HISTORY",
                    "WTI_YAHOO_FUTURES_HISTORY",
                    "BRENT_YAHOO_FUTURES_HISTORY",
                }
                and quality == "unknown"
                and stamp is not None
            ):
                if (as_of - stamp).total_seconds() > 10:
                    quality = "stale"
            if quality == "valid" and series.ttl is not None:
                if stamp is None or (as_of - stamp).total_seconds() > series.ttl:
                    quality = "stale"
            points.append(
                SnapshotPoint(
                    series_id=series_id,
                    source_id=series.source_id,
                    unit=series.unit,
                    version=row["version"],
                    value=str(value) if value is not None else None,
                    quality=quality,
                    source_event_at=stamp,
                    received_at=row["received_at"],
                    collector_status=row["status"],
                    collector_checked_at=row["checked_at"],
                )
            )
            permissions[series_id] = row["permission_version"]
        oil_selected: dict[str, str | None] = {}
        by_id = {p.series_id: p for p in points}
        for selection in oil_selections:
            indicator = selection["indicator_id"]
            selected = selection["series_id"]
            primary = indicator + "_SNAPSHOT"
            fallback = indicator.removesuffix("_BINANCE_PERP") + "_YAHOO_FUTURES_WS"
            history = indicator.removesuffix("_BINANCE_PERP") + "_YAHOO_FUTURES_HISTORY"
            # Do not disclose selections for an entirely unauthorized indicator.
            if not ({indicator, primary, fallback, history} & by_id.keys()):
                continue
            point = by_id.get(selected)
            if (
                selected == primary
                and point
                and point.value is not None
                and point.quality == "valid"
                and point.collector_status == "healthy"
            ):
                oil_selected[indicator] = selected
            elif (
                selected == history
                and point
                and point.value is not None
                and point.collector_status in {"session_closed", "unknown", "stale"}
                and point.collector_checked_at is not None
                and 0 <= (as_of - point.collector_checked_at).total_seconds() <= 360
            ):
                oil_selected[indicator] = selected
            else:
                oil_selected[indicator] = None
        two_year_selected = None
        row_by_id = {row["series_id"]: row for row in rows}
        for sid_2y in ("UST_2Y_TOSS", "UST_2Y_TREASURY"):
            if sid_2y in by_id:
                r2 = row_by_id[sid_2y]
                if two_year_usable(
                    sid_2y,
                    r2["status"],
                    r2["value"],
                    r2["quality"],
                    r2["metadata"],
                    r2["received_at"],
                    as_of,
                    r2["reason"],
                ):
                    two_year_selected = sid_2y
                    break
        return SnapshotState(
            AuthorizedSnapshot(
                data=points,
                meta=SnapshotMeta(
                    request_id=request_id,
                    as_of=as_of,
                    versions={p.series_id: p.version for p in points},
                    oil_selected=oil_selected,
                    two_year_selected=two_year_selected,
                ),
            ),
            (grant.session_hash, grant.auth_version, private),
            permissions,
            replay,
            manual_review_count,
            {r["source_id"]: r["permission_version"] for r in official_rows},
            {r["source_id"]: r["revision_count"] for r in official_rows},
            {r["source_id"]: r["permission_version"] for r in guidance_rows},
            {r["source_id"]: r["row_count"] for r in guidance_rows},
            {r["source_id"]: r["permission_version"] for r in expiry_rows},
            {
                r["source_id"]: (
                    r["claim_count"],
                    r["review_count"],
                    r["calendar_count"],
                    r["calendar_review_count"],
                )
                for r in expiry_rows
            },
            options_row["permission_version"] if options_row else None,
            options_row["snapshot_id"] if options_row else None,
            seibro_row["permission_version"] if seibro_row else None,
            (
                seibro_row["snapshot_count"],
                seibro_row["batch_count"],
                seibro_row["trading"],
                seibro_row["adapter"],
            )
            if seibro_row
            else None,
        )
    except (PermissionError, UnicodeError) as exc:
        raise HTTPException(401, "session invalid or insufficient scope") from exc
    except PermissionDenied as exc:
        raise HTTPException(403, "market authority denied") from exc
    except psycopg.Error as exc:
        logger.warning(
            "dashboard authority failure stage=%s code=%s", stage, database_failure_code(exc)
        )
        raise HTTPException(503, "market authority unavailable") from exc


def sse_event(name: str, data: dict[str, object]) -> str:
    return f"event: {name}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def changes(old: SnapshotState, new: SnapshotState) -> list[str]:
    if (
        old.authority != new.authority
        or old.permissions != new.permissions
        or old.official_permissions != new.official_permissions
        or old.guidance_permissions != new.guidance_permissions
        or old.expiry_permissions != new.expiry_permissions
        or old.options_permission != new.options_permission
        or old.seibro_permission != new.seibro_permission
    ):
        return [sse_event("resync", {"reason": "authorization_changed"})]
    before, after = old.snapshot.meta.versions, new.snapshot.meta.versions
    if before.keys() != after.keys() or any(after[k] < v for k, v in before.items()):
        return [sse_event("resync", {"reason": "version_reset"})]
    count = sum(after[k] - v for k, v in before.items())
    if count > MAX_REPLAY:
        return [sse_event("resync", {"reason": "replay_overflow"})]
    expected = tuple((k, v) for k in sorted(before) for v in range(before[k] + 1, after[k] + 1))
    if count and new.replay != expected:
        logger.warning(
            "dashboard replay gap expected_count=%d actual_count=%s as_of=%s",
            count,
            len(new.replay) if new.replay is not None else "unavailable",
            new.snapshot.meta.as_of.isoformat(),
        )
        return [sse_event("resync", {"reason": "version_gap"})]
    events = [
        sse_event(
            "market.invalidate",
            {
                "schema_version": 1,
                "mode": "market_read",
                "aggregate_id": sid,
                "aggregate_version": version,
                "event_type": "market.observation.recorded",
            },
        )
        for sid, version in expected
    ]
    if not events and (
        old.snapshot.data != new.snapshot.data
        or old.snapshot.meta.oil_selected != new.snapshot.meta.oil_selected
        or old.snapshot.meta.two_year_selected != new.snapshot.meta.two_year_selected
        or old.manual_review_count != new.manual_review_count
        or old.official_revision_counts != new.official_revision_counts
        or old.guidance_counts != new.guidance_counts
        or old.expiry_counts != new.expiry_counts
        or old.options_snapshot_id != new.options_snapshot_id
        or old.seibro_state != new.seibro_state
    ):
        events.append(sse_event("market.refresh", {"schema_version": 1, "mode": "market_read"}))
    return events


@router.get(
    "/snapshot",
    operation_id="getAuthorizedDashboard",
    response_model=AuthorizedSnapshot,
    dependencies=[Depends(watch_rest_disconnect, scope="function")],
)
def snapshot(
    request: Request,
    sid: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> AuthorizedSnapshot:
    pool = request_pool(request)
    if pool is not None:
        return read_snapshot(sid, request.state.request_id, touch=True, pool=pool).snapshot
    return read_snapshot(sid, request.state.request_id, touch=True).snapshot


async def market_stream(
    request: Request,
    sid: str | None,
    initial: SnapshotState,
    pool: BffPool | None = None,
    *,
    drain: asyncio.Event | None = None,
) -> AsyncIterator[str]:
    def draining() -> bool:
        return drain is not None and drain.is_set()

    if draining():
        return
    previous = initial
    yield sse_event("ready", {"schema_version": 1, "mode": "market_read"})
    for _ in range(MAX_POLLS):
        if draining() or await request.is_disconnected():
            return
        if drain is None:
            await asyncio.sleep(POLL_SECONDS)
        else:
            try:
                await asyncio.wait_for(drain.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                pass
        if await request.is_disconnected() or draining():
            return
        try:
            if pool is not None:
                current = await run_in_threadpool(
                    read_snapshot,
                    sid,
                    request.state.request_id,
                    touch=False,
                    previous=previous,
                    pool=pool,
                )
            else:
                current = await run_in_threadpool(
                    read_snapshot, sid, request.state.request_id, touch=False, previous=previous
                )
        except HTTPException as exc:
            if draining():
                return
            logger.warning(
                "dashboard SSE resync reason=authority_unavailable status=%d", exc.status_code
            )
            yield sse_event("resync", {"reason": "authority_unavailable"})
            return
        for event in changes(previous, current):
            if draining():
                return
            yield event
            if event.startswith("event: resync\n"):
                # The event is generated here; the payload contains only the
                # fixed reason, never user or market values.
                logger.warning("dashboard SSE terminal %s", event.strip())
                return
        previous = current
        if draining():
            return
        yield sse_event("heartbeat", {"schema_version": 1, "mode": "market_read"})


class CapacityResponse(StreamingResponse):
    """Finalize the stream before returning admission, including failed sends."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                # Starlette does not close a suspended async generator when
                # send fails or its disconnect listener cancels the writer.
                # Close before another subscriber acquires the permit.
                if isinstance(self.body_iterator, AsyncGenerator):
                    with CancelScope(shield=True):
                        await self.body_iterator.aclose()
            finally:
                _connections.release()


@router.get("/stream", include_in_schema=False)
async def stream(
    request: Request,
    sid: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> StreamingResponse:
    drain: asyncio.Event | None = getattr(request.app.state, "dashboard_drain", None)
    if drain is not None and drain.is_set():
        raise HTTPException(503, "stream draining")
    if not _connections.acquire(blocking=False):
        raise HTTPException(503, "stream capacity reached")
    try:
        pool = request_pool(request)
        if pool is not None:
            initial = await run_in_threadpool(
                read_snapshot, sid, request.state.request_id, touch=True, pool=pool
            )
        else:
            initial = await run_in_threadpool(
                read_snapshot, sid, request.state.request_id, touch=True
            )
        if drain is not None and drain.is_set():
            raise HTTPException(503, "stream draining")
    except BaseException:
        _connections.release()
        raise

    return CapacityResponse(
        market_stream(request, sid, initial, pool, drain=drain),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )

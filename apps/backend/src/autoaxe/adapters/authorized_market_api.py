"""Scoped BFF historical market read: approved sources only, never public."""

import logging
import os
from datetime import date
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Cookie, HTTPException, Query, Request

from autoaxe.adapters.authorized_cnn import CnnGraphPage, read_cnn_graphs
from autoaxe.adapters.authorized_dashboard import database_failure_code
from autoaxe.adapters.contracts import Contract, Identifier, Money, UtcTime
from autoaxe.domain.catalog import catalog
from autoaxe.domain.equity_cache import displayable_daily
from autoaxe.domain.fedwatch import ARCHIVE_SID, archive_details, direct_capture, validate_details
from autoaxe.domain.fedwatch import SID as FEDWATCH_SID
from autoaxe.domain.manual_typed import TYPED_MANUAL
from autoaxe.domain.market import YAHOO_DELAYED_BAR_IDS, yahoo_treasury_display_quality
from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.entrypoints.auth import SESSION_COOKIE
from autoaxe.entrypoints.auth import _dsn as identity_dsn
from autoaxe.infrastructure.authorized_market import authorized_observations
from autoaxe.infrastructure.bff_pool import request_pool
from autoaxe.infrastructure.market_store import PermissionDenied
from autoaxe.infrastructure.sessions import authorize

router = APIRouter(prefix="/api/v1/dashboard/authorized", tags=["dashboard-authorized"])
logger = logging.getLogger(__name__)


@router.get("/cnn", operation_id="getAuthorizedCnnGraphs", response_model=CnnGraphPage)
def get_authorized_cnn_graphs(
    session_id: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
    as_of: UtcTime | None = None,
) -> CnnGraphPage:
    dsn = os.environ.get("AUTOAXE_MARKET_READ_DSN")
    if not dsn:
        raise HTTPException(503, "read-only market authority not configured")
    try:
        with psycopg.connect(identity_dsn(), connect_timeout=3) as app:
            grant = authorize(app, session_id, required_scope="indicators:read")
        with psycopg.connect(dsn, connect_timeout=3) as market:
            market.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            market.execute("SET LOCAL statement_timeout = '5s'")
            clock = market.execute("SELECT transaction_timestamp()").fetchone()
            assert clock is not None
            cutoff = as_of or clock[0]
            if cutoff > clock[0]:
                raise HTTPException(400, "future snapshot cutoff")
            return read_cnn_graphs(
                market, cutoff, private_use=is_configured_owner(grant.subject_ref)
            )
    except PermissionError as exc:
        raise HTTPException(401, "session invalid or insufficient scope") from exc
    except PermissionDenied as exc:
        raise HTTPException(403, "source not approved for this audience") from exc
    except psycopg.Error as exc:
        raise HTTPException(503, "read-only market authority unavailable") from exc


class DailyBar(Contract):
    session_date: date
    open: Money
    high: Money
    low: Money
    close: Money
    volume: Money
    features: dict[str, Money | None]


def daily_bar_view(row: dict[str, Any]) -> DailyBar | None:
    metadata = row["metadata"]
    if not displayable_daily(metadata, row["value"], row["source_event_key"]):
        return None
    return DailyBar(
        session_date=date.fromisoformat(metadata["session_date"]),
        open=metadata["open"],
        high=metadata["high"],
        low=metadata["low"],
        close=metadata["close"],
        volume=metadata["volume"],
        features={
            k: v["value"] if v.get("quality") == "valid" else None
            for k, v in metadata.get("features", {}).items()
        },
    )


class FedWatchOutcome(Contract):
    lower_bp: int
    upper_bp: int
    probability: Money


class FedWatchMeeting(Contract):
    meeting_date: date
    probabilities: list[FedWatchOutcome]
    cut: Money
    hold: Money
    hike: Money


class FedWatchDistribution(Contract):
    current_lower_bp: int
    current_upper_bp: int
    meetings: list[FedWatchMeeting]
    snapshot_date: date | None = None
    archive_format: str | None = None
    captured_at: UtcTime | None = None


def fedwatch_view(row: dict[str, Any]) -> FedWatchDistribution:
    details = row["metadata"]["fedwatch"]
    snapshot = None
    archive_format = None
    captured = None
    if "snapshot_date" in details:
        snapshot, archive_format, details = archive_details(details)
    else:
        captured, details = direct_capture(details, row["received_at"])
    return FedWatchDistribution(
        current_lower_bp=details["current_lower_bp"],
        current_upper_bp=details["current_upper_bp"],
        meetings=[
            FedWatchMeeting.model_validate(m)
            for m in validate_details(details, snapshot or row["received_at"].date())
        ],
        snapshot_date=snapshot,
        archive_format=archive_format,
        captured_at=captured,
    )


class AuthorizedPoint(Contract):
    event_key: str
    revision: int
    value: str | None
    quality: str
    source_event_at: UtcTime | None
    received_at: UtcTime
    available_at: UtcTime
    bar: DailyBar | None = None
    fundamentals: dict[str, Money | None] | None = None
    fedwatch: FedWatchDistribution | None = None
    unit_basis: str | None = None
    source_unit_verified: bool | None = None


class AuthorizedMeta(Contract):
    request_id: Identifier
    series_id: Identifier
    source_id: Identifier
    unit: str
    currency: str | None
    as_of: UtcTime
    permission: str
    collector_status: str | None = None
    collector_checked_at: UtcTime | None = None
    collector_reason: str | None = None


class AuthorizedSeriesPage(Contract):
    data: list[AuthorizedPoint]
    meta: AuthorizedMeta


@router.get(
    "/market/{series_id}",
    operation_id="listAuthorizedMarketObservations",
    response_model=AuthorizedSeriesPage,
)
def list_authorized_market_observations(
    series_id: str,
    request: Request,
    session_id: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
    as_of: UtcTime | None = None,
    limit: int = Query(100, ge=1, le=200),
) -> AuthorizedSeriesPage:
    entry = catalog().get(series_id)
    if not entry:
        raise HTTPException(404, "unknown market instrument")
    dsn = os.environ.get("AUTOAXE_MARKET_READ_DSN")
    if not dsn:
        raise HTTPException(503, "read-only market authority not configured")
    stage = "identity"
    try:
        pool = request_pool(request)
        with (
            pool.lease("identity", identity_dsn())
            if pool is not None
            else psycopg.connect(identity_dsn(), connect_timeout=3)
        ) as app:
            grant = authorize(app, session_id, required_scope="indicators:read")
        private_use = is_configured_owner(grant.subject_ref)
        stage = "market"
        with (
            pool.lease("market_read", dsn)
            if pool is not None
            else psycopg.connect(dsn, connect_timeout=3)
        ) as market:
            market.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            market.execute("SET LOCAL statement_timeout = '5s'")
            clock = market.execute("SELECT transaction_timestamp()").fetchone()
            assert clock is not None
            cutoff = as_of or clock[0]
            if cutoff > clock[0]:
                raise HTTPException(400, "future snapshot cutoff")
            rows = authorized_observations(
                market,
                series_id=series_id,
                cutoff=cutoff,
                limit=limit,
                private_use=private_use,
            )
            health = (
                market.execute(
                    "SELECT status,checked_at,reason FROM ops.collector_health WHERE series_id=%s",
                    (series_id,),
                ).fetchone()
                if entry.source_id in {"pizzint", "cme_fedwatch", "cme_fedwatch_archive"}
                or series_id
                in {
                    "VIX_YAHOO_WS",
                    "VIX_YAHOO_HISTORY",
                    "WTI_YAHOO_FUTURES_WS",
                    "BRENT_YAHOO_FUTURES_WS",
                    "WTI_YAHOO_FUTURES_HISTORY",
                    "BRENT_YAHOO_FUTURES_HISTORY",
                }
                else None
            )
    except PermissionError as exc:
        raise HTTPException(401, "session invalid or insufficient scope") from exc
    except PermissionDenied as exc:
        raise HTTPException(403, "source not approved for this audience") from exc
    except psycopg.Error as exc:
        logger.warning(
            "history authority failure stage=%s code=%s", stage, database_failure_code(exc)
        )
        raise HTTPException(503, "read-only market authority unavailable") from exc
    return AuthorizedSeriesPage(
        data=[
            AuthorizedPoint(
                event_key=row["source_event_key"],
                revision=row["revision"],
                value=(
                    str(row["value"])
                    if row["value"] is not None
                    and series_id not in TYPED_MANUAL
                    and (
                        series_id not in {"NVDA_DAILY_OHLCV", "QLD_DAILY_OHLCV"}
                        or daily_bar_view(row) is not None
                    )
                    else None
                ),
                quality=(
                    "unknown"
                    if series_id.endswith("_DAILY_OHLCV") and daily_bar_view(row) is None
                    else yahoo_treasury_display_quality(
                        row["quality"], row["source_event_at"], cutoff
                    )
                    if series_id in YAHOO_DELAYED_BAR_IDS
                    else "stale"
                    if series_id
                    in {
                        "VIX_YAHOO_WS",
                        "VIX_YAHOO_HISTORY",
                        "WTI_YAHOO_FUTURES_HISTORY",
                        "BRENT_YAHOO_FUTURES_HISTORY",
                    }
                    and row["quality"] == "unknown"
                    and row["source_event_at"] is not None
                    and (cutoff - row["source_event_at"]).total_seconds() > 10
                    else row["quality"]
                ),
                source_event_at=row["source_event_at"],
                received_at=row["received_at"],
                available_at=row["available_at"],
                bar=daily_bar_view(row)
                if series_id in {"NVDA_DAILY_OHLCV", "QLD_DAILY_OHLCV"}
                else None,
                fundamentals={
                    k: row["metadata"]["metrics"].get(k)
                    for k in ("per_ttm", "per_forward", "pbr", "roe_ratio")
                }
                if series_id in {"NVDA_FUNDAMENTALS", "QLD_FUNDAMENTALS"}
                else None,
                fedwatch=fedwatch_view(row) if series_id in {FEDWATCH_SID, ARCHIVE_SID} else None,
                unit_basis=row["metadata"].get("unit_basis")
                if series_id.startswith("DRAM_")
                else None,
                source_unit_verified=row["metadata"].get("source_unit_verified")
                if series_id.startswith("DRAM_")
                else None,
            )
            for row in rows
        ],
        meta=AuthorizedMeta(
            request_id=request.state.request_id,
            series_id=series_id,
            source_id=entry.source_id,
            unit=entry.unit,
            currency=entry.currency,
            as_of=cutoff,
            permission=(
                "approved_personal_education" if private_use else "approved_with_redistribution"
            ),
            collector_status=health[0] if health else None,
            collector_checked_at=health[1] if health else None,
            collector_reason=health[2] if health else None,
        ),
    )

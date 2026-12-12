"""Read-only authorized Binance Options inventory, distinct from US expiry."""

import os
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, Cookie, HTTPException, Query, Request

from autoaxe.adapters.contracts import Contract, Identifier, Money, UtcTime
from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.entrypoints.auth import SESSION_COOKIE
from autoaxe.entrypoints.auth import _dsn as identity_dsn
from autoaxe.infrastructure.binance_options_store import query_snapshot
from autoaxe.infrastructure.market_store import PermissionDenied
from autoaxe.infrastructure.sessions import authorize

router = APIRouter(prefix="/api/v1/dashboard", tags=["dashboard-options"])


class OptionsSnapshotView(Contract):
    snapshot_id: str
    server_at: UtcTime
    captured_at: UtcTime
    available_at: UtcTime
    raw_sha256: str
    content_hash: str
    contract_count: int


class OptionContractView(Contract):
    symbol: Identifier
    underlying: Identifier
    side: Literal["CALL", "PUT"]
    status: str
    strike_price: Money
    quote_asset: Identifier
    expiry_at: UtcTime
    calendar_days_to_expiry: int | None


class OptionsMeta(Contract):
    request_id: Identifier
    as_of: UtcTime
    source_id: Literal["binance_options"] = "binance_options"
    total: int
    offset: int
    limit: int


class OptionsPage(Contract):
    snapshot: OptionsSnapshotView | None
    data: list[OptionContractView]
    meta: OptionsMeta


@router.get(
    "/binance-options-expirations",
    operation_id="listAuthorizedBinanceOptionsExpirations",
    response_model=OptionsPage,
)
def options_expirations(
    request: Request,
    sid: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
    as_of: UtcTime | None = None,
    underlying: str | None = Query(None, pattern=r"^[A-Z0-9_.-]{1,64}$"),
    offset: int = Query(0, ge=0, le=10000),
    limit: int = Query(100, ge=1, le=200),
) -> OptionsPage:
    dsn = os.environ.get("AUTOAXE_MARKET_READ_DSN")
    if not dsn:
        raise HTTPException(503, "market read authority not configured")
    try:
        with psycopg.connect(identity_dsn(), connect_timeout=3) as app:
            grant = authorize(app, sid, required_scope="indicators:read")
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            conn.execute("SET LOCAL statement_timeout = '3s'")
            clock = conn.execute("SELECT transaction_timestamp()").fetchone()
            assert clock is not None
            cutoff = as_of or clock[0]
            if cutoff > clock[0]:
                raise HTTPException(400, "future cutoff")
            snapshot, rows, total = query_snapshot(
                conn,
                cutoff,
                private_use=is_configured_owner(grant.subject_ref),
                underlying=underlying,
                offset=offset,
                limit=limit,
            )
    except (PermissionError, UnicodeError) as exc:
        raise HTTPException(401, "session invalid or insufficient scope") from exc
    except PermissionDenied as exc:
        raise HTTPException(403, "options access denied") from exc
    except psycopg.Error as exc:
        raise HTTPException(503, "options authority unavailable") from exc
    return OptionsPage(
        snapshot=OptionsSnapshotView.model_validate(snapshot) if snapshot else None,
        data=[OptionContractView.model_validate(row) for row in rows],
        meta=OptionsMeta(
            request_id=request.state.request_id,
            as_of=cutoff,
            total=total,
            offset=offset,
            limit=limit,
        ),
    )

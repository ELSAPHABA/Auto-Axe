"""Opt-in durable market polling; fixed series, no credentials in logs."""

import argparse
import asyncio
import os
import signal
from datetime import UTC, datetime
from threading import Event
from typing import Any

import httpx
import psycopg

from autoaxe.adapters.equity_http import DailyTransportUnavailable, load_approved_http
from autoaxe.adapters.transport import ProviderTransport, fetch_yahoo
from autoaxe.application.market_worker import require_open_circuit
from autoaxe.application.polling import YAHOO_TREASURY_SERIES, tick
from autoaxe.domain.catalog import FUTURES, RATIOS, TREASURY
from autoaxe.domain.market import YAHOO_NQ_ID, Candidate
from autoaxe.infrastructure.market_store import (
    PermissionDenied,
    gate,
    select_two_year,
    verify_connection,
)

RATIO_SERIES = {
    f"BINANCE_{kind.upper()}_{symbol}": (symbol, kind)
    for symbol in ("BTCUSDT", *FUTURES)
    for kind in RATIOS
}
TREASURY_SERIES = tuple(
    "UST_2Y_TREASURY" if tenor == "2Y" else f"UST_{tenor}_PAR_YIELD" for tenor in TREASURY
)
SCOPES = {
    "ratios": tuple(sorted(RATIO_SERIES)),
    "yahoo-treasury": tuple(sorted(YAHOO_TREASURY_SERIES)),
    "yahoo-nq": (YAHOO_NQ_ID,),
    "treasury-fallback": ("UST_2Y_TREASURY",),
    "treasury-official": TREASURY_SERIES,
}


def collect(
    dsn: str,
    sid: str,
    *,
    transport_options: dict[str, Any] | None = None,
    treasury_cycle: dict[tuple[str, int], list[Candidate]] | None = None,
) -> list[Candidate]:
    """Pin the approval throughout each request; the job runner fences storage."""
    with psycopg.connect(dsn, autocommit=True, connect_timeout=3) as conn:
        verify_connection(conn, write=True)
        version = gate(conn, sid, "fetch")["permission_version"]
        shared = treasury_cycle is not None and sid in TREASURY_SERIES
        scope = TREASURY_SERIES if shared else (sid,)

        def permit(requested: str) -> None:
            if requested not in scope:
                raise PermissionDenied("poll approval changed")
            grants = [gate(conn, requested, action) for action in ("fetch", "storage")]
            if any(grant["permission_version"] != version for grant in grants):
                raise PermissionDenied("poll approval changed")
            require_open_circuit(conn, grants[0])

        permit(sid)
        try:
            if sid in RATIO_SERIES:
                symbol, kind = RATIO_SERIES[sid]
                transport = ProviderTransport(
                    permit, network_opt_in=True, **(transport_options or {})
                )
                return asyncio.run(transport.ratios(symbol, kind))
            if sid in YAHOO_TREASURY_SERIES or sid == YAHOO_NQ_ID:
                return [fetch_yahoo(sid, permit, network_opt_in=True)]
            if sid in TREASURY_SERIES:
                month = datetime.now(UTC).strftime("%Y%m")
                if shared:
                    assert treasury_cycle is not None
                    key = (month, version)
                    # Each cycle is ephemeral. Every series checks its own
                    # current grant even when sharing the official response.
                    if key not in treasury_cycle:
                        transport = ProviderTransport(
                            permit, network_opt_in=True, **(transport_options or {})
                        )
                        treasury_cycle[key] = asyncio.run(transport.treasury(month))
                    permit(sid)
                    return [row for row in treasury_cycle[key] if row.series_id == sid]
                transport = ProviderTransport(
                    permit, network_opt_in=True, **(transport_options or {})
                )
                return asyncio.run(transport.treasury(month, series_id=sid))
            raise ValueError("unregistered operational polling series")
        except httpx.HTTPError as exc:
            raise ConnectionError("provider transport unavailable") from exc
        except DailyTransportUnavailable as exc:
            raise ValueError("reviewed HTTP contract unavailable") from exc


def poll_once(dsn: str, scope: str) -> dict[str, int]:
    cycle: dict[tuple[str, int], list[Candidate]] | None = (
        {} if scope == "treasury-official" else None
    )
    result = tick(dsn, SCOPES[scope], lambda sid: collect(dsn, sid, treasury_cycle=cycle))
    if scope in {"treasury-fallback", "treasury-official"}:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            select_two_year(conn, datetime.now(UTC))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=sorted(SCOPES), required=True)
    parser.add_argument("--execute-approved", required=True, action="store_true")
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--interval", type=int, choices=range(1, 61), default=60)
    args = parser.parse_args()
    dsn = os.getenv("AUTOAXE_MARKET_RUNTIME_DSN")
    if not dsn:
        parser.error("existing runtime DB required")
    if args.scope in {"yahoo-treasury", "yahoo-nq"} and load_approved_http() is None:
        parser.error("reviewed Yahoo HTTP contract required")
    stopped = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopped.set())
    while not stopped.is_set():
        try:
            result = poll_once(dsn, args.scope)
            print(
                f"{args.scope}: scheduled={result['scheduled']} processed={result['processed']}",
                flush=True,
            )
        except (psycopg.Error, ValueError, OSError):
            print(f"{args.scope}: blocked_or_unavailable", flush=True)
            if not args.daemon:
                raise SystemExit(1) from None
        if not args.daemon:
            return
        stopped.wait(args.interval)


if __name__ == "__main__":
    main()

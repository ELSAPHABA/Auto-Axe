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
from autoaxe.application.polling import YAHOO_TREASURY_SERIES, tick
from autoaxe.domain.catalog import FUTURES, RATIOS
from autoaxe.domain.market import Candidate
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
SCOPES = {
    "ratios": tuple(sorted(RATIO_SERIES)),
    "yahoo-treasury": tuple(sorted(YAHOO_TREASURY_SERIES)),
    "treasury-fallback": ("UST_2Y_TREASURY",),
}


def collect(
    dsn: str, sid: str, *, transport_options: dict[str, Any] | None = None
) -> list[Candidate]:
    """Pin the approval throughout each request; the job runner fences storage."""
    with psycopg.connect(dsn, autocommit=True, connect_timeout=3) as conn:
        verify_connection(conn, write=True)
        version = gate(conn, sid, "fetch")["permission_version"]

        def permit(requested: str) -> None:
            if requested != sid or any(
                gate(conn, sid, action)["permission_version"] != version
                for action in ("fetch", "storage")
            ):
                raise PermissionDenied("poll approval changed")

        permit(sid)
        try:
            if sid in RATIO_SERIES:
                symbol, kind = RATIO_SERIES[sid]
                transport = ProviderTransport(
                    permit, network_opt_in=True, **(transport_options or {})
                )
                return asyncio.run(transport.ratios(symbol, kind))
            if sid in YAHOO_TREASURY_SERIES:
                return [fetch_yahoo(sid, permit, network_opt_in=True)]
            if sid == "UST_2Y_TREASURY":
                transport = ProviderTransport(
                    permit, network_opt_in=True, **(transport_options or {})
                )
                return asyncio.run(
                    transport.treasury(datetime.now(UTC).strftime("%Y%m"), series_id=sid)
                )
            raise ValueError("unregistered operational polling series")
        except httpx.HTTPError as exc:
            raise ConnectionError("provider transport unavailable") from exc
        except DailyTransportUnavailable as exc:
            raise ValueError("reviewed HTTP contract unavailable") from exc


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
    if args.scope == "yahoo-treasury" and load_approved_http() is None:
        parser.error("reviewed Yahoo HTTP contract required")
    stopped = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopped.set())
    while not stopped.is_set():
        try:
            result = tick(dsn, SCOPES[args.scope], lambda sid: collect(dsn, sid))
            if args.scope == "treasury-fallback":
                with psycopg.connect(dsn, connect_timeout=3) as conn:
                    select_two_year(conn, datetime.now(UTC))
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

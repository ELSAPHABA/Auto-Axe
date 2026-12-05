"""Opt-in Binance spot/metal stream; oil is owned by its dedicated worker."""

import argparse
import asyncio
import os
import signal
from datetime import UTC, datetime

import httpx
import psycopg
from websockets.exceptions import WebSocketException

from autoaxe.adapters.providers import binance_rest_trade
from autoaxe.adapters.transport import ProviderTransport
from autoaxe.application.collection import FetchError, SourceUnavailable
from autoaxe.application.market_worker import record_health
from autoaxe.application.polling import record_failure
from autoaxe.application.stream_worker import run_stream
from autoaxe.domain.catalog import FUTURES
from autoaxe.domain.market import Candidate
from autoaxe.infrastructure.market_store import PermissionDenied, gate

METALS = ("XAUUSDT", "XAGUSDT", "COPPERUSDT")


async def recover_spot_recent(
    transport: ProviderTransport, start: int, end: int
) -> list[Candidate]:
    """Fill only an exact contiguous gap in the public recent-trade window."""
    if not 0 <= start <= end or end - start + 1 > 1000:
        raise SourceUnavailable("spot gap outside public recovery window")
    try:
        page = await transport.spot_recent_trades()
    except (httpx.HTTPError, TimeoutError) as exc:
        raise SourceUnavailable("spot recovery transport unavailable") from exc
    received = datetime.now(UTC)
    rows = [
        binance_rest_trade("BTCUSDT", raw, received, spot=True)
        for raw in page
        if start <= int(raw["id"]) <= end
    ]
    if [int(row.key) for row in rows] != list(range(start, end + 1)):
        raise SourceUnavailable("spot gap outside available recent trades")
    return rows


async def recover_spot(transport: ProviderTransport, start: int, end: int) -> list[Candidate]:
    """Bounded raw-ID recovery; public history only for an unavailable recent window."""
    if not 0 <= start <= end or end - start + 1 > 10000:
        raise SourceUnavailable("spot gap outside bounded recovery")
    if end - start + 1 <= 1000:
        try:
            return await recover_spot_recent(transport, start, end)
        except FetchError:
            raise  # never switch hosts after an HTTP denial or rate limit
        except SourceUnavailable as exc:
            if str(exc) != "spot gap outside available recent trades":
                raise
    rows: list[Candidate] = []
    for _ in range(10):
        if start > end:
            return rows
        try:
            page = await transport.spot_historical_trades(start, min(1000, end - start + 1))
        except (httpx.HTTPError, TimeoutError) as exc:
            raise SourceUnavailable("spot historical recovery transport unavailable") from exc
        if not page:
            raise SourceUnavailable("spot historical gap unavailable")
        received = datetime.now(UTC)
        for raw in page:
            row = binance_rest_trade("BTCUSDT", raw, received, spot=True)
            if int(row.key) != start or start > end:
                raise SourceUnavailable("unresolved spot historical gap")
            rows.append(row)
            start += 1
    if start <= end:
        raise SourceUnavailable("spot historical page limit reached")
    return rows


async def recover_metal(
    transport: ProviderTransport, symbol: str, start: int, end: int
) -> list[Candidate]:
    """Only the scoped contract's exact aggregate IDs, at most 10 pages."""
    if symbol not in METALS or not 1 <= start <= end or end - start + 1 > 10000:
        raise SourceUnavailable("metal gap outside recovery bound")
    rows: list[Candidate] = []
    for _ in range(10):
        if start > end:
            return rows
        try:
            page = await transport.futures_recovery(symbol, start - 1)
        except (httpx.HTTPError, TimeoutError) as exc:
            raise SourceUnavailable("metal recovery transport unavailable") from exc
        count = len(rows)
        received = datetime.now(UTC)
        for raw in page:
            row = binance_rest_trade(symbol, raw, received, spot=False)
            key = int(row.key)
            if key > end:
                break
            if key != start:
                raise SourceUnavailable("unresolved metal gap")
            rows.append(row)
            start += 1
        if len(rows) == count:
            raise SourceUnavailable("unresolved metal gap")
    if start <= end:
        raise SourceUnavailable("metal recovery page limit reached")
    return rows


async def run(dsn: str, *, spot: bool) -> None:
    ids = ("BITCOIN_BINANCE_SPOT",) if spot else tuple(FUTURES[s][0] for s in METALS)
    with psycopg.connect(dsn, autocommit=True, connect_timeout=3) as authority:
        versions = {sid: gate(authority, sid, "fetch")["permission_version"] for sid in ids}

        def permit(sid: str) -> None:
            if sid not in versions or any(
                gate(authority, sid, action)["permission_version"] != versions[sid]
                for action in ("fetch", "storage")
            ):
                raise PermissionDenied("stream approval changed")
            source = gate(authority, sid, "fetch")["source_id"]
            circuit = authority.execute(
                "SELECT permission_version,blocked,retry_at>clock_timestamp() "
                "FROM ops.poll_circuits WHERE source_id=%s",
                (source,),
            ).fetchone()
            if circuit and circuit[0] == versions[sid] and (circuit[1] or circuit[2]):
                raise PermissionDenied("provider circuit open")

        transport = ProviderTransport(permit, network_opt_in=True)

        async def recover(sid: str, start: int, end: int) -> list[Candidate]:
            if spot:
                return await recover_spot(transport, start, end)
            symbol = next(s for s in METALS if FUTURES[s][0] == sid)
            rows = await recover_metal(transport, symbol, start, end)
            print(f"metal recovery: {symbol} {start}-{end}, {len(rows)} aggregate IDs", flush=True)
            return rows

        try:
            for sid in ids:
                permit(sid)
            if not await run_stream(
                dsn,
                lambda: transport.trades(spot=spot, futures_symbols=None if spot else METALS),
                recover,
                spot=spot,
                max_reconnects=3,
                sleep=asyncio.sleep,
                futures_symbols=None if spot else METALS,
            ):
                print("market stream: another leader is active", flush=True)
                return
        except FetchError as exc:
            with psycopg.connect(dsn) as conn:
                for sid in ids:
                    record_failure(conn, sid, exc)
            raise
        except (OSError, WebSocketException, SourceUnavailable, ValueError):
            # Fail closed; operator restarts after investigating the gap or
            # provider error. No automatic restart loop on an unresolved gap.
            with psycopg.connect(dsn) as conn:
                for sid in ids:
                    record_health(conn, sid, "blocked", "stream_requires_review")
            raise


async def run_until_signal(dsn: str, *, spot: bool) -> None:
    """Linux SIGTERM (Docker stop/systemd) cancels the stream cleanly."""
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(run(dsn, spot=spot))
    installed = False
    try:
        try:
            loop.add_signal_handler(signal.SIGTERM, task.cancel)
            installed = True
        except (NotImplementedError, RuntimeError):
            # Windows event loops have no add_signal_handler; Ctrl-C is
            # handled by asyncio.run's normal cancellation path.
            pass
        await task
    except asyncio.CancelledError:
        if not installed:
            raise
    finally:
        if installed:
            loop.remove_signal_handler(signal.SIGTERM)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=("spot", "metals"), required=True)
    parser.add_argument("--execute-approved", action="store_true", required=True)
    args = parser.parse_args()
    dsn = os.getenv("AUTOAXE_MARKET_RUNTIME_DSN")
    if not dsn:
        parser.error("existing runtime DB required")
    try:
        asyncio.run(run_until_signal(dsn, spot=args.scope == "spot"))
    except (psycopg.Error, OSError, WebSocketException, SourceUnavailable, ValueError) as exc:
        reason = type(exc).__name__
        if isinstance(exc, FetchError):
            reason = f"provider_http_{exc.status}"
        elif isinstance(exc, psycopg.Error) and exc.sqlstate:
            reason += f":{exc.sqlstate}"
        elif isinstance(exc, ValueError) and str(exc) == "future source event":
            reason = "future_source_event_check_host_clock"
        elif type(exc) is SourceUnavailable:
            # All SourceUnavailable messages in this CLI are fixed strings.
            reason = str(exc)
        print(
            f"market stream: {reason}; blocked or unavailable; operator review required", flush=True
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()

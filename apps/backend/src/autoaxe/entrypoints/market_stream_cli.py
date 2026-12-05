"""Opt-in Binance spot/metal stream; oil is owned by its dedicated worker."""

import argparse
import asyncio
import os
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
                return await recover_spot_recent(transport, start, end)
            symbol = next(s for s in METALS if FUTURES[s][0] == sid)
            if not 0 < end - start + 1 <= 10000:
                raise SourceUnavailable("gap outside recovery bound")
            rows: list[Candidate] = []
            for _ in range(10):
                if start > end:
                    return rows
                permit(sid)
                page = await transport.futures_recovery(symbol, start - 1)
                count = len(rows)
                for raw in page:
                    row = binance_rest_trade(symbol, raw, datetime.now(UTC), spot=False)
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

        try:
            for sid in ids:
                permit(sid)
            if not await run_stream(
                dsn,
                lambda: transport.trades(spot=spot, futures_symbols=None if spot else METALS),
                recover,
                spot=spot,
                max_reconnects=3 if spot else 0,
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=("spot", "metals"), required=True)
    parser.add_argument("--execute-approved", action="store_true", required=True)
    args = parser.parse_args()
    dsn = os.getenv("AUTOAXE_MARKET_RUNTIME_DSN")
    if not dsn:
        parser.error("existing runtime DB required")
    try:
        asyncio.run(run(dsn, spot=args.scope == "spot"))
    except (psycopg.Error, OSError, WebSocketException, SourceUnavailable, ValueError):
        print("market stream: blocked or unavailable; operator review required", flush=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()

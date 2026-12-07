"""Opt-in, no-persistence Yahoo WS diagnostics; not a production data collector.

    apps/backend/.venv/Scripts/python.exe scripts/phase2_yahoo_ws_probe.py \
        --allow-live-yahoo --symbols ^VIX NVDA --seconds 50

No Yahoo HTTP requests, retries, redirects, proxies, DB writes, trading,
full provider payloads or exact quote prices in diagnostic output.
"""

import argparse
import asyncio
import base64
import json
import statistics
import time
from collections import Counter
from datetime import UTC, datetime
from importlib.metadata import version

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException
from yfinance.pricing_pb2 import PricingData

URL = "wss://streamer.finance.yahoo.com/?version=2"
# Oil Yahoo WebSocket probes retired: WTI and Brent use HTTP-only contingency.
ALLOWED = frozenset({"^VIX", "NVDA", "QLD"})
MAX_BYTES = 64_000


class NoRedirect(connect):
    def process_redirect(self, exc: Exception) -> Exception | str:
        return exc


async def probe(symbol: str, seconds: int) -> dict:
    started = datetime.now(UTC)
    statuses = Counter()
    source_ms = []
    ages = []
    currencies = Counter()
    markets = Counter()
    frame_count = 0
    status = "not_connected"
    error_kind = None
    http_status = None
    try:
        async with NoRedirect(
            URL,
            open_timeout=10,
            close_timeout=3,
            ping_interval=20,
            ping_timeout=20,
            max_size=MAX_BYTES,
            max_queue=8,
            proxy=None,
            compression=None,
        ) as ws:
            status = "connected"
            sub = json.dumps({"subscribe": [symbol]})
            await asyncio.wait_for(ws.send(sub), timeout=5)
            status = "subscribed"
            deadline = time.monotonic() + seconds
            heartbeat = time.monotonic() + 15
            while time.monotonic() < deadline and frame_count < 1000:
                if time.monotonic() >= heartbeat:
                    await asyncio.wait_for(ws.send(sub), timeout=5)
                    heartbeat = time.monotonic() + 15
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(),
                        timeout=min(2.0, max(0.001, deadline - time.monotonic())),
                    )
                except TimeoutError:
                    continue
                frame_count += 1
                received = datetime.now(UTC)
                if not isinstance(raw, (str, bytes)) or len(raw) > MAX_BYTES:
                    statuses["invalid_frame"] += 1
                    continue
                try:
                    envelope = json.loads(raw)
                    encoded = (
                        envelope.get("message") if isinstance(envelope, dict) else None
                    )
                    if not isinstance(encoded, str) or not encoded:
                        statuses["control_or_unrecognized_envelope"] += 1
                        continue
                    pricing = PricingData()
                    pricing.ParseFromString(base64.b64decode(encoded, validate=True))
                    if pricing.id != symbol:
                        statuses["other_symbol"] += 1
                        continue
                    stamp_ms = int(pricing.time)
                    if stamp_ms <= 0:
                        statuses["missing_time"] += 1
                        continue
                    timestamp = datetime.fromtimestamp(stamp_ms / 1000, UTC)
                    source_ms.append(stamp_ms)
                    ages.append(round((received - timestamp).total_seconds(), 3))
                    currencies[str(pricing.currency) or "unspecified"] += 1
                    markets[str(pricing.market_hours)] += 1
                    statuses["valid_protobuf"] += 1
                except (ValueError, TypeError, OverflowError):
                    statuses["invalid_protobuf"] += 1
            status = "completed"
    except InvalidStatus as exc:
        status, error_kind, http_status = (
            "failed",
            "InvalidStatus",
            exc.response.status_code,
        )
    except (OSError, TimeoutError, ValueError, WebSocketException) as exc:
        status, error_kind = "failed", type(exc).__name__
    return {
        "symbol": symbol,
        "started_utc": started.isoformat(),
        "ended_utc": datetime.now(UTC).isoformat(),
        "status": status,
        "error_kind": error_kind,
        "handshake_status": http_status,
        "received_frames": frame_count,
        "counts": dict(statuses),
        "unique_provider_times": len(set(source_ms)),
        "first_source_utc": datetime.fromtimestamp(source_ms[0] / 1000, UTC).isoformat()
        if source_ms
        else None,
        "last_source_utc": datetime.fromtimestamp(source_ms[-1] / 1000, UTC).isoformat()
        if source_ms
        else None,
        "age_seconds": {
            "min": min(ages),
            "median": statistics.median(ages),
            "max": max(ages),
        }
        if ages
        else None,
        "currency_codes": dict(currencies),
        "market_hours_codes": dict(markets),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-live-yahoo", action="store_true", required=True)
    parser.add_argument("--symbols", nargs="+", required=True)
    parser.add_argument("--seconds", type=int, default=45)
    args = parser.parse_args()
    if not 1 <= args.seconds <= 60:
        parser.error("--seconds must be within 1..60")
    if not 1 <= len(args.symbols) <= 4 or len(set(args.symbols)) != len(args.symbols):
        parser.error("use 1..4 distinct symbols")
    if not set(args.symbols) <= ALLOWED:
        parser.error("unrecognized symbol")
    if version("yfinance") != "1.8.0":
        parser.error("reviewed yfinance 1.8.0 decoder required")

    async def gather_probes() -> list[dict]:
        return list(
            await asyncio.gather(*(probe(s, args.seconds) for s in args.symbols))
        )

    results = asyncio.run(gather_probes())
    print(
        json.dumps(
            {"probe": "yahoo_ws_technical_only", "results": results}, ensure_ascii=False
        )
    )
    if any(result["status"] != "completed" for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

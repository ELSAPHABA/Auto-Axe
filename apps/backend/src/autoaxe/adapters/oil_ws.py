"""Fixed individual Binance oil streams. Yahoo oil fallback is HTTP-only."""

import asyncio
import ssl
from collections.abc import AsyncGenerator, Callable
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from autoaxe.adapters.providers import binance_trade
from autoaxe.application.collection import FetchError, SourceUnavailable
from autoaxe.domain.canonical import strict_json
from autoaxe.domain.market import Candidate

OIL = {
    "WTI": ("CLUSDT", "WTI_BINANCE_PERP_SNAPSHOT", "CL=F", "WTI_YAHOO_FUTURES_WS"),
    "BRENT": ("BZUSDT", "BRENT_BINANCE_PERP_SNAPSHOT", "BZ=F", "BRENT_YAHOO_FUTURES_WS"),
}
# OIL tuple's final identifiers are deprecated Yahoo WS series kept only for
# historical data/catalog compatibility. No Yahoo oil websocket is opened.
MAX_BYTES = 64_000
SESSION_SECONDS = 60
MAX_MESSAGES = 10_000
Permit = Callable[[], None]


class StreamFailure(ConnectionError):
    """Only genuine connection failure, never a permission/schema error."""


class FixedConnect(connect):
    def process_redirect(self, exc: Exception) -> Exception | str:
        return exc


def primary_candidate(oil: str, raw: dict[str, Any], received: datetime) -> Candidate:
    symbol, sid, _, _ = OIL[oil]
    item = binance_trade(raw, received, spot=False)
    if item.metadata["symbol"] != symbol or item.value is None or Decimal(item.value) <= 0:
        raise ValueError("unexpected Binance oil trade")
    # Latest-price snapshot only. Never advance the contiguous trade ledger.
    return replace(
        item,
        series_id=sid,
        key="ws:" + item.key,
        metadata={
            **item.metadata,
            "provenance": "binance_oil_ws_snapshot",
            "instrument_type": "commodity_linked_perpetual",
            "contiguous_trade_ledger": False,
        },
    )


async def _frames(
    url: str,
    permit: Permit,
    *,
    seconds: int,
    opener: Callable[..., Any] = FixedConnect,
) -> AsyncGenerator[tuple[str | bytes, datetime], None]:
    if not 1 <= seconds <= SESSION_SECONDS:
        raise ValueError("invalid bounded oil session")
    loop = asyncio.get_running_loop()
    permit()
    try:
        async with opener(
            url,
            open_timeout=10,
            close_timeout=5,
            proxy=None,
            compression=None,
            ping_interval=20,
            ping_timeout=20,
            max_size=MAX_BYTES,
            max_queue=8,
        ) as ws:
            permit()
            deadline = loop.time() + seconds
            count = 0
            while loop.time() < deadline and count < MAX_MESSAGES:
                wait = min(5.0, deadline - loop.time())
                if wait <= 0:
                    continue
                permit()
                try:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), wait)
                    except TimeoutError:
                        continue
                finally:
                    permit()
                received = datetime.now(UTC)
                if not isinstance(raw, (str, bytes)) or len(raw) > MAX_BYTES:
                    raise ValueError("invalid oil WS frame")
                count += 1
                yield raw, received
            # Quiet Binance socket or planned rollover is not a provider failure.
    except InvalidStatus as exc:
        raise FetchError(
            exc.response.status_code, exc.response.headers.get("Retry-After")
        ) from None
    except ConnectionClosed as exc:
        if exc.rcvd is None or exc.rcvd.code in (1000, 1001, 1011, 1012, 1013):
            raise StreamFailure("oil WS disconnected") from None
        raise SourceUnavailable("oil WS protocol or policy rejection") from None
    except ssl.SSLError:
        raise SourceUnavailable("oil WS TLS failure") from None
    except OSError:
        raise StreamFailure("oil WS connection failed") from None
    except WebSocketException:
        raise SourceUnavailable("oil WS protocol rejected") from None
    finally:
        permit()


async def binance_quotes(
    oil: str,
    permit: Permit,
    *,
    seconds: int = SESSION_SECONDS,
) -> AsyncGenerator[Candidate, None]:
    from contextlib import aclosing

    symbol = OIL[oil][0]
    url = f"wss://fstream.binance.com/market/stream?streams={symbol.lower()}@aggTrade"
    async with aclosing(_frames(url, permit, seconds=seconds)) as frames:
        async for raw, received in frames:
            row = strict_json(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
            if not isinstance(row, dict):
                raise ValueError("invalid Binance oil frame")
            yield primary_candidate(oil, row, received)

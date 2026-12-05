"""Chart-only Yahoo oil fallback; never a verified settlement or live quote."""

import hashlib
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from autoaxe.adapters.equity_http import (
    CHART,
    ApprovedHTTP,
    DailyTransportUnavailable,
    _get,
    _number,
)
from autoaxe.adapters.oil_ws import OIL
from autoaxe.domain.market import Candidate, Quality
from autoaxe.domain.oil_calendar import NY, bar_day_limit, completed_day, market_open, normal_day
from autoaxe.domain.types import utc_string

HISTORY = {oil: oil + "_YAHOO_FUTURES_HISTORY" for oil in OIL}
URLS = {oil: CHART + "/" + quote(row[2], safe="") for oil, row in OIL.items()}
HISTORY_SECONDS = 300


def load_oil_http() -> ApprovedHTTP | None:
    path = os.getenv("AUTOAXE_YAHOO_OIL_HTTP_CONTRACT")
    digest = os.getenv("AUTOAXE_YAHOO_OIL_HTTP_CONTRACT_SHA256")
    if not path and not digest:
        return None
    try:
        if not path or not digest:
            raise ValueError("incomplete oil chart contract")
        with Path(path).open("rb") as file:
            raw = file.read(65537)
        if len(raw) > 65536 or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("oil chart contract digest mismatch")
        doc = json.loads(raw)
        if (
            set(doc) != {"version", "evidence_ref", "expires_at", "chart_urls"}
            or type(doc["version"]) is not int
            or doc["version"] != 1
            or doc["chart_urls"] != URLS
        ):
            raise ValueError("unsupported oil chart contract")
        contract = ApprovedHTTP(
            doc["evidence_ref"],
            datetime.fromisoformat(doc["expires_at"]),
            "oil_chart_unadjusted",
            {},
        )
        contract.check(datetime.now(UTC))
        return contract
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise DailyTransportUnavailable("oil chart contract not verified") from exc


def normalize_chart(oil: str, payload: Any, received: datetime) -> Candidate:
    symbol = OIL[oil][2]
    try:
        chart = payload["chart"]
        if chart["error"] is not None or len(chart["result"]) != 1:
            raise ValueError("Yahoo oil chart unavailable")
        row = chart["result"][0]
        meta = row["meta"]
        if (
            meta["symbol"] != symbol
            or meta["currency"] != "USD"
            or meta["instrumentType"] != "FUTURE"
            or meta["exchangeName"] != "NYM"
            or meta["exchangeTimezoneName"] != "America/New_York"
            or meta["dataGranularity"] != "1d"
        ):
            raise ValueError("Yahoo oil chart identity mismatch")
        stamps, quotes = row["timestamp"], row["indicators"]["quote"]
        if not 1 <= len(stamps) <= 20 or len(quotes) != 1:
            raise ValueError("Yahoo oil chart shape mismatch")
        bars = {}
        for raw, value in zip(stamps, quotes[0]["close"], strict=True):
            if type(raw) is not int:
                raise ValueError("invalid oil bar timestamp")
            at = datetime.fromtimestamp(raw, UTC)
            day = at.astimezone(NY).date()
            if at > received or day in bars:
                raise ValueError("future or duplicate oil bar")
            if value is not None:
                close = _number(value)
                if close <= 0:
                    raise ValueError("invalid oil close")
                bars[day] = (at, close)
        if not bars:
            raise ValueError("missing oil daily bars")
        open_now = market_open(received)
        completed_day(received)  # fail closed outside the reviewed years
        # Retain actual prior shortened-day bars, but do not classify them
        # as confirmed closes or assume the exact holiday trading schedule.
        eligible = [d for d in bars if d <= bar_day_limit(received)]
        if not eligible:
            raise ValueError("missing completed oil bar")
        day = max(eligible)
        bar_at, close = bars[day]
        raw_time, raw_price = meta.get("regularMarketTime"), meta.get("regularMarketPrice")
        quote_at, price = None, None
        if raw_time is not None and raw_price is not None:
            if type(raw_time) is not int:
                raise ValueError("invalid oil quote time")
            quote_at = datetime.fromtimestamp(raw_time, UTC)
            price = _number(raw_price)
            if quote_at > received or price <= 0:
                raise ValueError("invalid oil quote")
        corroborated = (
            quote_at is not None
            and price is not None
            and quote_at.astimezone(NY).date() == day
            and abs(price - close) <= Decimal("0.00001")
        )
        if open_now and quote_at is not None and price is not None and quote_at > bar_at:
            value, stamp, kind = price, quote_at, "last_quote"
            key = "http:" + utc_string(stamp)
        else:
            value = price if corroborated and price is not None else close
            stamp = quote_at if corroborated and quote_at is not None else bar_at
            kind = "last_close" if corroborated and normal_day(day) else "daily_close_candidate"
            key = "close:" + day.isoformat()
        return Candidate(
            HISTORY[oil],
            key,
            str(value),
            stamp,
            received,
            received,
            Quality.STALE if (received - stamp).total_seconds() > 10 else Quality.UNKNOWN,
            {
                "symbol": symbol,
                "quote_currency": "USD",
                "instrument_type": "commodity_futures_continuous_quote",
                "provenance": "yahoo_oil_chart_fallback",
                "price_type": kind,
                "bar_session_date": day.isoformat(),
                "raw_daily_close": str(close),
                "bar_timestamp": utc_string(bar_at),
                "timestamp_semantics": (
                    "provider_quote_timestamp"
                    if kind == "last_quote" or corroborated
                    else "daily_bar_label"
                ),
                "quote_corroborated": corroborated,
                "session_verified": False,
                "live_verified": False,
                "contract_month_verified": False,
                "fallback_only": True,
                "automated_trading_allowed": False,
                "provider_short_name": str(meta.get("shortName", ""))[:128],
            },
        )
    except (KeyError, TypeError, OverflowError, IndexError) as exc:
        raise ValueError("Yahoo oil chart schema changed") from exc


def fetch_history(oil: str, permit: Callable[[], None], contract: ApprovedHTTP) -> Candidate:
    with httpx.Client(trust_env=False, follow_redirects=False) as client:
        payload = _get(
            client,
            URLS[oil],
            {"range": "5d", "interval": "1d", "includePrePost": "false"},
            permit,
            contract,
        )
    return normalize_chart(oil, payload, datetime.now(UTC))

"""Fixed Yahoo chart HTTP fallback, never a verified live quote.

The separate quoteSummary endpoint returned 401 Invalid Crumb in the live test.
Use the chart's own regularMarketPrice/Time as corroborating quote metadata;
never retry through alternate auth endpoints or silently bypass a denial.
"""

import hashlib
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from autoaxe.adapters.equity_http import (
    CHART,
    ApprovedHTTP,
    DailyTransportUnavailable,
    _get,
    _number,
)
from autoaxe.domain.market import Candidate, Quality
from autoaxe.domain.types import utc_string
from autoaxe.domain.vix_calendar import NY, close_at, last_completed_day, market_state

SID = "VIX_YAHOO_HISTORY"
SYMBOL = "^VIX"
URL = CHART + "/%5EVIX"


class HistoryNotReady(RuntimeError):
    """The last scheduled completed trading day's bar is not published yet."""


def load_vix_http() -> ApprovedHTTP | None:
    path = os.getenv("AUTOAXE_VIX_HTTP_CONTRACT")
    digest = os.getenv("AUTOAXE_VIX_HTTP_CONTRACT_SHA256")
    if not path and not digest:
        return None
    try:
        if not path or not digest:
            raise ValueError("incomplete VIX history contract")
        with Path(path).open("rb") as file:
            raw = file.read(65537)
        if len(raw) > 65536 or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("VIX history contract digest mismatch")
        doc = json.loads(raw)
        if (
            set(doc) != {"version", "evidence_ref", "expires_at", "chart_url"}
            or type(doc["version"]) is not int
            or doc["version"] != 1
            or doc["chart_url"] != URL
        ):
            raise ValueError("invalid VIX history contract")
        contract = ApprovedHTTP(
            doc["evidence_ref"],
            datetime.fromisoformat(doc["expires_at"]),
            "vix_chart_unadjusted",
            {},
        )
        contract.check(datetime.now(UTC))
        return contract
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise DailyTransportUnavailable("VIX history contract not verified") from exc


def normalize_chart(payload: Any, received: datetime) -> Candidate:
    try:
        chart = payload["chart"]
        if chart["error"] is not None or len(chart["result"]) != 1:
            raise ValueError("Yahoo VIX chart unavailable")
        row = chart["result"][0]
        meta = row["meta"]
        if (
            meta["symbol"] != SYMBOL
            or meta["instrumentType"] != "INDEX"
            or meta["exchangeTimezoneName"] not in {"America/Chicago", "America/New_York"}
            or meta["dataGranularity"] != "1d"
        ):
            raise ValueError("Yahoo VIX identity mismatch")
        stamps, quotes = row["timestamp"], row["indicators"]["quote"]
        if not 1 <= len(stamps) <= 20 or len(quotes) != 1:
            raise ValueError("Yahoo VIX chart shape mismatch")
        day = last_completed_day(received)
        history = []
        for raw, value in zip(stamps, quotes[0]["close"], strict=True):
            if type(raw) is not int:
                raise ValueError("invalid bar time")
            at = datetime.fromtimestamp(raw, UTC)
            if at > received:
                raise ValueError("future bar time")
            if at.astimezone(NY).date() == day and value is not None:
                history.append((at, _number(value)))
        if not history:
            raise HistoryNotReady("last completed VIX day missing")
        if len(history) != 1:
            raise ValueError("duplicated last completed VIX day")
        bar_at, close = history[0]
        if close <= 0:
            raise ValueError("invalid VIX daily close")
        raw_time = meta.get("regularMarketTime")
        raw_price = meta.get("regularMarketPrice")
        quote_at = None
        price = None
        if raw_time is not None and raw_price is not None:
            if type(raw_time) is not int:
                raise ValueError("invalid quote time")
            quote_at = datetime.fromtimestamp(raw_time, UTC)
            price = _number(raw_price)
        if quote_at is not None and (quote_at > received or price is None or price <= 0):
            raise ValueError("invalid VIX quote")
        state = market_state(received)
        quote_matches = (
            quote_at is not None
            and price is not None
            and quote_at.astimezone(NY).date() == day
            and quote_at >= close_at(day)
            and abs(price - close) <= Decimal("0.00001")
        )
        if (
            state != "open"
            or quote_at is None
            or price is None
            or quote_at.astimezone(NY).date() <= day
        ):
            # Daily close is a bar value, not a timestamped tick. Only use
            # quote time when that same-day quote corroborates the daily close.
            value = price if quote_matches and price is not None else close
            stamp = quote_at if quote_matches and quote_at is not None else bar_at
            kind = "last_close" if quote_matches else "daily_close_candidate"
            key = "close:" + day.isoformat()
            semantics = "provider_quote_timestamp" if quote_matches else "daily_bar_label"
        else:
            value, stamp = price, quote_at
            kind, key = "last_quote", "http:" + utc_string(quote_at)
            semantics = "provider_quote_timestamp"
        return Candidate(
            SID,
            key,
            str(value),
            stamp,
            received,
            received,
            Quality.STALE if (received - stamp).total_seconds() > 10 else Quality.UNKNOWN,
            {
                "symbol": SYMBOL,
                "provenance": "yahoo_chart_fallback",
                "price_type": kind,
                "timestamp_semantics": semantics,
                "bar_session_date": day.isoformat(),
                "bar_timestamp": utc_string(bar_at),
                "raw_daily_close": str(close),
                "quote_corroborated": quote_matches,
                "session_verified": False,
                "live_verified": False,
                "automated_trading_allowed": False,
            },
        )
    except (KeyError, TypeError, OverflowError, IndexError) as exc:
        raise ValueError("Yahoo VIX chart schema changed") from exc


def fetch_close(contract: ApprovedHTTP, permit: Callable[[], None]) -> Candidate:
    with httpx.Client(trust_env=False, follow_redirects=False) as client:
        payload = _get(
            client,
            URL,
            {"range": "5d", "interval": "1d", "includePrePost": "false"},
            permit,
            contract,
        )
    return normalize_chart(payload, datetime.now(UTC))

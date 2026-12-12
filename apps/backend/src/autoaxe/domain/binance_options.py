"""Bounded exchangeInfo contract snapshot; never US witching evidence."""

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from autoaxe.domain.canonical import strict_json
from autoaxe.domain.types import decimal_string, utc_datetime

SOURCE = "binance_options"
URL = "https://eapi.binance.com/eapi/v1/exchangeInfo"
MAX_CONTRACTS = 10000
MAX_BYTES = 4_000_000


def _stamp(value: object) -> datetime:
    if type(value) is not int or not 946684800000 <= value < 4102444800000:
        raise ValueError("invalid option epoch milliseconds")
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=value)


def _token(value: object, pattern: str) -> str:
    if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
        raise ValueError("invalid option identity")
    return value


@dataclass(frozen=True)
class OptionSnapshot:
    server_at: datetime
    captured_at: datetime
    raw_sha256: str
    contracts: tuple[dict[str, str], ...]


def parse_exchange_info(raw: bytes, captured_at: datetime) -> OptionSnapshot:
    if not 1 <= len(raw) <= MAX_BYTES:
        raise ValueError("invalid option snapshot size")
    payload = strict_json(raw.decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("timezone") != "UTC":
        raise ValueError("unexpected exchangeInfo root/timezone")
    stamp = _stamp(payload.get("serverTime"))
    captured_at = utc_datetime(captured_at)
    rows = payload.get("optionSymbols")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_CONTRACTS:
        raise ValueError("empty or oversized contract inventory")
    seen: set[str] = set()
    contracts = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid contract row")
        symbol = _token(row.get("symbol"), r"[A-Z0-9_.-]{1,128}")
        underlying = _token(row.get("underlying"), r"[A-Z0-9_.-]{1,64}")
        side = _token(row.get("side"), r"CALL|PUT")
        status = _token(row.get("status"), r"[A-Z0-9_]{1,32}")
        strike = decimal_string(row.get("strikePrice"))
        if symbol in seen or Decimal(strike) <= 0:
            raise ValueError("duplicate symbol or invalid strike")
        seen.add(symbol)
        contracts.append(
            {
                "symbol": symbol,
                "underlying": underlying,
                "side": side,
                "status": status,
                "strike_price": strike,
                "quote_asset": _token(row.get("quoteAsset"), r"[A-Z0-9]{1,24}"),
                "expiry_at": _stamp(row.get("expiryDate")).isoformat(),
            }
        )
    return OptionSnapshot(
        stamp,
        captured_at,
        hashlib.sha256(raw).hexdigest(),
        tuple(sorted(contracts, key=lambda r: (r["expiry_at"], r["symbol"]))),
    )

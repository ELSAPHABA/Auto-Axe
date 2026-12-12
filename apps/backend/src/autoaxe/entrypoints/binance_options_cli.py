"""Opt-in public Binance Options contract inventory only; no order/API keys."""

import argparse
import os
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import psycopg
from psycopg import Connection

from autoaxe.adapters.official_documents import _get_bytes
from autoaxe.application.document_fetch import capture_once
from autoaxe.application.official_macro import OfficialSourceError
from autoaxe.domain.binance_options import SOURCE, URL, OptionSnapshot, parse_exchange_info
from autoaxe.infrastructure.binance_options_store import store_snapshot
from autoaxe.infrastructure.market_store import PermissionDenied


def collect_once(dsn: str, client: httpx.Client) -> OptionSnapshot:
    def fetch(permit: Callable[[], None]) -> OptionSnapshot:
        raw = _get_bytes(
            client, URL, ("application/json",), permit, "Auto-Axe/0.1 educational collector"
        )
        try:
            return parse_exchange_info(raw, datetime.now(UTC))
        except (ValueError, UnicodeError) as exc:
            raise OfficialSourceError("invalid options exchangeInfo snapshot") from exc

    def persist(conn: Connection[Any], result: OptionSnapshot, version: int) -> None:
        store_snapshot(conn, result, version)

    return capture_once(dsn, SOURCE, fetch, persist=persist)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute-approved", action="store_true")
    args = parser.parse_args()
    dsn = os.environ.get("AUTOAXE_MARKET_RUNTIME_DSN")
    if not args.execute_approved or not dsn:
        parser.error("explicit opt-in and existing runtime DB required")
    try:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=5) as client:
            result = collect_once(dsn, client)
        print(f"observed contracts={len(result.contracts)} raw_sha256={result.raw_sha256}")
    except (PermissionDenied, OfficialSourceError, ValueError, psycopg.Error):
        raise SystemExit("options inventory unavailable or not due") from None


if __name__ == "__main__":
    main()

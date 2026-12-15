"""Offline audit of lawfully retained Yahoo daily chart bytes and reviewed evidence.

This is not a collector, a finality grant, or a ledger importer. Independent
reviewers must verify the source rights, regular-session scope, corporate-action
adjustment and finality of the exact captured response.
"""

import argparse
import hashlib
import json
import re
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal, DecimalException
from pathlib import Path
from typing import Any

from autoaxe.adapters.equity_http import CHART, MAX_BODY, ApprovedHTTP, chart_rows
from autoaxe.domain.canonical import strict_json
from autoaxe.domain.equity_cache import confirmed_cache, feature_snapshot
from autoaxe.domain.equity_calendar import ReviewedCalendar, load_calendar
from autoaxe.domain.equity_samples import history_candidates
from autoaxe.domain.types import decimal_string, utc_datetime
from autoaxe.domain.volume import NEW_YORK, SYMBOLS

MAX_MANIFEST = 256_000


def _pin(raw: bytes, digest: object, maximum: int) -> None:
    if (
        not isinstance(digest, str)
        or not re.fullmatch(r"[0-9a-f]{64}", digest)
        or not 1 <= len(raw) <= maximum
        or hashlib.sha256(raw).hexdigest() != digest
    ):
        raise ValueError("evidence hash or size mismatch")


def _reference(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 512:
        raise ValueError("missing reviewed evidence reference")
    return value


def _day(value: str) -> date:
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("noncanonical evidence date")
    return parsed


def _raw_json(raw: bytes) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def invalid(_: str) -> Any:
        raise ValueError("nonfinite chart number")

    return json.loads(
        raw.decode("utf-8"), parse_float=Decimal, object_pairs_hook=pairs, parse_constant=invalid
    )


def _number(value: object) -> Decimal:
    if type(value) is not int and not isinstance(value, Decimal):
        raise ValueError("non-numeric original chart value")
    return Decimal(decimal_string(str(value)))


def qualify(
    raw: bytes,
    manifest: bytes,
    manifest_sha256: str,
    calendar: ReviewedCalendar,
    cutoff: datetime,
) -> dict[str, object]:
    """Bind the original bytes to explicit per-session evidence, not date-only finality.

    The supplied cutoff is an audit cutoff, not an override of the runtime clock.
    Completeness refers only to the requested interval and supplied evidence.
    """
    cutoff = utc_datetime(cutoff)
    _pin(manifest, manifest_sha256, MAX_MANIFEST)
    doc = strict_json(manifest.decode("utf-8"))
    if (
        not isinstance(doc, dict)
        or set(doc)
        != {
            "version",
            "raw_sha256",
            "symbol",
            "source_url",
            "start",
            "end",
            "received_at",
            "reviewed_at",
            "rights_evidence_ref",
            "reviewer_ref",
            "regular_session_evidence_ref",
            "adjustment_evidence_ref",
            "adjustment_generation",
            "timestamp_basis",
            "sessions",
        }
        or type(doc["version"]) is not int
        or doc["version"] != 1
    ):
        raise ValueError("unsupported bar evidence manifest")
    _pin(raw, doc["raw_sha256"], MAX_BODY)
    symbol = doc["symbol"]
    if symbol not in SYMBOLS or doc["source_url"] != f"{CHART}/{symbol}":
        raise ValueError("wrong chart source or symbol")
    start, end = _day(doc["start"]), _day(doc["end"])
    received = utc_datetime(datetime.fromisoformat(doc["received_at"]))
    reviewed = utc_datetime(datetime.fromisoformat(doc["reviewed_at"]))
    if not 0 <= (end - start).days <= 600 or not received <= reviewed <= cutoff:
        raise ValueError("invalid range or receipt/review cutoff")
    for field in (
        "rights_evidence_ref",
        "reviewer_ref",
        "regular_session_evidence_ref",
        "adjustment_evidence_ref",
    ):
        _reference(doc[field])
    generation = _reference(doc["adjustment_generation"])
    if len(generation) > 128:
        raise ValueError("invalid adjustment generation")
    times = {"regular_open": time(9, 30), "local_date_label": time.min}
    if doc["timestamp_basis"] not in times:
        raise ValueError("unknown daily timestamp convention")
    label = times[doc["timestamp_basis"]]
    review_day = reviewed.astimezone(NEW_YORK).date()
    expected = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        schedule = calendar.year(symbol, day, as_of=review_day)
        if schedule.reviewed_on > review_day:
            raise ValueError("calendar review not available at audit cutoff")
        close = calendar.close(symbol, day, as_of=review_day)
        if close is not None:
            if close > received:
                raise ValueError("original response predates scheduled session close")
            expected.append(day)
    if not expected or len(expected) > 600:
        raise ValueError("no covered closed sessions")
    evidence = doc["sessions"]
    if not isinstance(evidence, dict) or set(evidence) != {d.isoformat() for d in expected}:
        raise ValueError("missing or extra per-session finality evidence")
    final = {}
    for day, item in evidence.items():
        if not isinstance(item, dict) or set(item) != {
            "finality_ref",
            "raw_close",
            "adjusted_close",
            "calendar_version",
        }:
            raise ValueError("invalid per-session evidence")
        final[day] = _reference(item["finality_ref"])
        if item["calendar_version"] != calendar.year(symbol, _day(day), as_of=review_day).version:
            raise ValueError("calendar version mismatch")
        for key in ("raw_close", "adjusted_close"):
            if not isinstance(item[key], str) or Decimal(decimal_string(item[key])) <= 0:
                raise ValueError("invalid reviewed close")

    payload = _raw_json(raw)
    result = payload["chart"]["result"][0]
    stamps = result["timestamp"]
    quote = result["indicators"]["quote"][0]
    adjclose = result["indicators"]["adjclose"][0]["adjclose"]
    if not isinstance(stamps, list) or len(stamps) != len(expected):
        raise ValueError("incomplete original chart session set")
    raw_rows = []
    for day, stamp, adj, *fields in zip(
        expected,
        stamps,
        adjclose,
        *(quote[k] for k in ("open", "high", "low", "close", "volume")),
        strict=True,
    ):
        if type(stamp) is not int or stamp != int(
            datetime.combine(day, label, NEW_YORK).timestamp()
        ):
            raise ValueError("unexpected original chart session timestamp")
        o, h, low, c, v = map(_number, fields)
        a = _number(adj)
        if not (
            0 < low <= o <= h and low <= c <= h and a > 0 and v >= 0 and v == v.to_integral_value()
        ):
            raise ValueError("invalid original OHLCV")
        item = evidence[day.isoformat()]
        if c != Decimal(item["raw_close"]) or a != Decimal(item["adjusted_close"]):
            raise ValueError("original closes disagree with reviewed adjustment evidence")
        factor = a / c
        raw_rows.append((o * factor, h * factor, low * factor, a, v))

    # Reuse production transforms, not an alternative Yahoo parser. This
    # transient object is scoped to the audited exact response; no grant or
    # reusable operational HTTP contract is emitted or persisted.
    contract = ApprovedHTTP(doc["rights_evidence_ref"], reviewed, generation, {symbol: final})
    rows = chart_rows(payload, symbol, start, end, contract)
    if len(rows) != len(expected):
        raise ValueError("normalizer dropped original session")
    for row, values in zip(rows, raw_rows, strict=True):
        if any(
            Decimal(row[key]) != value
            for key, value in zip(("open", "high", "low", "close", "volume"), values, strict=True)
        ):
            raise ValueError("normalized adjustment mismatch")
    candidates = history_candidates(symbol, rows, received, calendar=calendar)
    if len(candidates) != len(expected) or any(
        c.source_event_at is not None
        or c.received_at != received
        or c.available_at != received
        or c.metadata.get("historical_backfill_valid") is not False
        for c in candidates
    ):
        raise ValueError("normalized receipt/finality mismatch")
    # Independent review is later than or equal to receipt. Model this
    # conservative evidence availability only in memory, never a ledger write.
    qualified = [replace(c, available_at=reviewed) for c in candidates]
    before = confirmed_cache(
        qualified, symbol, reviewed - timedelta(microseconds=1), calendar, generation
    )
    after = confirmed_cache(qualified, symbol, reviewed, calendar, generation)
    if before or sorted(after) != expected:
        raise ValueError("evidence PIT/cache mismatch")
    snapshot = feature_snapshot(expected, after, reviewed)
    if snapshot is None:
        raise ValueError("missing evidence feature snapshot")
    valid_features = sorted(
        k for k, v in snapshot.metadata["features"].items() if v["quality"] == "valid"
    )
    return {
        "symbol": symbol,
        "raw_sha256": doc["raw_sha256"],
        "manifest_sha256": manifest_sha256,
        "sessions": len(expected),
        "first_session": expected[0].isoformat(),
        "last_session": expected[-1].isoformat(),
        "received_at": received.isoformat(),
        "reviewed_at": reviewed.isoformat(),
        "audit_cutoff": cutoff.isoformat(),
        "available_before_review": len(before),
        "available_at_review": len(after),
        "valid_feature_names_for_supplied_interval": valid_features,
        "complete_supplied_interval": True,
        "source_authenticity_verified": False,
        "current_rights_verified": False,
        "actual_provider_finality_independently_verified": False,
        "historical_backfill_valid": False,
        "promotion_authorized": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chart-file", type=Path, required=True)
    parser.add_argument("--evidence-file", type=Path, required=True)
    parser.add_argument("--evidence-sha256", required=True)
    parser.add_argument("--cutoff", required=True)
    args = parser.parse_args()
    try:
        cutoff = utc_datetime(datetime.fromisoformat(args.cutoff))
        with args.chart_file.open("rb") as f:
            raw = f.read(MAX_BODY + 1)
        with args.evidence_file.open("rb") as f:
            manifest = f.read(MAX_MANIFEST + 1)
        calendar = load_calendar(as_of=cutoff.astimezone(NEW_YORK).date())
        report = qualify(raw, manifest, args.evidence_sha256, calendar, cutoff)
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, DecimalException):
        raise SystemExit("equity evidence audit refused: missing or inconsistent proof") from None
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()

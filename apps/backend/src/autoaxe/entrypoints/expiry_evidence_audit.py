"""Pinned preflight of explicitly selected, independently reviewed expiry evidence.

Offline by default; optional --compare-ledger uses an explicit read-only DSN.
No source fetch, review creation, permission assertion or ledger mutation.
Exit 0: complete preflight (and ledger match if requested); 3: incomplete;
1: invalid evidence, authority unavailable or ledger mismatch.
Argument errors use argparse's exit 2.
"""

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Literal

import psycopg
from pydantic import Field

from autoaxe.adapters.contracts import Contract, UtcTime
from autoaxe.adapters.expiry_api import ReviewedExpiryView
from autoaxe.domain.canonical import strict_json
from autoaxe.domain.expiry_cross_document import audit_contract_evidence
from autoaxe.domain.expiry_dte import ProductSessionCalendar
from autoaxe.domain.expiry_evidence import ExpiryClaim, Family, ReviewedExpiry, Source
from autoaxe.infrastructure.expiry_session_store import query_calendar
from autoaxe.infrastructure.expiry_store import query_expiry

MAX_BYTES = 256_000


class ReviewedCalendarInput(Contract):
    """Transport shape of the existing reviewed calendar domain object."""

    source_id: Source
    family: Family
    contract_ref: str = Field(min_length=1, max_length=256)
    permission_version: int = Field(strict=True, ge=1)
    coverage_start: date
    coverage_end: date
    sessions: tuple[date, ...] = Field(min_length=1, max_length=800)
    available_at: UtcTime
    evidence_ref: str = Field(min_length=1, max_length=2000)


class EvidenceBundle(Contract):
    version: Literal[1]
    as_of: UtcTime
    records: list[ReviewedExpiryView] = Field(min_length=1, max_length=32)
    calendar: ReviewedCalendarInput | None


def decode_bundle(
    raw: bytes, expected_sha256: str
) -> tuple[EvidenceBundle, list[ReviewedExpiry], ProductSessionCalendar | None]:
    if (
        not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
        or not 1 <= len(raw) <= MAX_BYTES
        or hashlib.sha256(raw).hexdigest() != expected_sha256
    ):
        raise ValueError("bundle hash or size mismatch")
    # Reject duplicate keys/nonfinite JSON before using strict JSON-mode
    # schema validation (no numeric timestamp or string-to-int coercion).
    data = strict_json(raw.decode("utf-8"))
    if not isinstance(data, dict) or type(data.get("version")) is not int:
        raise ValueError("invalid bundle version")
    bundle = EvidenceBundle.model_validate_json(raw, strict=True)
    records = []
    for record in bundle.records:
        if record.model_fields_set - {
            "claim",
            "revision",
            "first_seen_at",
            "available_at",
            "permission_version",
        }:
            raise ValueError("unexpected derived view fields")
        records.append(
            ReviewedExpiry(
                ExpiryClaim(**record.claim.model_dump()),
                record.revision,
                record.first_seen_at,
                record.available_at,
                record.permission_version,
            )
        )
    calendar = (
        ProductSessionCalendar(**bundle.calendar.model_dump())
        if bundle.calendar is not None
        else None
    )
    return bundle, records, calendar


def qualify(raw: bytes, expected_sha256: str) -> dict[str, object]:
    bundle, records, calendar = decode_bundle(raw, expected_sha256)
    result = audit_contract_evidence(records, calendar, bundle.as_of)
    return {
        "bundle_sha256": expected_sha256,
        "audit_cutoff": bundle.as_of.isoformat(),
        **asdict(result),
    }


def compare_ledger(raw: bytes, expected_sha256: str, dsn: str) -> None:
    """Check exact reviewed records at the pinned cutoff AND current ledger head.

    Explicit local operator/private-use read only. This does not establish
    provider rights or confer a source grant or reviewer identity.
    """
    bundle, records, calendar = decode_bundle(raw, expected_sha256)
    if not audit_contract_evidence(records, calendar, bundle.as_of).consistent_and_complete:
        raise ValueError("incomplete bundle")
    claim = records[0].claim
    assert claim.contract_ref is not None and calendar is not None
    expected = {record.claim.evidence_key: record for record in records}
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '3s'")
        clock = conn.execute("SELECT transaction_timestamp()").fetchone()
        if clock is None or bundle.as_of > clock[0]:
            raise ValueError("invalid ledger cutoff")
        for cutoff in (bundle.as_of, clock[0]):
            visible = query_expiry(
                conn, candidate_date=claim.candidate_date, cutoff=cutoff, private_use=True
            )
            selected = {
                record.claim.evidence_key: record
                for record in visible
                if (record.claim.source_id, record.claim.family, record.claim.contract_ref)
                == (claim.source_id, claim.family, claim.contract_ref)
            }
            actual_calendar = query_calendar(
                conn,
                source_id=claim.source_id,
                family=claim.family,
                contract_ref=claim.contract_ref,
                cutoff=cutoff,
                private_use=True,
            )
            if selected != expected or actual_calendar != calendar:
                raise ValueError("reviewed ledger differs from pinned bundle")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-file", type=Path, required=True)
    parser.add_argument("--evidence-sha256", required=True)
    parser.add_argument("--compare-ledger", action="store_true")
    args = parser.parse_args()
    try:
        with args.evidence_file.open("rb") as f:
            raw = f.read(MAX_BYTES + 1)
        report = qualify(raw, args.evidence_sha256)
        if args.compare_ledger:
            report["ledger_match"] = False
            if report["consistent_and_complete"]:
                dsn = os.environ.get("AUTOAXE_MARKET_READ_DSN")
                if not dsn:
                    raise ValueError("read-only ledger authority required")
                compare_ledger(raw, args.evidence_sha256, dsn)
                report["ledger_match"] = True
    except (OSError, ValueError, TypeError, OverflowError, RecursionError, psycopg.Error):
        print(
            "expiry evidence audit refused: invalid or inconsistent pinned bundle",
            file=sys.stderr,
            flush=True,
        )
        raise SystemExit(1) from None
    print(json.dumps(report, sort_keys=True), flush=True)
    if not report["consistent_and_complete"]:
        raise SystemExit(3)


if __name__ == "__main__":
    main()

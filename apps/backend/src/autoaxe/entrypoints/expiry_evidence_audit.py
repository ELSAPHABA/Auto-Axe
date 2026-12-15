"""Offline preflight of explicitly selected, independently reviewed expiry evidence.

No source fetch, ledger access, review creation or permission assertion.
Exit 0: complete consistency preflight; 3: incomplete; 1: invalid evidence.
Argument errors use argparse's exit 2.
"""

import argparse
import hashlib
import json
import re
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import Field

from autoaxe.adapters.contracts import Contract, UtcTime
from autoaxe.adapters.expiry_api import ReviewedExpiryView
from autoaxe.domain.canonical import strict_json
from autoaxe.domain.expiry_cross_document import audit_contract_evidence
from autoaxe.domain.expiry_dte import ProductSessionCalendar
from autoaxe.domain.expiry_evidence import ExpiryClaim, Family, ReviewedExpiry, Source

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


def qualify(raw: bytes, expected_sha256: str) -> dict[str, object]:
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
    result = audit_contract_evidence(records, calendar, bundle.as_of)
    return {
        "bundle_sha256": expected_sha256,
        "audit_cutoff": bundle.as_of.isoformat(),
        **asdict(result),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-file", type=Path, required=True)
    parser.add_argument("--evidence-sha256", required=True)
    args = parser.parse_args()
    try:
        with args.evidence_file.open("rb") as f:
            raw = f.read(MAX_BYTES + 1)
        report = qualify(raw, args.evidence_sha256)
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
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

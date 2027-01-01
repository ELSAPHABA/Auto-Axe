"""Explicit local immutable admission of actual S89/S76 synthetic aggregate results.

Trusted ordinary local roots and a non-hostile operator are required. Approval
is a local assertion with retained checksums, not a signature or authentication.
"""

import re
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Any

from psycopg import Connection

from autoaxe.application.synthetic_split_exit_report import export_completed_split_exit_report
from autoaxe.domain.synthetic_replay_report import (
    _canonical,
    _count,
    _decode_canonical,
    _fields,
    _pin,
)
from autoaxe.domain.synthetic_split_exit_report import (
    MAX_REPORT_BYTES,
    SplitExitJobRef,
    _owner_sha256,
    validate_completed_split_exit_report,
)
from autoaxe.domain.weekly_realized_returns import WeekCoverage
from autoaxe.entrypoints.friday_research_report_cli import _trusted_root
from autoaxe.infrastructure.friday_research_registry import _publish, _registry_bytes

MAX_APPROVAL_BYTES = 4096
_SCHEMA = "synthetic-split-exit-job-report-approval-v1"
_SCOPE = "synthetic-development"


def _owner_key(owner: str, report_id: str) -> str:
    if type(report_id) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", report_id):
        raise ValueError("invalid split-exit report ID")
    return _owner_sha256(owner)


def _marker(owner: str, report_id: str, report_pin: str, size: int) -> bytes:
    return _canonical(
        {
            "schema": _SCHEMA,
            "scope": _SCOPE,
            "owner_sha256": owner,
            "report_id": report_id,
            "report_sha256": report_pin,
            "report_bytes": size,
        }
    )


def approve_completed_split_exit_report(
    conn: Connection[Any],
    *,
    registry_root: Path,
    owner_subject_ref: str,
    report_id: str,
    report_sha256: str,
    jobs: tuple[SplitExitJobRef, ...],
    start_at: datetime,
    opening_balance: Decimal,
    coverage: tuple[WeekCoverage, ...],
    weekly_risk_free: Decimal,
    periods_per_year: int,
    approved: bool = False,
) -> str:
    """Re-export actual committed jobs, compare the external pin, then explicitly approve."""
    if approved is not True:
        raise ValueError("explicit synthetic split-exit approval required")
    owner = _owner_key(owner_subject_ref, report_id)
    report_pin = _pin(report_sha256)
    _trusted_root(registry_root)
    rebuilt = export_completed_split_exit_report(
        conn,
        owner=owner_subject_ref,
        jobs=jobs,
        start_at=start_at,
        opening_balance=opening_balance,
        coverage=coverage,
        weekly_risk_free=weekly_risk_free,
        periods_per_year=periods_per_year,
    )
    if rebuilt.sha256 != report_pin:
        raise ValueError("recomputed split-exit report differs from external pin")
    body = rebuilt.canonical_json
    validate_completed_split_exit_report(body, report_pin, owner=owner_subject_ref)
    marker_path = registry_root / f"split-exit-job-report-approved-{owner}-{report_id}.json"
    asset_path = registry_root / f"split-exit-job-report-aggregate-{report_pin}.json"
    receipt = _marker(owner, report_id, report_pin, len(body))
    approval_pin = sha256(receipt).hexdigest()
    try:
        existing = _registry_bytes(marker_path, MAX_APPROVAL_BYTES)
    except FileNotFoundError:
        pass
    else:
        if existing != receipt or _registry_bytes(asset_path, len(body)) != body:
            raise ValueError("existing split-exit report approval differs")
        return approval_pin
    _publish(asset_path, body)
    _publish(marker_path, receipt)
    return approval_pin


def read_approved_completed_split_exit_report(
    *,
    registry_root: Path,
    owner_subject_ref: str,
    report_id: str,
    report_sha256: str,
    approval_sha256: str,
) -> bytes:
    """Verify both retained pins and locally disclosed artifact, with no raw database fallback."""
    owner = _owner_key(owner_subject_ref, report_id)
    report_pin = _pin(report_sha256)
    approval_pin = _pin(approval_sha256)
    _trusted_root(registry_root)
    receipt = _registry_bytes(
        registry_root / f"split-exit-job-report-approved-{owner}-{report_id}.json",
        MAX_APPROVAL_BYTES,
    )
    if sha256(receipt).hexdigest() != approval_pin:
        raise ValueError("split-exit approval pin differs")
    fields = _fields(
        _decode_canonical(receipt, MAX_APPROVAL_BYTES),
        "schema scope owner_sha256 report_id report_sha256 report_bytes",
    )
    size = _count(fields["report_bytes"], 1, MAX_REPORT_BYTES)
    if receipt != _marker(owner, report_id, report_pin, size):
        raise ValueError("invalid split-exit report approval binding")
    body = _registry_bytes(
        registry_root / f"split-exit-job-report-aggregate-{report_pin}.json", size
    )
    if len(body) != size:
        raise ValueError("split-exit approved report size differs")
    validate_completed_split_exit_report(body, report_pin, owner=owner_subject_ref)
    return body

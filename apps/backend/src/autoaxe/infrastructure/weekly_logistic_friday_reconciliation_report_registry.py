"""Explicit local immutable approval for an actual selected S98 report.

Pin identity and detached semantic checks are not authentication or proof of
the omitted source facts. Approval independently rebuilds from raw inputs.
"""

from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from typing import Literal

from autoaxe.application.approved_weekly_logistic_friday_reconciliation_report import (
    MAX_REPORT_BYTES,
    WeeklyLogisticFridayReconciliationReport,
    build_approved_weekly_logistic_friday_reconciliation_report,
    validate_weekly_logistic_friday_reconciliation_report,
)
from autoaxe.application.approved_weekly_logistic_friday_snapshot import (
    ApprovedWeeklyLogisticIssueRef,
)
from autoaxe.domain.synthetic_replay_report import (
    _canonical,
    _count,
    _decode_canonical,
    _fields,
    _pin,
)
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.entrypoints.friday_research_report_cli import _trusted_root
from autoaxe.infrastructure.friday_research_registry import _publish, _registry_bytes
from autoaxe.infrastructure.synthetic_replay_report_registry import _owner_key

MAX_APPROVAL_BYTES = 4096
_SCHEMA = "weekly-logistic-friday-reconciliation-report-approval-v1"
_SCOPE = "synthetic-development"
_MODE = "RESEARCH_EOD"
_PREFIX = "weekly-logistic-friday-reconciliation-report-"


def _marker(owner: str, report_id: str, pin: str, size: int) -> bytes:
    return _canonical(
        {
            "schema": _SCHEMA,
            "scope": _SCOPE,
            "mode": _MODE,
            "external_order_allowed": False,
            "owner_sha256": owner,
            "report_id": report_id,
            "report_sha256": pin,
            "report_bytes": size,
        }
    )


def approve_weekly_logistic_friday_reconciliation_report(
    *,
    registry_root: Path,
    owner_subject_ref: str,
    report_id: str,
    report_sha256: str,
    issues: tuple[ApprovedWeeklyLogisticIssueRef, ...],
    issued_as_of: datetime,
    series_id: str,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    issue_rows: tuple[PriceFix, ...],
    anchor: WeeklyAnchor,
    score_at: datetime,
    outcome_rows: tuple[PriceFix, ...],
    approved: bool = False,
    mode: Literal["RESEARCH_EOD"] = "RESEARCH_EOD",
) -> str:
    """Approve a separately pinned, independently raw-rebuilt selected result."""
    if approved is not True:
        raise ValueError("explicit synthetic Friday reconciliation report approval required")
    owner = _owner_key(owner_subject_ref, report_id)
    pin = _pin(report_sha256)
    _trusted_root(registry_root)
    rebuilt = build_approved_weekly_logistic_friday_reconciliation_report(
        registry_root=registry_root,
        owner_subject_ref=owner_subject_ref,
        issues=issues,
        issued_as_of=issued_as_of,
        series_id=series_id,
        plan=plan,
        anchors=anchors,
        issue_rows=issue_rows,
        anchor=anchor,
        score_at=score_at,
        outcome_rows=outcome_rows,
        mode=mode,
    )
    if not compare_digest(rebuilt.sha256, pin):
        raise ValueError(
            "recomputed synthetic Friday reconciliation report differs from external pin"
        )
    body = rebuilt.payload
    receipt = _marker(owner, report_id, pin, len(body))
    approval_pin = sha256(receipt).hexdigest()
    marker = registry_root / f"{_PREFIX}approved-{owner}-{report_id}.json"
    asset = registry_root / f"{_PREFIX}{pin}.json"
    try:
        existing = _registry_bytes(marker, MAX_APPROVAL_BYTES)
    except FileNotFoundError:
        pass
    else:
        if existing != receipt or _registry_bytes(asset, len(body)) != body:
            raise ValueError("existing synthetic Friday reconciliation approval differs")
        return approval_pin
    _publish(asset, body)
    _publish(marker, receipt)
    return approval_pin


def read_approved_weekly_logistic_friday_reconciliation_report(
    *,
    registry_root: Path,
    owner_subject_ref: str,
    report_id: str,
    report_sha256: str,
    approval_sha256: str,
) -> WeeklyLogisticFridayReconciliationReport:
    """Check exact retained approval and report, with no original-source fallback."""
    owner = _owner_key(owner_subject_ref, report_id)
    pin, approval_pin = _pin(report_sha256), _pin(approval_sha256)
    _trusted_root(registry_root)
    receipt = _registry_bytes(
        registry_root / f"{_PREFIX}approved-{owner}-{report_id}.json", MAX_APPROVAL_BYTES
    )
    if not compare_digest(sha256(receipt).hexdigest(), approval_pin):
        raise ValueError("synthetic Friday report approval differs from external pin")
    fields = _fields(
        _decode_canonical(receipt, MAX_APPROVAL_BYTES),
        "schema scope mode external_order_allowed owner_sha256 report_id report_sha256 "
        "report_bytes",
    )
    size = _count(fields["report_bytes"], 1, MAX_REPORT_BYTES)
    if receipt != _marker(owner, report_id, pin, size):
        raise ValueError("synthetic Friday report approval binding differs")
    body = _registry_bytes(registry_root / f"{_PREFIX}{pin}.json", size)
    if len(body) != size:
        raise ValueError("approved synthetic Friday report size differs")
    validate_weekly_logistic_friday_reconciliation_report(
        body, pin, owner_subject_ref=owner_subject_ref
    )
    return WeeklyLogisticFridayReconciliationReport(body, pin)

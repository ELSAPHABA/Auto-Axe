"""Explicit immutable local approval for an actual S94 evaluation report.

The report and approval checksums identify retained bytes, not authenticated
source truth. Evaluation approval is separate from issuance approval.
"""

import json
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from typing import Literal

from autoaxe.application.approved_weekly_logistic_evaluation_report import (
    MAX_REPORT_BYTES,
    WeeklyLogisticEvaluationReport,
    build_approved_weekly_logistic_evaluation_report,
    validate_weekly_logistic_evaluation_report,
)
from autoaxe.domain.synthetic_replay_report import _canonical, _count, _fields, _pin
from autoaxe.domain.weekly_daily_issue_artifact import _json_int, _not_number, _unique
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_research import PriceFix, Target
from autoaxe.entrypoints.friday_research_report_cli import _trusted_root
from autoaxe.infrastructure.friday_research_registry import _publish, _registry_bytes
from autoaxe.infrastructure.synthetic_replay_report_registry import _owner_key

MAX_APPROVAL_BYTES = 4096
_SCHEMA = "weekly-logistic-evaluation-report-approval-v1"
_SCOPE = "synthetic-development"
_MODE = "RESEARCH_EOD"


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


def approve_weekly_logistic_evaluation_report(
    *,
    registry_root: Path,
    owner_subject_ref: str,
    report_id: str,
    report_sha256: str,
    issue_report_id: str,
    issue_sha256: str,
    issue_approval_sha256: str,
    issued_as_of: datetime,
    score_at: datetime,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    issue_rows: tuple[PriceFix, ...],
    outcome_rows: tuple[PriceFix, ...],
    approved: bool = False,
    mode: Literal["RESEARCH_EOD"] = "RESEARCH_EOD",
) -> str:
    """Explicitly approve only a pinned actual raw-rebuilt evaluation."""
    if approved is not True:
        raise ValueError("explicit synthetic logistic evaluation report approval required")
    owner = _owner_key(owner_subject_ref, report_id)
    pin = _pin(report_sha256)
    _trusted_root(registry_root)
    rebuilt = build_approved_weekly_logistic_evaluation_report(
        registry_root=registry_root,
        owner_subject_ref=owner_subject_ref,
        issue_report_id=issue_report_id,
        issue_sha256=issue_sha256,
        issue_approval_sha256=issue_approval_sha256,
        issued_as_of=issued_as_of,
        score_at=score_at,
        series_id=series_id,
        target=target,
        plan=plan,
        anchors=anchors,
        issue_rows=issue_rows,
        outcome_rows=outcome_rows,
        mode=mode,
    )
    if not compare_digest(rebuilt.sha256, pin):
        raise ValueError("recomputed logistic evaluation report differs from external pin")
    body = rebuilt.payload
    receipt = _marker(owner, report_id, pin, len(body))
    approval_pin = sha256(receipt).hexdigest()
    marker = registry_root / f"weekly-logistic-evaluation-report-approved-{owner}-{report_id}.json"
    asset = registry_root / f"weekly-logistic-evaluation-report-{pin}.json"
    try:
        existing = _registry_bytes(marker, MAX_APPROVAL_BYTES)
    except FileNotFoundError:
        pass
    else:
        if existing != receipt or _registry_bytes(asset, len(body)) != body:
            raise ValueError("existing logistic evaluation report approval differs")
        return approval_pin
    _publish(asset, body)
    _publish(marker, receipt)
    return approval_pin


def read_approved_weekly_logistic_evaluation_report(
    *,
    registry_root: Path,
    owner_subject_ref: str,
    report_id: str,
    report_sha256: str,
    approval_sha256: str,
) -> WeeklyLogisticEvaluationReport:
    """Verify retained pins and disclosed arithmetic without replay or fallback."""
    owner = _owner_key(owner_subject_ref, report_id)
    pin, approval_pin = _pin(report_sha256), _pin(approval_sha256)
    _trusted_root(registry_root)
    receipt = _registry_bytes(
        registry_root / f"weekly-logistic-evaluation-report-approved-{owner}-{report_id}.json",
        MAX_APPROVAL_BYTES,
    )
    if not compare_digest(sha256(receipt).hexdigest(), approval_pin):
        raise ValueError("logistic evaluation report approval differs from external pin")
    try:
        fields = _fields(
            json.loads(
                receipt.decode("utf-8"),
                parse_int=_json_int,
                parse_float=_not_number,
                parse_constant=_not_number,
                object_pairs_hook=_unique,
            ),
            "schema scope mode external_order_allowed owner_sha256 report_id report_sha256 "
            "report_bytes",
        )
    except RecursionError as exc:
        raise ValueError("invalid logistic evaluation report approval marker") from exc
    size = _count(fields["report_bytes"], 1, MAX_REPORT_BYTES)
    if receipt != _marker(owner, report_id, pin, size):
        raise ValueError("logistic evaluation report approval binding differs")
    body = _registry_bytes(registry_root / f"weekly-logistic-evaluation-report-{pin}.json", size)
    if len(body) != size:
        raise ValueError("approved logistic evaluation report size differs")
    validate_weekly_logistic_evaluation_report(body, pin, owner_subject_ref=owner_subject_ref)
    return WeeklyLogisticEvaluationReport(body, pin)

"""Immutable owner-approved synthetic RESEARCH_EOD issuance, without scoring.

The virtual issue cut fences the input prefix, not a real publication time.
Approval re-executes actual S83 from raw facts; local read verifies retained
identity, not source authenticity or a live/deployed model. No outcome tape,
prediction execution, model loading or network belongs to this registry.
"""

import json
from datetime import UTC, date, datetime
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from typing import Literal

from autoaxe.domain.synthetic_bar_admission import _utc
from autoaxe.domain.synthetic_replay_report import _canonical, _pin
from autoaxe.domain.types import utc_string
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_daily_issue_artifact import _count, _fields, _json_int, _not_number
from autoaxe.domain.weekly_dataset import MAX_DATASET_ANCHORS, MAX_DATASET_ROWS
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_issue_artifact import (
    MAX_ARTIFACT_BYTES,
    WeeklyLogisticIssueArtifact,
    _series,
    verify_weekly_logistic_issue_artifact,
)
from autoaxe.domain.weekly_research import PriceFix, Target
from autoaxe.entrypoints.friday_research_report_cli import _trusted_root
from autoaxe.infrastructure.friday_research_registry import _publish, _registry_bytes
from autoaxe.infrastructure.synthetic_replay_report_registry import _owner_key

MAX_APPROVAL_BYTES = 4096
_SCHEMA = "weekly-logistic-issue-approval-v1"
_SCOPE = "synthetic-development"
_MODE = "RESEARCH_EOD"


def _mode(mode: Literal["RESEARCH_EOD"]) -> None:
    if type(mode) is not str or mode != _MODE:
        raise ValueError("only synthetic RESEARCH_EOD issuance is supported")


def _prefix(
    series_id: str,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
    cut: datetime,
) -> tuple[DevelopmentPlan, tuple[WeeklyAnchor, ...], tuple[PriceFix, ...]]:
    # Bound the original raw tapes, not just the rows surviving the issue cut.
    if (
        type(anchors) is not tuple
        or len(anchors) > MAX_DATASET_ANCHORS
        or any(not isinstance(anchor, WeeklyAnchor) for anchor in anchors)
        or type(rows) is not tuple
        or len(rows) > MAX_DATASET_ROWS
        or any(not isinstance(row, PriceFix) for row in rows)
    ):
        raise ValueError("invalid bounded logistic issue input tapes")
    if (
        type(plan) is not DevelopmentPlan
        or type(plan.windows) is not tuple
        or len(plan.windows) != 1
        or type(plan.windows[0]) is not BaselineWindow
    ):
        raise ValueError("one fixed logistic development window required")
    fit = _utc(plan.windows[0].fit_at)
    end = _utc(plan.windows[0].validation_end)
    holdout = _utc(plan.holdout_start)
    frozen = DevelopmentPlan(holdout, (BaselineWindow(fit, end),))
    if not fit < cut < holdout:
        raise ValueError("synthetic issue cut must follow fit and precede holdout")

    admitted_anchors = []
    for anchor in anchors:
        at = _utc(anchor.cutoff)
        if at > cut:
            continue
        if type(anchor.friday) is not date:
            raise ValueError("native admitted logistic Friday required")
        admitted_anchors.append(WeeklyAnchor(anchor.friday, at))

    tape = []
    for row in rows:
        if row.series_id != series_id:
            continue
        available = _utc(row.available_at)
        if available > cut:
            continue
        ingested = _utc(row.ingested_at)
        if ingested > cut:
            continue
        # Never compare two repeated local DST wall clocks directly, either
        # in this outer cut or in the S83 earlier fit/Friday selections.
        event = _utc(row.event_at)
        if event > min(available, ingested):
            raise ValueError("logistic issue price known before event")
        if type(row) is not PriceFix or any(
            type(stamp) is not datetime or stamp.tzinfo is not UTC
            for stamp in (row.event_at, row.available_at, row.ingested_at)
        ):
            row = PriceFix(
                row.series_id,
                row.ref,
                row.revision,
                event,
                available,
                ingested,
                row.price,
                row.currency,
                row.adjustment,
                row.generation,
                row.final,
            )
        tape.append(row)
    return frozen, tuple(admitted_anchors), tuple(tape)


def _marker(owner: str, report_id: str, artifact_pin: str, size: int, cut: datetime) -> bytes:
    return _canonical(
        {
            "schema": _SCHEMA,
            "scope": _SCOPE,
            "mode": _MODE,
            "external_order_allowed": False,
            "owner_sha256": owner,
            "report_id": report_id,
            "artifact_sha256": artifact_pin,
            "artifact_bytes": size,
            "issued_as_of": utc_string(cut),
        }
    )


def approve_weekly_logistic_issue_artifact(
    *,
    registry_root: Path,
    owner_subject_ref: str,
    report_id: str,
    expected_payload: bytes,
    trusted_sha256: str,
    issued_as_of: datetime,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
    approved: bool = False,
    mode: Literal["RESEARCH_EOD"] = "RESEARCH_EOD",
) -> str:
    """Approve the exact independently pinned S83 issue prefix, not a selected model.

    Only facts visible at the declared virtual cut enter the existing S83
    validation; its stricter training-fit and individual Friday cutoffs
    remain unchanged. A later full-window artifact cannot be approved as an
    earlier issue. Even an all-withheld artifact can be archived.
    """
    if approved is not True:
        raise ValueError("explicit synthetic logistic issue approval required")
    _mode(mode)
    owner = _owner_key(owner_subject_ref, report_id)
    pin = _pin(trusted_sha256)
    if (
        type(expected_payload) is not bytes
        or not 1 <= len(expected_payload) <= MAX_ARTIFACT_BYTES
        or not compare_digest(sha256(expected_payload).hexdigest(), pin)
    ):
        raise ValueError("logistic issue bytes differ from external pin or byte limit")
    cut = _utc(issued_as_of)
    _series(series_id)
    if type(target) is not str or target not in ("MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"):
        raise ValueError("invalid synthetic logistic issue target")
    _trusted_root(registry_root)
    frozen, known_anchors, known_rows = _prefix(series_id, plan, anchors, rows, cut)
    rebuilt = verify_weekly_logistic_issue_artifact(
        expected_payload=expected_payload,
        trusted_sha256=pin,
        series_id=series_id,
        target=target,
        plan=frozen,
        anchors=known_anchors,
        rows=known_rows,
    )
    body = rebuilt.payload
    receipt = _marker(owner, report_id, pin, len(body), cut)
    approval_pin = sha256(receipt).hexdigest()
    marker = registry_root / f"weekly-logistic-issue-approved-{owner}-{report_id}.json"
    asset = registry_root / f"weekly-logistic-issue-artifact-{pin}.json"
    try:
        existing = _registry_bytes(marker, MAX_APPROVAL_BYTES)
    except FileNotFoundError:
        pass
    else:
        if existing != receipt or _registry_bytes(asset, len(body)) != body:
            raise ValueError("existing logistic issue approval differs")
        return approval_pin
    # Content first, immutable owner/ID binding last. No repair or GC.
    _publish(asset, body)
    _publish(marker, receipt)
    return approval_pin


def read_approved_weekly_logistic_issue_artifact(
    *,
    registry_root: Path,
    owner_subject_ref: str,
    report_id: str,
    trusted_sha256: str,
    approval_sha256: str,
    issued_as_of: datetime,
    mode: Literal["RESEARCH_EOD"] = "RESEARCH_EOD",
) -> WeeklyLogisticIssueArtifact:
    """Verify exact approval/cut/owner and retained bytes; do not load or score a model."""
    _mode(mode)
    owner = _owner_key(owner_subject_ref, report_id)
    pin, approval_pin = _pin(trusted_sha256), _pin(approval_sha256)
    cut = _utc(issued_as_of)
    _trusted_root(registry_root)
    receipt = _registry_bytes(
        registry_root / f"weekly-logistic-issue-approved-{owner}-{report_id}.json",
        MAX_APPROVAL_BYTES,
    )
    if not compare_digest(sha256(receipt).hexdigest(), approval_pin):
        raise ValueError("logistic issue approval differs from external pin")
    try:
        item = _fields(
            json.loads(
                receipt.decode("utf-8"),
                parse_int=_json_int,
                parse_float=_not_number,
                parse_constant=_not_number,
            ),
            "schema scope mode external_order_allowed owner_sha256 report_id artifact_sha256 "
            "artifact_bytes issued_as_of",
        )
    except RecursionError as exc:
        raise ValueError("invalid logistic issue approval marker") from exc
    size = _count(item["artifact_bytes"], 1, MAX_ARTIFACT_BYTES)
    if receipt != _marker(owner, report_id, pin, size, cut):
        raise ValueError("logistic issue approval binding differs")
    body = _registry_bytes(registry_root / f"weekly-logistic-issue-artifact-{pin}.json", size)
    if len(body) != size or not compare_digest(sha256(body).hexdigest(), pin):
        raise ValueError("approved logistic issue bytes differ")
    # Approval verified actual S83 bytes. Reading identifies those same bytes
    # against independent retained pins; it never parses estimator payloads.
    return WeeklyLogisticIssueArtifact(body, pin)

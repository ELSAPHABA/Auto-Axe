"""Explicit immutable local approval for a validated S69 aggregate envelope.

Trusted ordinary local roots and non-hostile writers are required. Approval is
an operator assertion, not an authenticated user action or proof of S69 execution.
"""

import re
from hashlib import sha256
from pathlib import Path

from autoaxe.domain.synthetic_replay_report import (
    MAX_REPORT_BYTES,
    _canonical,
    _count,
    _decode_canonical,
    _fields,
    _pin,
    validate_synthetic_replay_report,
)
from autoaxe.entrypoints.friday_research_report_cli import _trusted_root
from autoaxe.infrastructure.friday_research_registry import _publish, _registry_bytes

MAX_APPROVAL_BYTES = 4096
_SCHEMA = "synthetic-replay-report-approval-v1"
_SCOPE = "synthetic-development"


def _owner_key(owner: str, report_id: str) -> str:
    if type(owner) is not str or not re.fullmatch(r"[!-~]{1,255}", owner):
        raise ValueError("invalid synthetic replay owner")
    if type(report_id) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", report_id):
        raise ValueError("invalid synthetic replay report ID")
    return sha256(owner.encode("ascii")).hexdigest()


def _marker(owner: str, report_id: str, report_pin: str, envelope_pin: str, size: int) -> bytes:
    return _canonical(
        {
            "schema": _SCHEMA,
            "scope": _SCOPE,
            "owner_sha256": owner,
            "report_id": report_id,
            "report_sha256": report_pin,
            "envelope_sha256": envelope_pin,
            "report_bytes": size,
        }
    )


def approve_synthetic_replay_report(
    *,
    body: bytes,
    registry_root: Path,
    owner_subject_ref: str,
    report_id: str,
    report_sha256: str,
    approved: bool = False,
) -> str:
    """Bind exact report bytes to an owner/ID only after explicit local operator approval."""
    if approved is not True:
        raise ValueError("explicit synthetic replay approval required")
    owner = _owner_key(owner_subject_ref, report_id)
    report_pin = _pin(report_sha256)
    validate_synthetic_replay_report(body, report_pin)
    _trusted_root(registry_root)
    envelope_pin = sha256(body).hexdigest()
    marker_path = registry_root / f"synthetic-replay-approved-{owner}-{report_id}.json"
    asset_path = registry_root / f"synthetic-replay-aggregate-{envelope_pin}.json"
    receipt = _marker(owner, report_id, report_pin, envelope_pin, len(body))
    approval_pin = sha256(receipt).hexdigest()
    try:
        existing = _registry_bytes(marker_path, MAX_APPROVAL_BYTES)
    except FileNotFoundError:
        pass
    else:
        # Never repair or replace a missing/corrupt asset behind a committed marker.
        if existing != receipt or _registry_bytes(asset_path, len(body)) != body:
            raise ValueError("synthetic replay approval already differs")
        return approval_pin
    # Publish content first, binding last. An unsuccessful conflicting import
    # may leave an unbound content object; there is no index, repair, or GC.
    _publish(asset_path, body)
    _publish(marker_path, receipt)
    return approval_pin


def read_approved_synthetic_replay_report(
    *,
    registry_root: Path,
    owner_subject_ref: str,
    report_id: str,
    report_sha256: str,
    approval_sha256: str,
) -> bytes:
    """Read a previously retained approval AND report pin, without original inputs."""
    owner = _owner_key(owner_subject_ref, report_id)
    report_pin = _pin(report_sha256)
    approval_pin = _pin(approval_sha256)
    _trusted_root(registry_root)
    receipt = _registry_bytes(
        registry_root / f"synthetic-replay-approved-{owner}-{report_id}.json", MAX_APPROVAL_BYTES
    )
    if sha256(receipt).hexdigest() != approval_pin:
        raise ValueError("synthetic replay approval pin differs")
    fields = _fields(
        _decode_canonical(receipt, MAX_APPROVAL_BYTES),
        "schema scope owner_sha256 report_id report_sha256 envelope_sha256 report_bytes",
    )
    envelope_pin = _pin(fields["envelope_sha256"])
    size = _count(fields["report_bytes"], 1, MAX_REPORT_BYTES)
    if receipt != _marker(owner, report_id, report_pin, envelope_pin, size):
        raise ValueError("invalid synthetic replay approval binding")
    body = _registry_bytes(registry_root / f"synthetic-replay-aggregate-{envelope_pin}.json", size)
    if len(body) != size or sha256(body).hexdigest() != envelope_pin:
        raise ValueError("synthetic replay envelope differs from approval")
    validate_synthetic_replay_report(body, report_pin)
    return body

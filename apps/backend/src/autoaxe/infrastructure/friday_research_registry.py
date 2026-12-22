"""Immutable local admission of an operator-selected synthetic Friday research report.

Only a replay of actual pinned S62 inputs may create a binding. A returned approval
checksum identifies its exact receipt; a pin supplied alongside untrusted files is
not an approval, signature or access grant. Trusted local roots and non-hostile
writers are required. No index, repair, GC, or power-loss durability guarantee.
"""

import json
import os
import re
import stat
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from autoaxe.domain.weekly_daily_issue_artifact import _count, _fields, _json_int, _not_number
from autoaxe.domain.weekly_dataset import _json
from autoaxe.entrypoints.friday_research_report_cli import (
    _pin,
    _reparse,
    _trusted_root,
    build_friday_research_report,
)

MAX_REPORT_BYTES = 1024 * 1024
MAX_APPROVAL_BYTES = 4096
_SCHEMA = "friday-report-approval-v1"
_SCOPE = "synthetic-development"


def _owner_key(owner: str, report_id: str) -> str:
    if type(owner) is not str or not re.fullmatch(r"[!-~]{1,255}", owner):
        raise ValueError("a bounded opaque owner subject is required")
    if (
        type(report_id) is not str
        or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", report_id)
        or report_id == "friday-demo-v1"
    ):
        raise ValueError("invalid or reserved report ID")
    return sha256(owner.encode("ascii")).hexdigest()


def _marker(owner_key: str, report_id: str, source: str, report: str, size: int) -> bytes:
    return _json(
        {
            "schema": _SCHEMA,
            "scope": _SCOPE,
            "owner_sha256": owner_key,
            "report_id": report_id,
            "manifest_sha256": source,
            "report_sha256": report,
            "report_bytes": size,
        }
    )


def _registry_bytes(path: Path, limit: int) -> bytes:
    # A newly linked invariant object may still have its publisher's temporary
    # hardlink. Unlike external S62 input files, the registry admits such links.
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or _reparse(info) or not 0 < info.st_size <= limit:
        raise ValueError("expected a bounded ordinary registry file")
    with path.open("rb") as stream:
        data = stream.read(info.st_size + 1)
    if len(data) != info.st_size:
        raise ValueError("registry file changed during read")
    return data


def _publish(path: Path, data: bytes) -> None:
    own: Path | None = None
    try:
        with NamedTemporaryFile(
            dir=path.parent, prefix=".friday-approval-", delete=False
        ) as stream:
            own = Path(stream.name)
            if stream.write(data) != len(data):
                raise OSError("incomplete registry staging write")
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(own, path)
        except FileExistsError:
            if _registry_bytes(path, len(data)) != data:
                raise ValueError("registry object already bound to different bytes") from None
    finally:
        if own is not None:
            own.unlink()


def approve_friday_research_report(
    *,
    source_root: Path,
    registry_root: Path,
    owner_subject_ref: str,
    report_id: str,
    manifest_sha256: str,
    approved: bool = False,
) -> str:
    """Replay S62, publish aggregate first and immutable owner/ID binding last."""
    if approved is not True:
        raise ValueError("explicit operator approval is required")
    owner = _owner_key(owner_subject_ref, report_id)
    source = _pin(manifest_sha256)
    _trusted_root(source_root)
    _trusted_root(registry_root)
    if source_root.samefile(registry_root):
        raise ValueError("source and registry must be distinct directories")
    body = build_friday_research_report(root=source_root, manifest_sha256=source)
    if type(body) is not bytes or not 0 < len(body) <= MAX_REPORT_BYTES:
        raise ValueError("generated aggregate exceeds the registry limit")
    content = sha256(body).hexdigest()
    receipt = _marker(owner, report_id, source, content, len(body))
    pin = sha256(receipt).hexdigest()
    marker = registry_root / f"friday-approved-{owner}-{report_id}.json"
    asset = registry_root / f"friday-aggregate-{content}.json"
    try:
        existing = _registry_bytes(marker, MAX_APPROVAL_BYTES)
    except FileNotFoundError:
        pass
    else:
        # Do not recreate a missing/corrupt object behind an existing commitment.
        if existing != receipt or _registry_bytes(asset, len(body)) != body:
            raise ValueError("existing report binding differs")
        return pin
    _publish(asset, body)
    _publish(marker, receipt)
    return pin


def read_approved_friday_research_report(
    *, registry_root: Path, owner_subject_ref: str, report_id: str, approval_sha256: str
) -> bytes:
    """Verify a previous approval pin, owner binding and report bytes without source access."""
    owner = _owner_key(owner_subject_ref, report_id)
    pin = _pin(approval_sha256)
    _trusted_root(registry_root)
    receipt = _registry_bytes(
        registry_root / f"friday-approved-{owner}-{report_id}.json", MAX_APPROVAL_BYTES
    )
    if sha256(receipt).hexdigest() != pin:
        raise ValueError("approval receipt differs from the external pin")
    try:
        fields = _fields(
            json.loads(
                receipt.decode("utf-8"),
                parse_int=_json_int,
                parse_float=_not_number,
                parse_constant=_not_number,
            ),
            "schema scope owner_sha256 report_id manifest_sha256 report_sha256 report_bytes",
        )
    except RecursionError as exc:
        raise ValueError("invalid approval receipt") from exc
    source = _pin(fields["manifest_sha256"])
    content = _pin(fields["report_sha256"])
    size = _count(fields["report_bytes"], 1, MAX_REPORT_BYTES)
    # Rebuild from the *caller's* owner and ID. Literal equality also rejects
    # duplicate keys/noncanonical JSON, unexpected policy, and cross-owner swaps.
    if receipt != _marker(owner, report_id, source, content, size):
        raise ValueError("invalid approval receipt or context")
    body = _registry_bytes(registry_root / f"friday-aggregate-{content}.json", size)
    if len(body) != size or sha256(body).hexdigest() != content:
        raise ValueError("pinned aggregate bytes differ")
    return body

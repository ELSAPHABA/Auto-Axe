"""Local file storage for small, offline weekly research manifests."""

import os
import re
import stat
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from autoaxe.domain.weekly_manifest import WeeklyManifest

MAX_WEEKLY_MANIFEST_BYTES = 64 * 1024


def _artifact_path(root: Path, trusted_sha256: str) -> Path:
    if re.fullmatch(r"[0-9a-f]{64}", trusted_sha256) is None:
        raise ValueError("invalid weekly manifest checksum")
    return root / f"{trusted_sha256}.json"


def _validate_bytes(payload: bytes, trusted_sha256: str) -> None:
    if not 0 < len(payload) <= MAX_WEEKLY_MANIFEST_BYTES:
        raise ValueError("weekly manifest size out of bounds")
    if sha256(payload).hexdigest() != trusted_sha256:
        raise ValueError("weekly manifest checksum mismatch")


def read_weekly_manifest(root: Path, trusted_sha256: str) -> WeeklyManifest:
    """Read exact bytes from a trusted directory; use domain replay to validate semantics."""
    path = _artifact_path(root, trusted_sha256)
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("weekly manifest must be a regular file")
    with path.open("rb") as stream:
        payload = stream.read(MAX_WEEKLY_MANIFEST_BYTES + 1)
    _validate_bytes(payload, trusted_sha256)
    return WeeklyManifest(payload.decode("utf-8"), trusted_sha256)


def write_weekly_manifest(root: Path, manifest: WeeklyManifest) -> Path:
    """Publish immutable bytes in an existing trusted local directory with hard links."""
    path = _artifact_path(root, manifest.sha256)
    if len(manifest.canonical_json) > MAX_WEEKLY_MANIFEST_BYTES:
        raise ValueError("weekly manifest size out of bounds")
    payload = manifest.canonical_json.encode("utf-8")
    _validate_bytes(payload, manifest.sha256)
    staging: Path | None = None
    try:
        with NamedTemporaryFile(dir=root, prefix=".weekly-", suffix=".tmp", delete=False) as stream:
            staging = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(staging, path)
        except FileExistsError as error:
            if read_weekly_manifest(root, manifest.sha256) != manifest:
                raise ValueError("existing weekly manifest differs") from error
        return path
    finally:
        if staging is not None:
            staging.unlink()

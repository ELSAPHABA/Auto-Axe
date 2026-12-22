"""Trusted local storage for the separate synthetic weekly feature and label tables.

The pinned manifest is published last. A checksum binds bytes, not an authorized source;
use weekly_dataset.verify_weekly_dataset_staging with raw facts for semantic replay.
"""

import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from autoaxe.domain.types import utc_string
from autoaxe.domain.weekly_dataset import (
    MAX_DATASET_ANCHORS,
    MAX_TABLE_BYTES,
    SCHEMA_VERSION,
    WeeklyDatasetStaging,
)
from autoaxe.domain.weekly_manifest import POLICY_VERSION
from autoaxe.domain.workflow_calendar import NY, XNYS_VERSION

MAX_MANIFEST_BYTES = 64 * 1024
_TARGETS = ("MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY")
_EXCLUSIONS = ("target_session_closed", "incomplete_feature_week")


@dataclass(frozen=True)
class _Table:
    kind: str
    count: int
    size: int
    digest: str

    def path(self, root: Path) -> Path:
        # Both kind and digest are validated independently of the manifest's file field.
        return root / f"weekly-{self.kind}-{self.digest}.jsonl"


@dataclass(frozen=True)
class _Manifest:
    series_id: str
    cutoff: datetime
    features: _Table
    labels: _Table


@dataclass(frozen=True)
class _Feature:
    friday: date
    exclusion: str | None
    ref: str | None
    known_at: datetime | None


@dataclass(frozen=True)
class _KnownLabel:
    entry: str
    exit: str
    known_at: datetime


def _digest(value: object) -> str:
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("expected a literal lowercase dataset checksum")
    return value


def _integer(value: object, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("invalid dataset count or length")
    return value


def _text(value: object) -> str:
    if type(value) is not str or not value.strip():
        raise ValueError("expected a nonblank dataset identity")
    return value


def _instant(value: object) -> datetime:
    if type(value) is not str or len(value) > 27 or not value.endswith("Z"):
        raise ValueError("expected a canonical UTC dataset instant")
    instant = datetime.fromisoformat(value)
    if utc_string(instant) != value:
        raise ValueError("noncanonical dataset timestamp")
    return instant


def _number(value: object) -> Decimal:
    # S03 emits fixed-point strings, including e.g. 1 followed by 128 zeros.
    # Do not reapply S03's 128-character *input* limit to its expanded output.
    if (
        type(value) is not str
        or len(value) > 258
        or value == "-0"
        or not re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]*[1-9])?", value)
    ):
        raise ValueError("expected a canonical fixed-point dataset decimal")
    number = Decimal(value)
    if abs(number.adjusted()) > 128:
        raise ValueError("dataset decimal outside supported range")
    return number


def _decode(payload: bytes) -> object:
    try:
        value: object = json.loads(payload.decode("utf-8"))
        canonical = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise ValueError("invalid canonical dataset JSON") from exc
    if canonical != payload:
        raise ValueError("dataset JSON is not canonical")
    return value


def _fields(value: object, keys: str) -> dict[str, object]:
    if type(value) is not dict or value.keys() != set(keys.split()):
        raise ValueError("unexpected dataset fields")
    return value


def _descriptor(value: object, kind: str, max_rows: int) -> _Table:
    obj = _fields(value, "file rows bytes sha256")
    if obj["file"] != f"{kind}.jsonl":
        raise ValueError("unexpected dataset table filename")
    return _Table(
        kind,
        _integer(obj["rows"], 0, max_rows),
        _integer(obj["bytes"], 0, MAX_TABLE_BYTES),
        _digest(obj["sha256"]),
    )


def _manifest(data: bytes, pin: str) -> _Manifest:
    if not 0 < len(data) <= MAX_MANIFEST_BYTES or sha256(data).hexdigest() != pin:
        raise ValueError("dataset manifest does not match its bounded checksum")
    obj = _fields(
        _decode(data),
        "schema_version scope series_id policy_version calendar_version label_cutoff tables",
    )
    if (
        obj["schema_version"] != SCHEMA_VERSION
        or obj["scope"] != "synthetic_offline"
        or obj["policy_version"] != POLICY_VERSION
        or obj["calendar_version"] != XNYS_VERSION
    ):
        raise ValueError("unsupported dataset scope or version")
    series = _text(obj["series_id"])
    tables = _fields(obj["tables"], "features labels")
    features = _descriptor(tables["features"], "features", MAX_DATASET_ANCHORS)
    labels = _descriptor(tables["labels"], "labels", MAX_DATASET_ANCHORS * len(_TARGETS))
    if len(series) > 256 or labels.count != len(_TARGETS) * features.count:
        raise ValueError("invalid series length or dataset table cardinality")
    return _Manifest(series, _instant(obj["label_cutoff"]), features, labels)


def _check_table(data: bytes, table: _Table) -> None:
    # Bound LF count *before* allocating/decoding rows.
    if (
        len(data) != table.size
        or sha256(data).hexdigest() != table.digest
        or data.count(b"\n") != table.count
        or (data and not data.endswith(b"\n"))
    ):
        raise ValueError("dataset table bytes, checksum or line count differ")


def _feature(line: bytes, manifest: _Manifest) -> _Feature:
    row = _fields(
        _decode(line), "series_id friday friday_cutoff session_mask status reason friday_close"
    )
    day_text = _text(row["friday"])
    day = date.fromisoformat(day_text)
    cut = _instant(row["friday_cutoff"])
    mask = row["session_mask"]
    if (
        row["series_id"] != manifest.series_id
        or day.isoformat() != day_text
        or day.weekday() != 4
        or cut > manifest.cutoff
        or cut.astimezone(NY).date() != day
        or type(mask) is not list
        or len(mask) != 5
        or any(type(v) is not bool for v in mask)
    ):
        raise ValueError("invalid feature identity, cutoff or session mask")
    status, reason, fix = row["status"], row["reason"], row["friday_close"]
    if status == "EXCLUDED":
        if (
            type(reason) is not str
            or reason not in _EXCLUSIONS
            or fix is not None
            or (reason == "incomplete_feature_week" and (not mask[-1] or all(mask)))
        ):
            raise ValueError("invalid excluded weekly feature")
        return _Feature(day, reason, None, None)
    if not all(mask):
        raise ValueError("nonexcluded feature has an incomplete session mask")
    if status == "UNKNOWN" and reason == "friday_close_unavailable" and fix is None:
        return _Feature(day, None, None, None)
    if status != "AVAILABLE" or reason is not None:
        raise ValueError("invalid weekly feature status")
    selected = _fields(
        fix,
        "series_id ref revision event_at available_at ingested_at price "
        "currency adjustment generation final",
    )
    revision = selected["revision"]
    event, available, ingested = (
        _instant(selected[key]) for key in ("event_at", "available_at", "ingested_at")
    )
    if (
        selected["series_id"] != manifest.series_id
        or type(revision) is not int
        or revision < 1
        or selected["final"] is not True
        or _number(selected["price"]) <= 0
        or event.astimezone(NY).date() != day
        or event > min(available, ingested)
        or max(available, ingested) > cut
    ):
        raise ValueError("invalid selected Friday fix")
    for key in ("currency", "adjustment", "generation"):
        _text(selected[key])
    return _Feature(day, None, _text(selected["ref"]), max(available, ingested))


def _label(line: bytes, manifest: _Manifest, feature: _Feature, target: str) -> _KnownLabel | None:
    row = _fields(
        _decode(line), "series_id friday target_id status reason return_pct up refs known_at"
    )
    if (
        row["series_id"] != manifest.series_id
        or row["friday"] != feature.friday.isoformat()
        or row["target_id"] != target
    ):
        raise ValueError("label does not match the ordered weekly feature and target")
    status, reason = row["status"], row["reason"]
    if feature.exclusion is not None or status != "KNOWN":
        want = (
            ("EXCLUDED", feature.exclusion)
            if feature.exclusion
            else ("UNKNOWN", "label_unavailable")
        )
        if (status, reason) != want or any(
            row[key] is not None for key in ("return_pct", "up", "refs", "known_at")
        ):
            raise ValueError("invalid withheld weekly label")
        return None
    known = _instant(row["known_at"])
    refs = row["refs"]
    if (
        reason is not None
        or known > manifest.cutoff
        or known.astimezone(NY).date() < feature.friday + timedelta(days=3)
        or row["up"] is not (_number(row["return_pct"]) > 0)
        or type(refs) is not list
        or len(refs) != 2
    ):
        raise ValueError("invalid known weekly label")
    start, end = _text(refs[0]), _text(refs[1])
    if target != "MONDAY_INTRADAY" and (
        start != feature.ref or feature.known_at is None or known < feature.known_at
    ):
        raise ValueError("weekly label does not bind the selected Friday fix")
    return _KnownLabel(start, end, known)


def _validate_rows(manifest: _Manifest, features: bytes, labels: bytes) -> None:
    _check_table(features, manifest.features)
    _check_table(labels, manifest.labels)
    label_lines = BytesIO(labels)
    previous: date | None = None
    for line in BytesIO(features):
        try:
            feature = _feature(line[:-1], manifest)
            if previous is not None and feature.friday <= previous:
                raise ValueError("duplicate or out-of-order feature Friday")
            previous = feature.friday
            close, gap, intraday = (
                _label(label_lines.readline()[:-1], manifest, feature, target)
                for target in _TARGETS
            )
        except OverflowError as exc:
            raise ValueError("weekly timestamp outside local date range") from exc
        # If any two pairs share a price basis, all three pairs share it.
        if sum(item is not None for item in (close, gap, intraday)) == 2:
            raise ValueError("inconsistent within-week label support")
        if close is not None and gap is not None and intraday is not None:
            if intraday != _KnownLabel(gap.exit, close.exit, max(gap.known_at, close.known_at)):
                raise ValueError("inconsistent shared Monday references or receipts")


def _root(root: Path) -> None:
    if not isinstance(root, Path) or not stat.S_ISDIR(root.lstat().st_mode):
        raise ValueError("trusted existing dataset directory required")


def _read(path: Path, limit: int) -> bytes:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise ValueError("expected bounded regular dataset file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("dataset file exceeds bound")
    return data


def read_weekly_dataset(root: Path, trusted_manifest_sha256: str) -> WeeklyDatasetStaging:
    """Load a pinned S51 envelope without following paths stored in its manifest."""
    pin = _digest(trusted_manifest_sha256)
    _root(root)
    data = _read(root / f"weekly-dataset-{pin}.json", MAX_MANIFEST_BYTES)
    manifest = _manifest(data, pin)
    features = _read(manifest.features.path(root), manifest.features.size)
    labels = _read(manifest.labels.path(root), manifest.labels.size)
    _validate_rows(manifest, features, labels)
    return WeeklyDatasetStaging(features, labels, data, pin)


def _publish(root: Path, final: Path, payload: bytes) -> None:
    """Link a complete same-directory file without replacing any existing object."""
    own: Path | None = None
    try:
        with NamedTemporaryFile(
            dir=root, prefix=".weekly-dataset-", suffix=".tmp", delete=False
        ) as f:
            own = Path(f.name)
            if f.write(payload) != len(payload):
                raise OSError("incomplete dataset staging write")
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(own, final)
        except FileExistsError:
            if _read(final, len(payload)) != payload:
                raise ValueError("existing dataset object differs") from None
    finally:
        if own is not None:
            own.unlink()


def write_weekly_dataset(root: Path, staging: WeeklyDatasetStaging) -> Path:
    """Validate all bytes first. A manifest link commits visibility, not crash durability."""
    if type(staging) is not WeeklyDatasetStaging or any(
        type(data) is not bytes
        for data in (staging.feature_bytes, staging.label_bytes, staging.manifest_bytes)
    ):
        raise ValueError("expected literal weekly dataset staging bytes")
    pin = _digest(staging.manifest_sha256)
    manifest = _manifest(staging.manifest_bytes, pin)
    _validate_rows(manifest, staging.feature_bytes, staging.label_bytes)
    _root(root)
    marker = root / f"weekly-dataset-{pin}.json"
    try:
        marker.lstat()
    except FileNotFoundError:
        pass
    else:
        if read_weekly_dataset(root, pin) != staging:
            raise ValueError("existing pinned dataset differs")
        return marker
    _publish(root, manifest.features.path(root), staging.feature_bytes)
    _publish(root, manifest.labels.path(root), staging.label_bytes)
    _publish(root, marker, staging.manifest_bytes)
    return marker

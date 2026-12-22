"""Materialize separate, reproducible synthetic Friday features and Monday labels in memory."""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from itertools import islice

from autoaxe.domain.types import decimal_string, utc_datetime, utc_string
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_manifest import POLICY_VERSION, _fix
from autoaxe.domain.weekly_research import PriceFix, Target, resolve_weekly_inputs
from autoaxe.domain.workflow_calendar import XNYS_VERSION

SCHEMA_VERSION = "weekly-dataset-staging-v1"
MAX_DATASET_ANCHORS = 1024
MAX_DATASET_ROWS = 8192
MAX_TABLE_BYTES = 8 * 1024 * 1024
_TARGETS: tuple[Target, ...] = ("MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY")


@dataclass(frozen=True)
class WeeklyDatasetStaging:
    feature_bytes: bytes
    label_bytes: bytes
    manifest_bytes: bytes
    manifest_sha256: str


def _bounded[T](items: Sequence[T], limit: int, name: str) -> tuple[T, ...]:
    if not isinstance(items, Sequence) or isinstance(items, str | bytes | bytearray):
        raise ValueError(f"weekly dataset requires a sequence of {name}")
    snapshot = tuple(islice(items, limit + 1))
    if len(snapshot) > limit:
        raise ValueError(f"weekly dataset exceeds {name} bound")
    return snapshot


def _json(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _line(table: bytearray, value: object) -> None:
    row = _json(value)
    if len(table) + len(row) + 1 > MAX_TABLE_BYTES:
        raise ValueError("weekly dataset table exceeds byte bound")
    table.extend(row)
    table.append(10)


def _validate_selected(
    chosen: PriceFix | None, cutoff: datetime, by_event: dict[datetime, list[PriceFix]]
) -> None:
    if chosen is None:
        return
    # S02 permits equal duplicate rows. Check all visible copies of the winning revision:
    # e.g. an invalid bool revision compares equal to int(1) and must not depend on order.
    for row in by_event[chosen.event_at]:
        if max(row.available_at, row.ingested_at) > cutoff or row.revision != chosen.revision:
            continue
        if (
            type(row.revision) is not int
            or row.revision <= 0
            or row.final is not True
            or type(row.price) is not Decimal
        ):
            raise ValueError("invalid selected weekly fix revision, final flag or price")
        for text in (row.series_id, row.ref, row.currency, row.adjustment, row.generation):
            if type(text) is not str or not text.strip() or len(text) > MAX_TABLE_BYTES:
                raise ValueError("invalid selected weekly fix identity")
            if len(text.encode("utf-8")) > MAX_TABLE_BYTES:
                raise ValueError("selected weekly fix identity exceeds byte bound")
        decimal_string(row.price)


def _descriptor(name: str, rows: int, payload: bytes) -> dict[str, object]:
    return {
        "file": name,
        "rows": rows,
        "bytes": len(payload),
        "sha256": sha256(payload).hexdigest(),
    }


def materialize_weekly_dataset(
    *,
    series_id: str,
    anchors: Sequence[WeeklyAnchor],
    label_cutoff: datetime,
    rows: Sequence[PriceFix],
) -> WeeklyDatasetStaging:
    """Return canonical JSONL tables; the Friday table contains no outcome-time fields."""
    if type(series_id) is not str or not 1 <= len(series_id) <= 256 or not series_id.strip():
        raise ValueError("invalid weekly dataset series")
    series_id.encode("utf-8")
    if not isinstance(label_cutoff, datetime):
        raise ValueError("timezone-aware dataset label cutoff required")
    try:
        cut = utc_datetime(label_cutoff)
    except OverflowError as exc:
        raise ValueError("dataset label cutoff outside UTC datetime range") from exc
    weeks = _bounded(anchors, MAX_DATASET_ANCHORS, "anchors")
    if not all(isinstance(a, WeeklyAnchor) for a in weeks):
        raise ValueError("weekly dataset anchors required")
    if len({a.friday for a in weeks}) != len(weeks):
        raise ValueError("duplicate weekly dataset Friday")

    tape = _bounded(rows, MAX_DATASET_ROWS, "price rows")
    by_event: dict[datetime, list[PriceFix]] = {}
    for fix in tape:
        if not isinstance(fix, PriceFix):
            raise ValueError("weekly dataset price fix required")
        if fix.series_id == series_id:
            by_event.setdefault(fix.event_at, []).append(fix)

    features, labels = bytearray(), bytearray()
    for anchor in sorted(weeks, key=lambda a: a.friday):
        selected = resolve_weekly_inputs(anchor.friday, series_id, anchor.cutoff, cut, tape)
        friday = anchor.friday.isoformat()
        excluded, feature = selected.excluded_reason, selected.friday_close
        _validate_selected(feature, anchor.cutoff, by_event)
        _validate_selected(selected.monday_open, cut, by_event)
        _validate_selected(selected.monday_close, cut, by_event)
        _line(
            features,
            {
                "series_id": series_id,
                "friday": friday,
                "friday_cutoff": utc_string(anchor.cutoff),
                "session_mask": selected.session_mask,
                "status": "EXCLUDED" if excluded else "UNKNOWN" if feature is None else "AVAILABLE",
                "reason": excluded or ("friday_close_unavailable" if feature is None else None),
                "friday_close": _fix(feature),
            },
        )
        known = {item.target_id: item for item in selected.research().labels}
        for target in _TARGETS:
            label = known.get(target)
            _line(
                labels,
                {
                    "series_id": series_id,
                    "friday": friday,
                    "target_id": target,
                    "status": "EXCLUDED" if excluded else "UNKNOWN" if label is None else "KNOWN",
                    "reason": excluded or ("label_unavailable" if label is None else None),
                    "return_pct": decimal_string(label.return_pct) if label is not None else None,
                    "up": label.up if label is not None else None,
                    "refs": label.refs if label is not None else None,
                    "known_at": utc_string(label.known_at) if label is not None else None,
                },
            )

    feature_bytes, label_bytes = bytes(features), bytes(labels)
    manifest = _json(
        {
            "schema_version": SCHEMA_VERSION,
            "scope": "synthetic_offline",
            "series_id": series_id,
            "policy_version": POLICY_VERSION,
            "calendar_version": XNYS_VERSION,
            "label_cutoff": utc_string(cut),
            "tables": {
                "features": _descriptor("features.jsonl", len(weeks), feature_bytes),
                "labels": _descriptor("labels.jsonl", len(weeks) * len(_TARGETS), label_bytes),
            },
        }
    )
    return WeeklyDatasetStaging(feature_bytes, label_bytes, manifest, sha256(manifest).hexdigest())


def verify_weekly_dataset_staging(
    *,
    expected: WeeklyDatasetStaging,
    trusted_manifest_sha256: str,
    series_id: str,
    anchors: Sequence[WeeklyAnchor],
    label_cutoff: datetime,
    rows: Sequence[PriceFix],
) -> WeeklyDatasetStaging:
    """Rebuild from raw input and compare literal bytes; a checksum is not source authentication."""
    if type(trusted_manifest_sha256) is not str or not re.fullmatch(
        r"[0-9a-f]{64}", trusted_manifest_sha256
    ):
        raise ValueError("expected a pinned lowercase manifest checksum")
    if type(expected) is not WeeklyDatasetStaging or any(
        type(payload) is not bytes or len(payload) > MAX_TABLE_BYTES
        for payload in (expected.feature_bytes, expected.label_bytes, expected.manifest_bytes)
    ):
        raise ValueError("expected bounded literal weekly dataset bytes")
    if (
        not expected.manifest_bytes
        or type(expected.manifest_sha256) is not str
        or expected.manifest_sha256 != trusted_manifest_sha256
    ):
        raise ValueError("weekly dataset manifest differs from its pinned checksum")
    rebuilt = materialize_weekly_dataset(
        series_id=series_id, anchors=anchors, label_cutoff=label_cutoff, rows=rows
    )
    if (
        rebuilt.manifest_sha256 != trusted_manifest_sha256
        or rebuilt.manifest_bytes != expected.manifest_bytes
        or rebuilt.feature_bytes != expected.feature_bytes
        or rebuilt.label_bytes != expected.label_bytes
    ):
        raise ValueError("weekly dataset differs from pinned evidence")
    return rebuilt

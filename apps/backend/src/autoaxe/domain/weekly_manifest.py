"""Versioned reproducibility manifest for the offline weekly research slice."""

import json
from dataclasses import dataclass
from datetime import date, datetime

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.types import decimal_string, utc_string
from autoaxe.domain.weekly_research import PriceFix, resolve_weekly_inputs
from autoaxe.domain.workflow_calendar import XNYS_VERSION

FORMAT_VERSION = "weekly-research-manifest-v1"
POLICY_VERSION = "friday-anchor-independent-monday-labels-v1"


@dataclass(frozen=True)
class WeeklyManifest:
    canonical_json: str
    sha256: str


def _fix(row: PriceFix | None) -> dict[str, str | int | bool] | None:
    if row is None:
        return None
    return {
        "series_id": row.series_id,
        "ref": row.ref,
        "revision": row.revision,
        "event_at": utc_string(row.event_at),
        "available_at": utc_string(row.available_at),
        "ingested_at": utc_string(row.ingested_at),
        "price": decimal_string(row.price),
        "currency": row.currency,
        "adjustment": row.adjustment,
        "generation": row.generation,
        "final": row.final,
    }


def build_weekly_manifest(
    friday: date,
    series_id: str,
    friday_cutoff: datetime,
    label_cutoff: datetime,
    rows: tuple[PriceFix, ...],
) -> WeeklyManifest:
    """Record only finalized, selected point-in-time inputs, not entire input archives."""
    selected = resolve_weekly_inputs(friday, series_id, friday_cutoff, label_cutoff, rows)
    feature = {
        "format_version": FORMAT_VERSION,
        "policy_version": POLICY_VERSION,
        "calendar_version": XNYS_VERSION,
        "series_id": series_id,
        "friday": friday.isoformat(),
        "cutoff": utc_string(friday_cutoff),
        "session_mask": selected.session_mask,
        "friday_close": _fix(selected.friday_close),
    }
    label_view = {
        "cutoff": utc_string(label_cutoff),
        "monday_open": _fix(selected.monday_open),
        "monday_close": _fix(selected.monday_close),
        "labels": [
            {
                "target_id": label.target_id,
                "return_pct": decimal_string(label.return_pct),
                "up": label.up,
                "refs": label.refs,
                "known_at": utc_string(label.known_at),
            }
            for label in selected.research().labels
        ],
    }
    data = {
        "scope": "offline_research",
        "feature": feature,
        "feature_sha256": canonical_sha256(feature),
        "label_view": label_view,
        "excluded_reason": selected.excluded_reason,
    }
    return WeeklyManifest(
        json.dumps(
            data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ),
        canonical_sha256(data),
    )


def replay_weekly_manifest(
    expected: WeeklyManifest,
    trusted_sha256: str,
    friday: date,
    series_id: str,
    friday_cutoff: datetime,
    label_cutoff: datetime,
    rows: tuple[PriceFix, ...],
) -> WeeklyManifest:
    """Compare supplied bytes and re-derived evidence to a separately pinned checksum."""
    rebuilt = build_weekly_manifest(friday, series_id, friday_cutoff, label_cutoff, rows)
    if rebuilt.sha256 != trusted_sha256 or expected != rebuilt:
        raise ValueError("weekly manifest differs from pinned evidence")
    return rebuilt

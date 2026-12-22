"""One Friday's three synthetic EOD forecasts and a separate, as-of outcome reconciliation.

Verified S60 batch inputs are held by the caller for replay. The projected checksum
names only this selected snapshot, not the hidden batch or a real-time publication.
No fitting, observed future validation data in issuance, or trading authority.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction
from hashlib import sha256
from typing import Literal

from autoaxe.domain.types import utc_string
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_daily_comparison import _cut, _events, _truth
from autoaxe.domain.weekly_daily_feature_fold import Basis
from autoaxe.domain.weekly_daily_issue_artifact import _verify_pinned
from autoaxe.domain.weekly_daily_knn import KNN_VERSION
from autoaxe.domain.weekly_daily_pooled_score import PinnedWeeklyDailyIssue
from autoaxe.domain.weekly_daily_scaler import SCALER_VERSION
from autoaxe.domain.weekly_dataset import MAX_DATASET_ROWS, _bounded, _json
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_manifest import POLICY_VERSION
from autoaxe.domain.weekly_research import PriceFix, ResearchLabel, Target
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

_TARGETS: tuple[Target, ...] = ("MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY")


@dataclass(frozen=True)
class FridayResearchSnapshot:
    payload: bytes
    sha256: str


@dataclass(frozen=True)
class FridayTargetReconciliation:
    target: Target
    status: Literal["KNOWN", "UNRESOLVED", "NOT_EVALUATED"]
    reason: str | None
    label: ResearchLabel | None


@dataclass(frozen=True)
class FridayResearchReconciliation:
    snapshot_sha256: str
    score_at: datetime
    targets: tuple[FridayTargetReconciliation, ...]


@dataclass(frozen=True)
class _Selected:
    series: str
    target: Target
    window: BaselineWindow
    holdout: datetime
    basis: Basis | None
    refs: tuple[str, ...]
    friday: PriceFix | None
    friday_wire: dict[str, object] | None
    train_count: int
    up_count: int
    baseline: Fraction | None
    knn: Fraction | None
    reason: str | None


def _selected(issue: PinnedWeeklyDailyIssue, anchor: WeeklyAnchor) -> _Selected:
    if type(issue) is not PinnedWeeklyDailyIssue:
        raise ValueError("expected native separately pinned issues")
    basis, frozen = _verify_pinned(issue.payload, issue.trusted_sha256)
    for i, forecast in enumerate(frozen.forecasts):
        if forecast.anchor == anchor:
            # S60 verified the entire canonical byte stream. Its scoring projection
            # omits counts, six origin refs, and the wire form of expanded S03
            # prices. Re-read only this immutable input for those selected fields;
            # no other row/pin is serialized or used to choose a forecast.
            wire = json.loads(issue.payload)
            row = wire["rows"][i]
            return _Selected(
                frozen.series_id,
                frozen.target,
                frozen.window,
                frozen.holdout_start,
                basis,
                tuple(row["feature_refs"]),
                forecast.friday,
                row["friday_fix"],
                wire["train_count"],
                wire["up_count"],
                frozen.baseline,
                forecast.probability,
                forecast.reason,
            )
    raise ValueError("the exact requested Friday and cutoff must exist for each target")


def _rate(value: Fraction | None) -> str | None:
    return None if value is None else f"{value.numerator}/{value.denominator}"


def _target(item: _Selected) -> dict[str, object]:
    reason: str | None
    if item.friday is None:
        status, reason = "FEATURE_DROPPED", "incomplete_features"
    elif item.knn is None:
        status = "ABSTAINED"
        reason = "no_training_rows" if item.train_count == 0 else item.reason
    else:
        status, reason = "ISSUED", None
    return {
        "target": item.target,
        "status": status,
        "reason": reason,
        "train_count": item.train_count,
        "up_count": item.up_count,
        "baseline_probability_exact": _rate(item.baseline) if item.friday is not None else None,
        "knn_probability_exact": _rate(item.knn),
    }


def _project(
    issues: Sequence[PinnedWeeklyDailyIssue], anchor: WeeklyAnchor
) -> tuple[FridayResearchSnapshot, PriceFix | None, datetime]:
    if type(anchor) is not WeeklyAnchor or type(anchor.friday) is not date:
        raise ValueError("expected a native Friday anchor")
    day = anchor.friday
    if not 2024 <= day.year <= 2028:
        raise ValueError("Friday outside the reviewed calendar")
    session = bounds(day, XNYS_VERSION)
    if session is None or anchor.cutoff < session[1]:
        raise ValueError("EOD requires an actual reviewed Friday close by the issue cutoff")
    inputs = _bounded(issues, 3, "Friday target issues")
    if len(inputs) != 3:
        raise ValueError("one separately pinned issue is required for each of the three targets")
    lanes: dict[Target, _Selected] = {}
    for issue in inputs:
        lane = _selected(issue, anchor)
        if lane.target in lanes:
            raise ValueError("duplicate target in the Friday snapshot")
        lanes[lane.target] = lane
    ordered = tuple(lanes[t] for t in _TARGETS)
    first = ordered[0]
    if any(
        (lane.series, lane.window, lane.holdout) != (first.series, first.window, first.holdout)
        or (lane.refs, lane.friday, lane.friday_wire)
        != (first.refs, first.friday, first.friday_wire)
        for lane in ordered[1:]
    ):
        raise ValueError("target issues disagree on the selected Friday evidence or fold")
    # If the common row was dropped, a lane with no training can owe its only
    # non-null batch basis to a future validation row. Do not fingerprint it.
    known = {x.basis for x in ordered if x.friday is not None or x.train_count}
    if len(known) > 1:
        raise ValueError("target issues disagree on the known common price basis")
    payload = _json(
        {
            "schema": "friday-research-snapshot-v1",
            "scope": "synthetic-development",
            "mode": "RESEARCH_EOD",
            "external_order_allowed": False,
            "series_id": first.series,
            "calendar_version": XNYS_VERSION,
            "policy_version": POLICY_VERSION,
            "scaler_version": SCALER_VERSION,
            "knn_version": KNN_VERSION,
            "k": 3,
            "fit_at": utc_string(first.window.fit_at),
            "validation_end": utc_string(first.window.validation_end),
            "holdout_start": utc_string(first.holdout),
            "friday": day.isoformat(),
            "cutoff": utc_string(anchor.cutoff),
            "basis": first.basis if first.friday is not None else None,
            "feature_refs": first.refs,
            "friday_fix": first.friday_wire,
            "targets": [_target(t) for t in ordered],
        }
    )
    return FridayResearchSnapshot(payload, sha256(payload).hexdigest()), first.friday, first.holdout


def freeze_friday_research_snapshot(
    *, issues: Sequence[PinnedWeeklyDailyIssue], anchor: WeeklyAnchor
) -> FridayResearchSnapshot:
    """Expose only this Friday, with independent support and probabilities for each target."""
    return _project(issues, anchor)[0]


def reconcile_friday_research_snapshot(
    *,
    issues: Sequence[PinnedWeeklyDailyIssue],
    anchor: WeeklyAnchor,
    expected_snapshot_sha256: str,
    score_at: datetime,
    rows: Sequence[PriceFix],
) -> FridayResearchReconciliation:
    """Resolve each actual from just its required Monday fixes after the selected Friday."""
    if type(expected_snapshot_sha256) is not str or not re.fullmatch(
        r"[0-9a-f]{64}", expected_snapshot_sha256
    ):
        raise ValueError("an external Friday snapshot pin is required")
    snapshot, friday, holdout = _project(issues, anchor)
    if snapshot.sha256 != expected_snapshot_sha256:
        raise ValueError("Friday snapshot differs from its external pin")
    cut = _cut(score_at)
    if not anchor.cutoff <= cut < holdout:
        raise ValueError("reconciliation cannot precede issuance or reach holdout")
    if friday is None:
        return FridayResearchReconciliation(
            snapshot.sha256,
            cut,
            tuple(
                FridayTargetReconciliation(t, "NOT_EVALUATED", "incomplete_features", None)
                for t in _TARGETS
            ),
        )
    events = {t: slots for t in _TARGETS if (slots := _events(anchor, t))[-1] <= cut}
    index: dict[datetime, list[PriceFix]] = {at: [] for pair in events.values() for at in pair}
    if index:
        for fix in _bounded(rows, MAX_DATASET_ROWS, "Friday reconciliation price rows"):
            if not isinstance(fix, PriceFix):
                raise ValueError("expected score price fixes")
            if fix.series_id == friday.series_id and fix.event_at in index:
                index[fix.event_at].append(fix)
    result = []
    for target in _TARGETS:
        if target not in events:
            result.append(
                FridayTargetReconciliation(
                    target, "UNRESOLVED", "target_unavailable_at_score", None
                )
            )
            continue
        truth = _truth(friday, target, events[target], index, cut)
        if isinstance(truth, str):
            result.append(FridayTargetReconciliation(target, "UNRESOLVED", truth, None))
        else:
            result.append(FridayTargetReconciliation(target, "KNOWN", None, truth))
    return FridayResearchReconciliation(snapshot.sha256, cut, tuple(result))

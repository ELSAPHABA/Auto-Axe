"""Reconcile only the selected Friday's actual approved synthetic forecasts.

Revalidate all three S97 archives from the same raw issuance prefix before
touching the independent outcome tape. No new issuance, aggregate scoring,
persistence, provider interaction or real-world action belongs here.
"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from autoaxe.application.approved_weekly_logistic_evaluation import _outcomes
from autoaxe.application.approved_weekly_logistic_friday_snapshot import (
    ApprovedWeeklyLogisticFridaySnapshot,
    ApprovedWeeklyLogisticIssueRef,
    freeze_approved_weekly_logistic_friday_snapshot,
)
from autoaxe.domain.synthetic_bar_admission import _utc
from autoaxe.domain.weekly_daily_comparison import _events, _truth
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_research import PriceFix, ResearchLabel, Target


@dataclass(frozen=True)
class FridayLogisticTargetReconciliation:
    target: Target
    status: Literal["KNOWN", "UNRESOLVED", "NOT_EVALUATED"]
    reason: str | None
    label: ResearchLabel | None


@dataclass(frozen=True)
class ApprovedWeeklyLogisticFridayReconciliation:
    snapshot: ApprovedWeeklyLogisticFridaySnapshot
    score_at: datetime
    targets: tuple[FridayLogisticTargetReconciliation, ...]


def reconcile_approved_weekly_logistic_friday_snapshot(
    *,
    registry_root: Path,
    owner_subject_ref: str,
    issues: tuple[ApprovedWeeklyLogisticIssueRef, ...],
    issued_as_of: datetime,
    series_id: str,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    issue_rows: tuple[PriceFix, ...],
    anchor: WeeklyAnchor,
    score_at: datetime,
    outcome_rows: tuple[PriceFix, ...],
    mode: Literal["RESEARCH_EOD"] = "RESEARCH_EOD",
) -> ApprovedWeeklyLogisticFridayReconciliation:
    """Use actual S97 plus exact target-specific S80 outcome admission.

    Both virtual cuts remain pre-holdout. Only already-issued logistic
    forecasts have evaluable outcomes; abstained siblings never inherit
    another lane's feature or label. All original evidence stays immutable.
    """
    snapshot = freeze_approved_weekly_logistic_friday_snapshot(
        registry_root=registry_root,
        owner_subject_ref=owner_subject_ref,
        issues=issues,
        issued_as_of=issued_as_of,
        series_id=series_id,
        plan=plan,
        anchors=anchors,
        issue_rows=issue_rows,
        anchor=anchor,
        mode=mode,
    )
    cut = _utc(score_at)
    if not snapshot.issued_as_of <= cut < snapshot.holdout_start:
        raise ValueError(
            "logistic Friday reconciliation cut must reach issuance and precede holdout"
        )
    events = {
        lane.target: _events(snapshot.anchor, lane.target)
        for lane in snapshot.targets
        if lane.status == "ISSUED"
    }
    friday = snapshot.friday_fix
    if events and friday is None:
        raise ValueError("issued logistic Friday forecast lacks its frozen feature")
    index: dict[datetime, list[PriceFix]] = {at: [] for slots in events.values() for at in slots}
    # Reuse all S94 relevant-visible native/dual-UTC guards, not a second
    # revision policy. An unissued sibling alone cannot introduce a slot.
    # With no issued lanes, this checks only bounded tape shape.
    for row in _outcomes(outcome_rows, snapshot.series_id, frozenset(index), cut):
        index[row.event_at].append(row)

    result: list[FridayLogisticTargetReconciliation] = []
    for lane in snapshot.targets:
        if lane.status != "ISSUED":
            result.append(
                FridayLogisticTargetReconciliation(lane.target, "NOT_EVALUATED", lane.reason, None)
            )
            continue
        if friday is None:
            raise ValueError("issued logistic Friday forecast lacks its frozen feature")
        try:
            actual = _truth(friday, lane.target, events[lane.target], index, cut)
        except ArithmeticError:
            # Match S80's narrow per-target arithmetic abstention, never an
            # older price fallback or a structural-conflict suppression.
            actual = "target_unsupported_arithmetic"
        if not isinstance(actual, str) and not actual.return_pct.is_finite():
            actual = "target_unsupported_arithmetic"
        if isinstance(actual, str):
            result.append(
                FridayLogisticTargetReconciliation(lane.target, "UNRESOLVED", actual, None)
            )
        else:
            result.append(FridayLogisticTargetReconciliation(lane.target, "KNOWN", None, actual))
    return ApprovedWeeklyLogisticFridayReconciliation(snapshot, cut, tuple(result))

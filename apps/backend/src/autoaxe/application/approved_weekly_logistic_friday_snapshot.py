"""Read-only selected Friday snapshot from three actual approved synthetic issues.

All three S93 archives are independently pinned and rebuilt by S83 using one
common raw issuance prefix. Only the selected Friday is projected, never
another forecast, fitted state, outcome, score or a trading instruction.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal, cast

from autoaxe.domain.synthetic_bar_admission import _utc
from autoaxe.domain.synthetic_replay_report import _pin
from autoaxe.domain.types import utc_string
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_daily_issue_artifact import _instant
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_fit import LogisticFitReason
from autoaxe.domain.weekly_logistic_issue import LogisticIssueReason
from autoaxe.domain.weekly_logistic_issue_artifact import (
    _anchor,
    _series,
    verify_weekly_logistic_issue_artifact,
)
from autoaxe.domain.weekly_preprocessing import PriceBasis
from autoaxe.domain.weekly_research import PriceFix, Target
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds
from autoaxe.infrastructure.synthetic_replay_report_registry import _owner_key
from autoaxe.infrastructure.weekly_logistic_issue_registry import (
    _mode,
    _prefix,
    read_approved_weekly_logistic_issue_artifact,
)

_TARGETS: tuple[Target, ...] = ("MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY")
_LOCAL_ABSTENTIONS = ("unsupported_projection", "nonfinite_logit", "probability_saturated")


@dataclass(frozen=True)
class ApprovedWeeklyLogisticIssueRef:
    target: Target
    report_id: str
    issue_sha256: str
    approval_sha256: str


@dataclass(frozen=True)
class FridayLogisticTarget:
    target: Target
    status: Literal["ISSUED", "FEATURE_DROPPED", "ABSTAINED"]
    reason: LogisticIssueReason | None
    fit_reason: LogisticFitReason | None
    n_train: int
    up_count: int
    feature_available: bool
    logistic_probability_exact: Fraction | None
    baseline_probability_exact: Fraction | None


@dataclass(frozen=True)
class ApprovedWeeklyLogisticFridaySnapshot:
    series_id: str
    window: BaselineWindow
    holdout_start: datetime
    issued_as_of: datetime
    anchor: WeeklyAnchor
    friday_fix: PriceFix | None
    basis: PriceBasis | None
    targets: tuple[FridayLogisticTarget, ...]
    scope: Literal["synthetic-development"] = "synthetic-development"
    mode: Literal["RESEARCH_EOD"] = "RESEARCH_EOD"
    external_order_allowed: Literal[False] = False


def _ordered_refs(
    owner: str, issues: tuple[ApprovedWeeklyLogisticIssueRef, ...]
) -> tuple[ApprovedWeeklyLogisticIssueRef, ...]:
    if type(issues) is not tuple or len(issues) != len(_TARGETS):
        raise ValueError("three separately approved logistic Friday issues required")
    lanes: dict[Target, ApprovedWeeklyLogisticIssueRef] = {}
    ids: set[str] = set()
    pins: set[str] = set()
    for ref in issues:
        if (
            type(ref) is not ApprovedWeeklyLogisticIssueRef
            or type(ref.target) is not str
            or ref.target not in _TARGETS
            or ref.target in lanes
        ):
            raise ValueError("one native issue reference per exact logistic target required")
        _owner_key(owner, ref.report_id)
        issue_pin, approval_pin = _pin(ref.issue_sha256), _pin(ref.approval_sha256)
        if (
            ref.report_id in ids
            or issue_pin == approval_pin
            or pins.intersection((issue_pin, approval_pin))
        ):
            raise ValueError("duplicate logistic Friday issue identity or pin")
        ids.add(ref.report_id)
        pins.update((issue_pin, approval_pin))
        lanes[ref.target] = ref
    return tuple(lanes[target] for target in _TARGETS)


def _selected_anchor(anchor: WeeklyAnchor, issue: datetime) -> WeeklyAnchor:
    if type(anchor) is not WeeklyAnchor or type(anchor.friday) is not date:
        raise ValueError("native logistic Friday anchor required")
    try:
        selected = WeeklyAnchor(anchor.friday, _utc(anchor.cutoff))
    except OverflowError as exc:
        raise ValueError("logistic Friday anchor outside UTC calendar range") from exc
    session = bounds(selected.friday, XNYS_VERSION)
    if session is None or not session[1] <= selected.cutoff <= issue:
        raise ValueError("logistic Friday snapshot requires reviewed regular close by issuance")
    return selected


def _wire_basis(proof: dict[str, Any]) -> PriceBasis:
    # This is an actual S83 generated PriceFix wire, not caller-decoded data.
    return proof["series_id"], proof["currency"], proof["adjustment"], proof["generation"]


def _proof(wire: dict[str, Any]) -> PriceFix:
    # Convert only the selected, freshly rebuilt proof to the native immutable
    # type. S83's compact Decimal encoding preserves the exact numerical value.
    return PriceFix(
        wire["series_id"],
        wire["ref"],
        wire["revision"],
        _instant(wire["event_at"]),
        _instant(wire["available_at"]),
        _instant(wire["ingested_at"]),
        Decimal(wire["price"]),
        wire["currency"],
        wire["adjustment"],
        wire["generation"],
        wire["final"],
    )


def _lane(
    wire: dict[str, Any],
    *,
    target: Target,
    series: str,
    plan: DevelopmentPlan,
    selected: WeeklyAnchor,
) -> tuple[FridayLogisticTarget, dict[str, Any] | None, set[PriceBasis]]:
    window = plan.windows[0]
    if (
        wire["series_id"] != series
        or wire["target"] != target
        or wire["window"]
        != {
            "fit_at": utc_string(window.fit_at),
            "validation_end": utc_string(window.validation_end),
        }
        or wire["holdout_start"] != utc_string(plan.holdout_start)
    ):
        raise ValueError("rebuilt logistic Friday issue differs in common context")
    rows = [row for row in wire["predictions"] if row["anchor"] == _anchor(selected)]
    if len(rows) != 1:
        raise ValueError("exact selected Friday and cutoff required in every approved issue")
    row = rows[0]
    training, fit = wire["training"], wire["fit"]
    n_train = len(training)
    up_count = sum(week["label"]["up"] is True for week in training)
    if fit["n_train"] != n_train:
        raise ValueError("rebuilt logistic Friday training counts differ")
    known = {_wire_basis(week["feature"]) for week in training}
    fit_reason = cast(LogisticFitReason | None, fit["reason"])
    reason = cast(LogisticIssueReason | None, row["reason"])
    feature = row["feature"]
    probability_hex = row["probability_hex"]
    probability: Fraction | None = None
    status: Literal["ISSUED", "FEATURE_DROPPED", "ABSTAINED"]
    if fit_reason is not None:
        if feature is not None or probability_hex is not None or reason != "fit_abstained":
            raise ValueError("withheld logistic Friday fit cannot issue a selected feature")
        status = "ABSTAINED"
    else:
        preprocessing = fit["preprocessing"]
        if preprocessing is None or preprocessing["basis"] is None or not 0 < up_count < n_train:
            raise ValueError("fitted logistic Friday issue lacks common basis or support")
        known.add(cast(PriceBasis, tuple(preprocessing["basis"])))
        if feature is None:
            if reason != "feature_unavailable" or probability_hex is not None:
                raise ValueError("invalid missing logistic Friday feature")
            status = "FEATURE_DROPPED"
        else:
            known.add(_wire_basis(feature))
            if probability_hex is None:
                if reason not in _LOCAL_ABSTENTIONS:
                    raise ValueError("invalid logistic Friday forecast abstention")
                status = "ABSTAINED"
            else:
                # Exact binary64 representation of the freshly rebuilt S79
                # forecast; no estimator state or model parameters are loaded.
                p = float.fromhex(probability_hex)
                if not 0.0 < p < 1.0 or reason is not None:
                    raise ValueError("invalid selected logistic Friday probability")
                probability = Fraction(p)
                status = "ISSUED"
    base = Fraction(up_count, n_train) if feature is not None and 0 < up_count < n_train else None
    return (
        FridayLogisticTarget(
            target,
            status,
            reason,
            fit_reason,
            n_train,
            up_count,
            feature is not None,
            probability,
            base,
        ),
        feature,
        known,
    )


def freeze_approved_weekly_logistic_friday_snapshot(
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
    mode: Literal["RESEARCH_EOD"] = "RESEARCH_EOD",
) -> ApprovedWeeklyLogisticFridaySnapshot:
    """Rebuild three approved target forecasts and project their exact selected Friday.

    The virtual cut is not evidence of real historical publication or source
    authenticity. Known training bases are checked internally but only the
    selected Friday basis is disclosed. No target receives a substitute feature or
    probability, and the result carries no batch or approval identifiers.
    """
    _mode(mode)
    _series(series_id)
    refs = _ordered_refs(owner_subject_ref, issues)
    cut = _utc(issued_as_of)
    selected = _selected_anchor(anchor, cut)
    # Check every independent archive with its owner and exact virtual cut
    # before reading/rebuilding the common raw prefix, and verify every S83
    # rebuild before extracting any selected prediction.
    archived = tuple(
        read_approved_weekly_logistic_issue_artifact(
            registry_root=registry_root,
            owner_subject_ref=owner_subject_ref,
            report_id=ref.report_id,
            trusted_sha256=ref.issue_sha256,
            approval_sha256=ref.approval_sha256,
            issued_as_of=cut,
            mode=mode,
        )
        for ref in refs
    )
    frozen, known_anchors, known_rows = _prefix(series_id, plan, anchors, issue_rows, cut)
    window = frozen.windows[0]
    if (
        not window.fit_at <= selected.cutoff < window.validation_end
        or known_anchors.count(selected) != 1
    ):
        raise ValueError("exact selected logistic Friday outside common issued window")
    rebuilt = tuple(
        verify_weekly_logistic_issue_artifact(
            expected_payload=body.payload,
            trusted_sha256=body.sha256,
            series_id=series_id,
            target=ref.target,
            plan=frozen,
            anchors=known_anchors,
            rows=known_rows,
        )
        for ref, body in zip(refs, archived, strict=True)
    )

    lanes: list[FridayLogisticTarget] = []
    known_basis: set[PriceBasis] = set()
    common_proof: dict[str, Any] | None = None
    fitted_presence: set[bool] = set()
    for ref, body in zip(refs, rebuilt, strict=True):
        # Parse only freshly generated exact verified bytes; no supplied model
        # or prediction object and no later prediction is returned.
        lane, feature, basis = _lane(
            json.loads(body.payload),
            target=ref.target,
            series=series_id,
            plan=frozen,
            selected=selected,
        )
        lanes.append(lane)
        known_basis.update(basis)
        if lane.fit_reason is None:
            fitted_presence.add(lane.feature_available)
        if feature is not None:
            if common_proof is not None and feature != common_proof:
                raise ValueError("approved logistic targets disagree on full selected Friday proof")
            common_proof = feature
    if len(known_basis) > 1 or len(fitted_presence) > 1:
        raise ValueError(
            "approved logistic targets disagree on known basis or selected availability"
        )
    return ApprovedWeeklyLogisticFridaySnapshot(
        series_id,
        window,
        frozen.holdout_start,
        cut,
        selected,
        None if common_proof is None else _proof(common_proof),
        None if common_proof is None else _wire_basis(common_proof),
        tuple(lanes),
    )

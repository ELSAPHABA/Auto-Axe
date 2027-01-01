"""Canonical selected-Friday synthetic reconciliation, rebuilt from actual S98.

A detached reader can check the disclosed state, chronology and exact numeric
representation. It cannot reconstruct the omitted price facts, authenticate
the historical source or independently prove the numeric label.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from typing import Literal

from autoaxe.application.approved_weekly_logistic_evaluation_report import (
    _fit_reason,
    _probability,
    _ratio,
)
from autoaxe.application.approved_weekly_logistic_friday_reconciliation import (
    FridayLogisticTargetReconciliation,
    reconcile_approved_weekly_logistic_friday_snapshot,
)
from autoaxe.application.approved_weekly_logistic_friday_snapshot import (
    ApprovedWeeklyLogisticIssueRef,
    FridayLogisticTarget,
    _ordered_refs,
    _selected_anchor,
)
from autoaxe.domain.synthetic_replay_report import (
    _canonical,
    _count,
    _decode_canonical,
    _fields,
    _pin,
)
from autoaxe.domain.types import utc_string
from autoaxe.domain.weekly_daily_comparison import _events
from autoaxe.domain.weekly_daily_issue_artifact import _anchor as _decode_anchor
from autoaxe.domain.weekly_daily_issue_artifact import _instant
from autoaxe.domain.weekly_dataset import MAX_DATASET_ANCHORS
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_fit import MODEL_VERSION
from autoaxe.domain.weekly_logistic_issue_artifact import _anchor, _series
from autoaxe.domain.weekly_research import PriceFix, Target, resolve_weekly_inputs
from autoaxe.infrastructure.synthetic_replay_report_registry import _owner_key

FORMAT_VERSION = "weekly-logistic-friday-reconciliation-report-v1"
MAX_REPORT_BYTES = 64 * 1024
_SCOPE = "synthetic-development"
_MODE = "RESEARCH_EOD"
_TARGETS: tuple[Target, ...] = ("MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY")
_LOCAL_ABSTENTIONS = ("unsupported_projection", "nonfinite_logit", "probability_saturated")
_UNRESOLVED = (
    "target_unavailable_at_score",
    "target_basis_mismatch",
    "target_unsupported_arithmetic",
)
# S02 Context(prec=34) uses Emin=-999999, Emax=999999, so its smallest
# subnormal exponent is Emin-(prec-1). Never round or expand this wire value.
_ETINY = -1_000_032
_EMAX = 999_999
_RETURN_PATTERN = r"(?:0|-?(?:[1-9]|[1-9][0-9]{0,32}[1-9])e(?:0|-?[1-9][0-9]{0,6}))"
_TOP_FIELDS = (
    "schema scope mode external_order_allowed model_version owner_sha256 issues series_id "
    "window holdout_start issued_as_of score_at anchor targets"
)
_TARGET_FIELDS = (
    "target status reason fit_reason n_train up_count feature_available "
    "logistic_probability_exact baseline_probability_exact outcome"
)
_REF_FIELDS = "target report_id issue_sha256 approval_sha256"
SlotState = Literal["missing", "wrong_basis", "good"]


@dataclass(frozen=True)
class WeeklyLogisticFridayReconciliationReport:
    payload: bytes
    sha256: str


def _return_text(value: Decimal) -> str:
    if type(value) is not Decimal or not value.is_finite() or value < -100:
        raise ValueError("invalid synthetic Friday return")
    if value.is_zero():
        return "0"
    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int) or not _ETINY <= value.adjusted() <= _EMAX:
        raise ValueError("synthetic Friday return outside Decimal34 range")
    end = len(digits)
    while digits[end - 1] == 0:
        end -= 1
    exponent += len(digits) - end
    if end > 34 or not _ETINY <= exponent <= _EMAX:
        raise ValueError("synthetic Friday return outside Decimal34 precision")
    coefficient = "".join(map(str, digits[:end]))
    return f"{'-' if sign else ''}{coefficient}e{exponent}"


def _decode_return(value: object) -> Decimal:
    if (
        type(value) is not str
        or not 1 <= len(value) <= 44
        or re.fullmatch(_RETURN_PATTERN, value) is None
    ):
        raise ValueError("invalid compact synthetic Friday return")
    result = Decimal(value)
    if _return_text(result) != value:
        raise ValueError("noncanonical synthetic Friday return")
    return result


def _ref_wire(ref: ApprovedWeeklyLogisticIssueRef) -> dict[str, str]:
    return {
        "target": ref.target,
        "report_id": ref.report_id,
        "issue_sha256": ref.issue_sha256,
        "approval_sha256": ref.approval_sha256,
    }


def _target_wire(
    lane: FridayLogisticTarget, result: FridayLogisticTargetReconciliation
) -> dict[str, object]:
    if lane.target != result.target:
        raise ValueError("synthetic Friday reconciliation target differs from issuance")
    label = result.label
    if label is not None and (
        label.target_id != lane.target
        or type(label.up) is not bool
        or type(label.return_pct) is not Decimal
        or not label.return_pct.is_finite()
        or label.up != (label.return_pct > 0)
    ):
        raise ValueError("invalid synthetic Friday reconciliation label")
    return {
        "target": lane.target,
        "status": lane.status,
        "reason": lane.reason,
        "fit_reason": lane.fit_reason,
        "n_train": lane.n_train,
        "up_count": lane.up_count,
        "feature_available": lane.feature_available,
        "logistic_probability_exact": _ratio(lane.logistic_probability_exact),
        "baseline_probability_exact": _ratio(lane.baseline_probability_exact),
        "outcome": {
            "status": result.status,
            "reason": result.reason,
            "label": None
            if label is None
            else {
                "return_pct": _return_text(label.return_pct),
                "up": label.up,
                "known_at": utc_string(label.known_at),
            },
        },
    }


def build_approved_weekly_logistic_friday_reconciliation_report(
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
) -> WeeklyLogisticFridayReconciliationReport:
    """Actual S98 raw rebuild, not a supplied report, forecast or label."""
    refs = _ordered_refs(owner_subject_ref, issues)
    reconciliation = reconcile_approved_weekly_logistic_friday_snapshot(
        registry_root=registry_root,
        owner_subject_ref=owner_subject_ref,
        issues=refs,
        issued_as_of=issued_as_of,
        series_id=series_id,
        plan=plan,
        anchors=anchors,
        issue_rows=issue_rows,
        anchor=anchor,
        score_at=score_at,
        outcome_rows=outcome_rows,
        mode=mode,
    )
    snapshot = reconciliation.snapshot
    body = _canonical(
        {
            "schema": FORMAT_VERSION,
            "scope": snapshot.scope,
            "mode": snapshot.mode,
            "external_order_allowed": snapshot.external_order_allowed,
            "model_version": MODEL_VERSION,
            "owner_sha256": _owner_key(owner_subject_ref, refs[0].report_id),
            "issues": [_ref_wire(ref) for ref in refs],
            "series_id": snapshot.series_id,
            "window": {
                "fit_at": utc_string(snapshot.window.fit_at),
                "validation_end": utc_string(snapshot.window.validation_end),
            },
            "holdout_start": utc_string(snapshot.holdout_start),
            "issued_as_of": utc_string(snapshot.issued_as_of),
            "score_at": utc_string(reconciliation.score_at),
            "anchor": _anchor(snapshot.anchor),
            "targets": [
                _target_wire(lane, result)
                for lane, result in zip(snapshot.targets, reconciliation.targets, strict=True)
            ],
        }
    )
    pin = sha256(body).hexdigest()
    validate_weekly_logistic_friday_reconciliation_report(
        body, pin, owner_subject_ref=owner_subject_ref
    )
    return WeeklyLogisticFridayReconciliationReport(body, pin)


def _decode_refs(value: object, owner: str) -> tuple[ApprovedWeeklyLogisticIssueRef, ...]:
    if type(value) is not list or len(value) != len(_TARGETS):
        raise ValueError("three exact synthetic Friday issue references required")
    refs = []
    for item, target in zip(value, _TARGETS, strict=True):
        row = _fields(item, _REF_FIELDS)
        report_id = row["report_id"]
        if row["target"] != target or type(report_id) is not str:
            raise ValueError("synthetic Friday issue references not in canonical target order")
        refs.append(
            ApprovedWeeklyLogisticIssueRef(
                target, report_id, _pin(row["issue_sha256"]), _pin(row["approval_sha256"])
            )
        )
    return _ordered_refs(owner, tuple(refs))


def _validate_lane(
    value: object,
    *,
    target: Target,
    series: str,
    selected: WeeklyAnchor,
    score_at: datetime,
) -> tuple[bool | None, datetime | None, SlotState | None]:
    row = _fields(value, _TARGET_FIELDS)
    feature = row["feature_available"]
    if row["target"] != target or type(feature) is not bool:
        raise ValueError("invalid selected synthetic Friday target or feature flag")
    # The selected validation anchor is a distinct original raw anchor.
    n_train = _count(row["n_train"], 0, MAX_DATASET_ANCHORS - 1)
    up = _count(row["up_count"], 0, n_train)
    _fit_reason(row["fit_reason"], n_train, up)
    base = Fraction(up, n_train) if feature and 0 < up < n_train else None
    if row["baseline_probability_exact"] != _ratio(base):
        raise ValueError("synthetic Friday prevalence differs from disclosed support")
    status, reason = row["status"], row["reason"]
    probability = row["logistic_probability_exact"]
    fitted = row["fit_reason"] is None
    if not fitted:
        if feature or status != "ABSTAINED" or reason != "fit_abstained" or probability is not None:
            raise ValueError("withheld synthetic Friday fit cannot issue feature or probability")
    else:
        # Same actual S02 gate as S79/S95, with no price tape. A regular
        # Friday alone isn't a feature-eligible full week and Monday target.
        calendar = resolve_weekly_inputs(
            selected.friday, series, selected.cutoff, selected.cutoff, ()
        )
        if feature and calendar.excluded_reason is not None:
            raise ValueError("selected synthetic Friday feature lacks reviewed weekly calendar")
        if not feature:
            if (
                status != "FEATURE_DROPPED"
                or reason != "feature_unavailable"
                or probability is not None
            ):
                raise ValueError("invalid unavailable synthetic Friday feature")
        elif status == "ISSUED":
            if reason is not None:
                raise ValueError("issued synthetic Friday forecast cannot have abstention reason")
            p = _probability(probability)
            if Fraction(float(p)) != p:
                raise ValueError("synthetic Friday probability is not exact native binary64")
        elif status != "ABSTAINED" or reason not in _LOCAL_ABSTENTIONS or probability is not None:
            raise ValueError("invalid local synthetic Friday forecast abstention")

    outcome = _fields(row["outcome"], "status reason label")
    if status != "ISSUED":
        if (
            outcome["status"] != "NOT_EVALUATED"
            or outcome["reason"] != reason
            or outcome["label"] is not None
        ):
            raise ValueError("unissued synthetic Friday target cannot disclose an outcome")
        return feature if fitted else None, None, None

    last_event = _events(selected, target)[-1]
    if outcome["status"] == "UNRESOLVED":
        if (
            outcome["reason"] not in _UNRESOLVED
            or outcome["label"] is not None
            or (outcome["reason"] != "target_unavailable_at_score" and score_at < last_event)
        ):
            raise ValueError("invalid unresolved synthetic Friday target")
        state: SlotState = (
            "missing"
            if outcome["reason"] == "target_unavailable_at_score"
            else "wrong_basis"
            if outcome["reason"] == "target_basis_mismatch"
            else "good"
        )
        return feature, None, state
    if outcome["status"] != "KNOWN" or outcome["reason"] is not None:
        raise ValueError("invalid known synthetic Friday target")
    label = _fields(outcome["label"], "return_pct up known_at")
    value_pct = _decode_return(label["return_pct"])
    known_at = _instant(label["known_at"])
    if (
        type(label["up"]) is not bool
        or label["up"] != (value_pct > 0)
        or not last_event <= known_at <= score_at
    ):
        raise ValueError("invalid synthetic Friday label sign or known-at chronology")
    return feature, known_at, "good"


def _shared_slots_possible(states: dict[Target, SlotState]) -> bool:
    # These are only abstract possibilities for the two shared Monday slots.
    # Unissued lanes impose no constraints. Actual S02/S59 checks missing
    # first, then basis, then arithmetic (known/unsupported both need good
    # matching-basis prices). Never derive one target's return from another.
    kinds: tuple[SlotState, ...] = ("missing", "wrong_basis", "good")
    for opening in kinds:
        for closing in kinds:
            intraday: SlotState = (
                "missing"
                if "missing" in (opening, closing)
                else "wrong_basis"
                if "wrong_basis" in (opening, closing)
                else "good"
            )
            if (
                states.get("MONDAY_GAP", opening) == opening
                and states.get("MONDAY_CLOSE", closing) == closing
                and states.get("MONDAY_INTRADAY", intraday) == intraday
            ):
                return True
    return False


def validate_weekly_logistic_friday_reconciliation_report(
    payload: bytes, report_sha256: str, *, owner_subject_ref: str
) -> dict[str, object]:
    """Verify external byte pin, canonical shape, support and disclosed chronology.

    The selected price and outcome source refs are intentionally omitted. A
    coherent alternative report could pass these detached semantic checks
    with a different external pin; only actual S98 raw approval verifies it.
    """
    pin = _pin(report_sha256)
    if (
        type(payload) is not bytes
        or not 1 <= len(payload) <= MAX_REPORT_BYTES
        or not compare_digest(sha256(payload).hexdigest(), pin)
    ):
        raise ValueError("synthetic Friday report bytes differ from external pin or limit")
    report = _fields(_decode_canonical(payload, MAX_REPORT_BYTES), _TOP_FIELDS)
    refs = _decode_refs(report["issues"], owner_subject_ref)
    if (
        report["schema"] != FORMAT_VERSION
        or report["scope"] != _SCOPE
        or report["mode"] != _MODE
        or report["external_order_allowed"] is not False
        or report["model_version"] != MODEL_VERSION
        or report["owner_sha256"] != _owner_key(owner_subject_ref, refs[0].report_id)
    ):
        raise ValueError("unsupported synthetic Friday report scope, owner or version")
    series = _series(report["series_id"])
    window = _fields(report["window"], "fit_at validation_end")
    fit, end = _instant(window["fit_at"]), _instant(window["validation_end"])
    holdout, issue, score_at = (
        _instant(report[k]) for k in ("holdout_start", "issued_as_of", "score_at")
    )
    if not (fit < end <= holdout and fit < issue <= score_at < holdout):
        raise ValueError("synthetic Friday report cuts overlap holdout or precede fit")
    try:
        selected = _selected_anchor(
            _decode_anchor(_fields(report["anchor"], "friday cutoff")), issue
        )
    except OverflowError as exc:
        raise ValueError("synthetic Friday report anchor outside UTC range") from exc
    if not fit <= selected.cutoff < end:
        raise ValueError("synthetic Friday report selected anchor outside validation window")
    rows = report["targets"]
    if type(rows) is not list or len(rows) != len(_TARGETS):
        raise ValueError("three canonical synthetic Friday report targets required")
    fitted_presence: set[bool] = set()
    known_times: dict[Target, datetime] = {}
    states: dict[Target, SlotState] = {}
    for target, row in zip(_TARGETS, rows, strict=True):
        feature, known_at, state = _validate_lane(
            row, target=target, series=series, selected=selected, score_at=score_at
        )
        if feature is not None:
            fitted_presence.add(feature)
        if known_at is not None:
            known_times[target] = known_at
        if state is not None:
            states[target] = state
    if len(fitted_presence) > 1:
        raise ValueError("fitted synthetic Friday targets disagree on selected availability")
    if not _shared_slots_possible(states):
        raise ValueError("synthetic Friday target states disagree on shared Monday slots")
    intra_time = known_times.get("MONDAY_INTRADAY")
    endpoint_times = [
        t for t in (known_times.get("MONDAY_GAP"), known_times.get("MONDAY_CLOSE")) if t is not None
    ]
    if (
        intra_time is not None
        and endpoint_times
        and (
            intra_time < max(endpoint_times)
            or (len(endpoint_times) == 2 and intra_time != max(endpoint_times))
        )
    ):
        raise ValueError("synthetic Friday target knowledge times disagree on shared Monday facts")
    return report

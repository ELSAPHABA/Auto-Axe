"""Bounded portable synthetic S79 issuance evidence, recomputed from raw inputs.

Pin selected mature training Friday and target-specific Monday facts, the
actual fit and all declared validation Friday rows. Rejected/unused tape and
validation outcomes are not archived. The SHA-256 identifies exact bytes,
not data authenticity or cross-platform fitting equivalence.
"""

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from hmac import compare_digest
from math import isfinite

from autoaxe.domain.types import utc_string
from autoaxe.domain.weekly_correlation import _development_pairs
from autoaxe.domain.weekly_dataset import MAX_DATASET_ANCHORS, MAX_DATASET_ROWS
from autoaxe.domain.weekly_fold import TrainWeek, WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_fit import WeeklyLogisticFitResult
from autoaxe.domain.weekly_logistic_issue import (
    WeeklyLogisticPrediction,
    issue_development_logistic,
)
from autoaxe.domain.weekly_manifest import POLICY_VERSION
from autoaxe.domain.weekly_preprocessing import PREPROCESSING_VERSION, _basis
from autoaxe.domain.weekly_research import (
    PriceFix,
    ResearchLabel,
    Target,
    _label,
    resolve_weekly_inputs,
)
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

FORMAT_VERSION = "weekly-logistic-issue-v1"
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
_MAX_ID_BYTES = 4096
_MAX_REVISION = 2**53 - 1
MAX_DECIMAL_DIGITS = 1024
MAX_DECIMAL_ADJUSTED = 1_000_000


@dataclass(frozen=True)
class WeeklyLogisticIssueArtifact:
    payload: bytes
    sha256: str


def _text(value: object) -> str:
    if (
        type(value) is not str
        or len(value) > _MAX_ID_BYTES
        or not value.strip()
        or len(value.encode("utf-8")) > _MAX_ID_BYTES
    ):
        raise ValueError("invalid bounded logistic artifact identifier")
    return value


def _series(value: object) -> str:
    series = _text(value)
    if len(series) > 256:
        raise ValueError("logistic artifact series exceeds 256 characters")
    return series


def _number(value: Decimal | None) -> str | None:
    """A value-canonical coefficient and exponent, never expanded or rounded."""
    if value is None:
        return None
    if type(value) is not Decimal or not value.is_finite():
        raise ValueError("logistic artifact requires finite native Decimal facts")
    if value.is_zero():
        return "0"
    if abs(value.adjusted()) > MAX_DECIMAL_ADJUSTED:
        raise ValueError("logistic artifact Decimal magnitude exceeds bound")
    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):
        raise ValueError("invalid logistic artifact Decimal exponent")
    end = len(digits)
    while digits[end - 1] == 0:
        end -= 1
    if end > MAX_DECIMAL_DIGITS:
        raise ValueError("logistic artifact Decimal coefficient exceeds bound")
    coeff = "".join(map(str, digits[:end]))
    # Equivalent trailing-zero spellings yield identical bytes; no active
    # Decimal context or enormous fixed-point expansion is involved.
    return f"{'-' if sign else ''}{coeff}e{exponent + len(digits) - end}"


def _hex(value: float | None) -> str | None:
    if value is None:
        return None
    if type(value) is not float or not isfinite(value):
        raise ValueError("logistic artifact requires finite native binary64")
    return value.hex()


def _anchor(anchor: WeeklyAnchor) -> dict[str, str]:
    if not isinstance(anchor, WeeklyAnchor) or type(anchor.friday) is not date:
        raise ValueError("invalid logistic artifact Friday anchor")
    return {"friday": anchor.friday.isoformat(), "cutoff": utc_string(anchor.cutoff)}


def _fix(row: PriceFix, series: str, event_at: datetime, cut: datetime) -> dict[str, object]:
    if (
        not isinstance(row, PriceFix)
        or row.series_id != series
        or type(row.revision) is not int
        or not 1 <= row.revision <= _MAX_REVISION
        or row.final is not True
        or type(row.price) is not Decimal
        or not row.price.is_finite()
        or row.price <= 0
        or row.event_at != event_at
        or row.event_at > min(row.available_at, row.ingested_at)
        or max(row.available_at, row.ingested_at) > cut
    ):
        raise ValueError("invalid selected logistic artifact price proof")
    return {
        "series_id": _series(row.series_id),
        "ref": _text(row.ref),
        "revision": row.revision,
        "event_at": utc_string(row.event_at),
        "available_at": utc_string(row.available_at),
        "ingested_at": utc_string(row.ingested_at),
        "price": _number(row.price),
        "currency": _text(row.currency),
        "adjustment": _text(row.adjustment),
        "generation": _text(row.generation),
        "final": row.final,
    }


def _friday(feature: PriceFix, anchor: WeeklyAnchor, series: str) -> dict[str, object]:
    session = bounds(anchor.friday, XNYS_VERSION)
    if session is None:
        raise ValueError("selected logistic artifact Friday has no reviewed session")
    return _fix(feature, series, session[1], anchor.cutoff)


def _label_wire(label: ResearchLabel, target: Target, fit_at: datetime) -> dict[str, object]:
    if (
        label.target_id != target
        or type(label.up) is not bool
        or type(label.return_pct) is not Decimal
        or not label.return_pct.is_finite()
        or label.up != (label.return_pct > 0)
        or type(label.refs) is not tuple
        or len(label.refs) != 2
        or label.known_at >= fit_at
    ):
        raise ValueError("invalid admitted logistic training label")
    return {
        "target_id": label.target_id,
        "return_pct": _number(label.return_pct),
        "up": label.up,
        "refs": [_text(ref) for ref in label.refs],
        "known_at": utc_string(label.known_at),
    }


def _training_row(
    week: TrainWeek, fit: WeeklyLogisticFitResult, tape: tuple[PriceFix, ...]
) -> dict[str, object]:
    anchor, feature, label = week.anchor, week.feature, week.label
    fit_at = fit.window.fit_at
    mature_cut = fit_at - datetime.resolution
    if anchor.cutoff >= fit_at:
        raise ValueError("logistic artifact training row is not strictly historical")
    # Reuse exactly the existing S02/S05 selector and strict maturity cut.
    selected = resolve_weekly_inputs(anchor.friday, fit.series_id, anchor.cutoff, mature_cut, tape)
    monday = bounds(anchor.friday + timedelta(days=3), XNYS_VERSION)
    if selected.excluded_reason is not None or selected.friday_close != feature or monday is None:
        raise ValueError("admitted logistic training Friday differs from selected proof")
    targets: tuple[tuple[PriceFix, datetime], ...]
    if fit.target == "MONDAY_INTRADAY":
        start, end = selected.monday_open, selected.monday_close
        if start is None or end is None:
            raise ValueError("missing selected logistic training Monday pair")
        targets = ((start, monday[0]), (end, monday[1]))
    else:
        start = feature
        is_gap = fit.target == "MONDAY_GAP"
        end = selected.monday_open if is_gap else selected.monday_close
        if end is None:
            raise ValueError("missing selected logistic training Monday fix")
        targets = ((end, monday[0] if is_gap else monday[1]),)
    if _label(fit.target, start, end) != label:
        raise ValueError("admitted logistic training target differs from selected proof")
    return {
        "anchor": _anchor(anchor),
        "feature": _friday(feature, anchor, fit.series_id),
        "label": _label_wire(label, fit.target, fit_at),
        # Do not disclose an unused Monday close/open from the S02 resolver.
        "target_fixes": [
            _fix(row, fit.series_id, event_at, mature_cut) for row, event_at in targets
        ],
    }


def _fit_wire(fit: WeeklyLogisticFitResult) -> dict[str, object]:
    preproc = fit.preprocessing
    diagnostics = fit.diagnostics
    return {
        "model_version": _text(fit.model_version),
        "n_train": fit.n_train,
        "iterations": fit.iterations,
        "reason": fit.reason,
        "intercept_hex": _hex(fit.intercept),
        "coefficient_hex": _hex(fit.coefficient),
        "preprocessing": None
        if preproc is None
        else {
            "version": _text(preproc.version),
            "fit_at": utc_string(preproc.fit_at),
            "basis": None if preproc.basis is None else [_text(s) for s in preproc.basis],
            "train_refs": [_text(ref) for ref in preproc.train_refs],
            "mean": _number(preproc.mean),
            "stddev": _number(preproc.stddev),
            "scale": _number(preproc.scale),
            "abstention": preproc.abstention,
        },
        "diagnostics": None
        if diagnostics is None
        else {
            "data_loss_hex": _hex(diagnostics.data_loss),
            "penalty_hex": _hex(diagnostics.penalty),
            "objective_hex": _hex(diagnostics.objective),
            "grad_intercept_hex": _hex(diagnostics.grad_intercept),
            "grad_coefficient_hex": _hex(diagnostics.grad_coefficient),
            "residual_inf_hex": _hex(diagnostics.residual_inf),
            "within_tolerance": diagnostics.within_tolerance,
        },
    }


def _prediction_wire(
    prediction: WeeklyLogisticPrediction, fit: WeeklyLogisticFitResult
) -> dict[str, object]:
    anchor, feature = prediction.anchor, prediction.feature
    if not fit.window.fit_at <= anchor.cutoff < fit.window.validation_end:
        raise ValueError("logistic artifact prediction outside development validation")
    if feature is not None and (
        fit.preprocessing is None or _basis(feature) != fit.preprocessing.basis
    ):
        raise ValueError("logistic artifact validation feature basis differs")
    if prediction.probability is not None and not 0.0 < prediction.probability < 1.0:
        raise ValueError("logistic artifact prediction probability must be interior")
    return {
        "anchor": _anchor(anchor),
        "feature": None if feature is None else _friday(feature, anchor, fit.series_id),
        "x_hex": _hex(prediction.x),
        "probability_hex": _hex(prediction.probability),
        "reason": prediction.reason,
    }


def _encode(fields: dict[str, object]) -> bytes:
    encoder = json.JSONEncoder(
        sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    buffer = bytearray()
    for chunk in encoder.iterencode(fields):
        encoded = chunk.encode("utf-8")
        if len(encoded) > MAX_ARTIFACT_BYTES - len(buffer):
            raise ValueError("logistic artifact exceeds byte limit")
        buffer.extend(encoded)
    return bytes(buffer)


def build_weekly_logistic_issue_artifact(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
) -> WeeklyLogisticIssueArtifact:
    """Use the actual fixed S79 issuance, not a supplied estimator or forecast."""
    _series(series_id)
    if (
        type(anchors) is not tuple
        or len(anchors) > MAX_DATASET_ANCHORS
        or any(not isinstance(a, WeeklyAnchor) for a in anchors)
    ):
        raise ValueError("invalid bounded logistic artifact anchors")
    if (
        type(rows) is not tuple
        or len(rows) > MAX_DATASET_ROWS
        or any(not isinstance(r, PriceFix) for r in rows)
    ):
        raise ValueError("invalid bounded logistic artifact price rows")
    issue = issue_development_logistic(
        series_id=series_id, target=target, plan=plan, anchors=anchors, rows=rows
    )
    fit = issue.fit
    fit_at = fit.window.fit_at
    train_anchors = tuple(a for a in anchors if a.cutoff < fit_at)
    tape = tuple(
        r
        for r in rows
        if r.series_id == series_id and r.available_at < fit_at and r.ingested_at < fit_at
    )
    _, train, _, _ = _development_pairs(
        series_id=series_id, target=target, plan=plan, anchors=train_anchors, rows=tape
    )
    if len(train) != fit.n_train or (
        fit.preprocessing is not None
        and fit.preprocessing.train_refs != tuple(w.feature.ref for w in train)
    ):
        raise ValueError("logistic artifact admitted training cohort differs from fit")
    if issue.n_validation != len(issue.predictions):
        raise ValueError("logistic artifact validation count differs from issue")
    payload = _encode(
        {
            "format_version": FORMAT_VERSION,
            "scope": "synthetic-development",
            "external_order_allowed": False,
            "calendar_version": XNYS_VERSION,
            "policy_version": POLICY_VERSION,
            "scaler_version": PREPROCESSING_VERSION,
            "series_id": _series(fit.series_id),
            "target": fit.target,
            "window": {
                "fit_at": utc_string(fit_at),
                "validation_end": utc_string(fit.window.validation_end),
            },
            "holdout_start": utc_string(fit.holdout_start),
            "fit": _fit_wire(fit),
            "training": [_training_row(week, fit, tape) for week in train],
            "n_validation": issue.n_validation,
            "predictions": [_prediction_wire(p, fit) for p in issue.predictions],
        }
    )
    return WeeklyLogisticIssueArtifact(payload, sha256(payload).hexdigest())


def verify_weekly_logistic_issue_artifact(
    *,
    expected_payload: bytes,
    trusted_sha256: str,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
) -> WeeklyLogisticIssueArtifact:
    """Pin supplied bytes first, then compare with independently rebuilt bytes.

    Never parse or instantiate a model, feature, or probability from the
    supplied bytes. A matching checksum alone is not verification of a fit.
    """
    if type(expected_payload) is not bytes or not 1 <= len(expected_payload) <= MAX_ARTIFACT_BYTES:
        raise ValueError("expected logistic artifact must be bounded nonempty bytes")
    if type(trusted_sha256) is not str or not re.fullmatch(r"[0-9a-f]{64}", trusted_sha256):
        raise ValueError("expected lowercase logistic artifact SHA-256")
    if not compare_digest(sha256(expected_payload).hexdigest(), trusted_sha256):
        raise ValueError("logistic artifact bytes differ from trusted pin")
    rebuilt = build_weekly_logistic_issue_artifact(
        series_id=series_id, target=target, plan=plan, anchors=anchors, rows=rows
    )
    if not compare_digest(rebuilt.payload, expected_payload) or not compare_digest(
        rebuilt.sha256, trusted_sha256
    ):
        raise ValueError("rebuilt logistic issue differs from pinned artifact")
    return rebuilt

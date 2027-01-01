"""Bounded synthetic evaluation evidence, without model state or raw price facts.

Build from actual S94 on the approved issuance and independent outcome tape.
Detached validation verifies exact identity, disclosure shape and S80 metric
arithmetic, not historical source truth or suitability for real deployment.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from typing import Literal, cast, get_args

from autoaxe.application.approved_weekly_logistic_evaluation import (
    evaluate_approved_weekly_logistic_issue,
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
from autoaxe.domain.weekly_logistic_comparison import (
    WeeklyLogisticComparisonMetrics,
    WeeklyLogisticComparisonRow,
    _metrics,
    _negative_log,
)
from autoaxe.domain.weekly_logistic_fit import MODEL_VERSION
from autoaxe.domain.weekly_logistic_issue_artifact import _anchor, _number, _series
from autoaxe.domain.weekly_model_compare import _log_context
from autoaxe.domain.weekly_research import PriceFix, Target, resolve_weekly_inputs
from autoaxe.infrastructure.synthetic_replay_report_registry import _owner_key

FORMAT_VERSION = "weekly-logistic-evaluation-report-v1"
MAX_REPORT_BYTES = 4 * 1024 * 1024
_MAX_RATIONAL_DIGITS = 700
_SCOPE = "synthetic-development"
_MODE = "RESEARCH_EOD"
_COUNTS = (
    "validation_count",
    "not_yet_issued_count",
    "feature_dropped_count",
    "baseline_abstained_count",
    "logistic_abstained_count",
    "paired_count",
    "unresolved_count",
    "scored_count",
)
_REPORT_FIELDS = (
    "schema scope mode external_order_allowed model_version owner_sha256 "
    "issue_report_id issue_sha256 issue_approval_sha256 series_id target window "
    "holdout_start issued_as_of score_at n_train up_count fit_reason baseline_reason "
    "baseline_probability_exact counts baseline logistic rows"
)
_ROW_FIELDS = "friday cutoff status reason baseline_probability_exact logistic_probability_exact up"
_LOCAL_ABSTENTIONS = ("unsupported_projection", "nonfinite_logit", "probability_saturated")
_UNRESOLVED = (
    "target_unavailable_at_score",
    "target_basis_mismatch",
    "target_unsupported_arithmetic",
)


@dataclass(frozen=True)
class WeeklyLogisticEvaluationReport:
    payload: bytes
    sha256: str


def _ratio(value: Fraction | None) -> list[str] | None:
    if value is None:
        return None
    return [str(value.numerator), str(value.denominator)]


def _probability(value: object) -> Fraction:
    # Bound before int/Fraction conversion, enforce value-canonical reduced
    # pairs and actual native binary64 representability for logistic below.
    if (
        type(value) is not list
        or len(value) != 2
        or any(
            type(x) is not str
            or not 1 <= len(x) <= _MAX_RATIONAL_DIGITS
            or re.fullmatch(r"0|[1-9][0-9]*", x) is None
            for x in value
        )
    ):
        raise ValueError("invalid evaluation report rational probability")
    numerator, denominator = map(int, value)
    if not 0 < numerator < denominator:
        raise ValueError("evaluation report probabilities must be interior")
    probability = Fraction(numerator, denominator)
    if _ratio(probability) != value:
        raise ValueError("noncanonical evaluation report probability")
    return probability


def _metric_wire(value: WeeklyLogisticComparisonMetrics) -> dict[str, object]:
    return {
        "brier_exact": _ratio(value.brier_exact),
        "accuracy_exact": _ratio(value.accuracy_exact),
        "brier": _number(value.brier),
        "accuracy": _number(value.accuracy),
        "log_loss": _number(value.log_loss),
    }


def _row_wire(row: WeeklyLogisticComparisonRow) -> dict[str, object]:
    paired = row.status in ("SCORED", "UNRESOLVED")
    return {
        **_anchor(row.anchor),
        "status": row.status,
        "reason": row.reason,
        "baseline_probability_exact": _ratio(row.baseline_probability_exact) if paired else None,
        "logistic_probability_exact": _ratio(row.logistic_probability_exact) if paired else None,
        "up": row.label.up if row.label is not None else None,
    }


def build_approved_weekly_logistic_evaluation_report(
    *,
    registry_root: Path,
    owner_subject_ref: str,
    issue_report_id: str,
    issue_sha256: str,
    issue_approval_sha256: str,
    issued_as_of: datetime,
    score_at: datetime,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    issue_rows: tuple[PriceFix, ...],
    outcome_rows: tuple[PriceFix, ...],
    mode: Literal["RESEARCH_EOD"] = "RESEARCH_EOD",
) -> WeeklyLogisticEvaluationReport:
    """Rebuild the actual S94 evaluation; never accept an externally supplied score."""
    owner = _owner_key(owner_subject_ref, issue_report_id)
    evaluation = evaluate_approved_weekly_logistic_issue(
        registry_root=registry_root,
        owner_subject_ref=owner_subject_ref,
        report_id=issue_report_id,
        trusted_sha256=issue_sha256,
        approval_sha256=issue_approval_sha256,
        issued_as_of=issued_as_of,
        score_at=score_at,
        series_id=series_id,
        target=target,
        plan=plan,
        anchors=anchors,
        issue_rows=issue_rows,
        outcome_rows=outcome_rows,
        mode=mode,
    )
    score = evaluation.score
    payload = _canonical(
        {
            "schema": FORMAT_VERSION,
            "scope": evaluation.scope,
            "mode": evaluation.mode,
            "external_order_allowed": evaluation.external_order_allowed,
            "model_version": score.fit.model_version,
            "owner_sha256": owner,
            "issue_report_id": issue_report_id,
            "issue_sha256": evaluation.issue_sha256,
            "issue_approval_sha256": evaluation.approval_sha256,
            "series_id": score.series_id,
            "target": score.target,
            "window": {
                "fit_at": utc_string(score.window.fit_at),
                "validation_end": utc_string(score.window.validation_end),
            },
            "holdout_start": utc_string(score.holdout_start),
            "issued_as_of": utc_string(evaluation.issued_as_of),
            "score_at": utc_string(score.score_at),
            "n_train": score.n_train,
            "up_count": score.up_count,
            "fit_reason": score.fit.reason,
            "baseline_reason": score.baseline_reason,
            "baseline_probability_exact": _ratio(score.baseline_probability_exact),
            "counts": {key: getattr(score, key) for key in _COUNTS},
            "baseline": _metric_wire(score.baseline),
            "logistic": _metric_wire(score.logistic),
            "rows": [_row_wire(row) for row in score.rows],
        }
    )
    pin = sha256(payload).hexdigest()
    validate_weekly_logistic_evaluation_report(payload, pin, owner_subject_ref=owner_subject_ref)
    return WeeklyLogisticEvaluationReport(payload, pin)


def _fit_reason(value: object, n: int, up: int) -> None:
    # S49's ordered checks are part of S80's training denominator semantics.
    allowed: tuple[str | None, ...]
    if n < 2:
        allowed = ("insufficient_training_rows",)
    elif up in (0, n):
        allowed = ("single_training_class",)
    else:
        allowed = (
            None,
            "constant_training_feature",
            "unsupported_projection",
            "unsupported_arithmetic",
            "not_converged",
        )
    if value not in allowed:
        raise ValueError("evaluation report fit reason differs from training support")


def _metrics_from_rows(
    rows: object,
    *,
    n_train: int,
    fitted: bool,
    base: Fraction | None,
    series: str,
    target: Target,
    fit: datetime,
    end: datetime,
    issue: datetime,
    score_at: datetime,
) -> tuple[dict[str, int], WeeklyLogisticComparisonMetrics, WeeklyLogisticComparisonMetrics]:
    if type(rows) is not list or len(rows) + n_train > MAX_DATASET_ANCHORS:
        raise ValueError("invalid bounded evaluation report validation rows")
    counts = dict.fromkeys(_COUNTS, 0)
    counts["validation_count"] = len(rows)
    ratio, logs = _log_context(1200), _log_context(100)
    loss = [Fraction(0), Fraction(0)]
    log_loss = [Fraction(0), Fraction(0)]
    correct = [0, 0]
    previous: WeeklyAnchor | None = None
    for item in rows:
        row = _fields(item, _ROW_FIELDS)
        try:
            anchor = _decode_anchor(row)
        except OverflowError as exc:
            raise ValueError("evaluation report anchor outside UTC calendar range") from exc
        if (
            not fit <= anchor.cutoff < end
            or anchor.cutoff > issue
            or previous is not None
            and (anchor.cutoff <= previous.cutoff or anchor.friday <= previous.friday)
        ):
            raise ValueError("evaluation report rows are outside issued window or order")
        previous = anchor
        status, reason = row["status"], row["reason"]
        paired = status in ("SCORED", "UNRESOLVED")

        # Mirror actual S02/S79 calendar gates without a price tape. A withheld
        # fit never selected a validation feature, including closed Fridays.
        if fitted:
            calendar = resolve_weekly_inputs(
                anchor.friday, series, anchor.cutoff, anchor.cutoff, ()
            )
            if status != "FEATURE_DROPPED" and calendar.excluded_reason is not None:
                raise ValueError("evaluation report feature lacks reviewed weekly calendar")

        if not fitted:
            if status != "ABSTAINED" or reason != "fit_abstained":
                raise ValueError("evaluation report withheld fit cannot issue a forecast")
            counts["baseline_abstained_count"] += 1
            counts["logistic_abstained_count"] += 1
        elif status == "FEATURE_DROPPED" and reason == "feature_unavailable":
            counts["feature_dropped_count"] += 1
        elif status == "ABSTAINED" and reason in _LOCAL_ABSTENTIONS:
            counts["logistic_abstained_count"] += 1
        elif paired and base is not None:
            counts["paired_count"] += 1
        else:
            raise ValueError("invalid evaluation report row status or reason")

        if not paired:
            if any(
                row[k] is not None
                for k in ("baseline_probability_exact", "logistic_probability_exact", "up")
            ):
                raise ValueError("unpaired evaluation report row discloses forecasts or outcome")
            continue

        baseline = _probability(row["baseline_probability_exact"])
        logistic = _probability(row["logistic_probability_exact"])
        if baseline != base or Fraction(float(logistic)) != logistic:
            raise ValueError("evaluation report forecast is not exact prevalence/native binary64")
        last_event = _events(anchor, target)[-1]
        if status == "UNRESOLVED":
            if (
                reason not in _UNRESOLVED
                or row["up"] is not None
                or (reason != "target_unavailable_at_score" and score_at < last_event)
            ):
                raise ValueError("invalid unresolved evaluation report row")
            counts["unresolved_count"] += 1
            continue
        up = row["up"]
        if reason is not None or type(up) is not bool or score_at < last_event:
            raise ValueError("invalid scored evaluation report row")
        counts["scored_count"] += 1
        for i, probability in enumerate((baseline, logistic)):
            loss[i] += (probability - int(up)) ** 2
            correct[i] += (probability > Fraction(1, 2)) == up
            log_loss[i] += _negative_log(probability, up, ratio, logs)
    n = counts["scored_count"]
    return (
        counts,
        _metrics(loss[0], correct[0], log_loss[0], n),
        _metrics(loss[1], correct[1], log_loss[1], n),
    )


def validate_weekly_logistic_evaluation_report(
    payload: bytes, report_sha256: str, *, owner_subject_ref: str
) -> dict[str, object]:
    """Check a detached minimal report and recompute both matched metrics.

    A coherent self-repinned alternative is not authenticated evidence.
    Approval must independently rerun actual S94 from the original raw tapes.
    """
    pin = _pin(report_sha256)
    if (
        type(payload) is not bytes
        or not 1 <= len(payload) <= MAX_REPORT_BYTES
        or not compare_digest(sha256(payload).hexdigest(), pin)
    ):
        raise ValueError("evaluation report bytes differ from external pin or limit")
    report = _fields(_decode_canonical(payload, MAX_REPORT_BYTES), _REPORT_FIELDS)
    issue_id = report["issue_report_id"]
    if type(issue_id) is not str:
        raise ValueError("invalid evaluation report issue ID")
    if (
        report["schema"] != FORMAT_VERSION
        or report["scope"] != _SCOPE
        or report["mode"] != _MODE
        or report["external_order_allowed"] is not False
        or report["model_version"] != MODEL_VERSION
        or report["owner_sha256"] != _owner_key(owner_subject_ref, issue_id)
    ):
        raise ValueError("unsupported evaluation report scope, owner or version")
    _pin(report["issue_sha256"])
    _pin(report["issue_approval_sha256"])
    series = _series(report["series_id"])
    target = report["target"]
    if type(target) is not str or target not in get_args(Target):
        raise ValueError("invalid evaluation report target")
    window = _fields(report["window"], "fit_at validation_end")
    fit, end = _instant(window["fit_at"]), _instant(window["validation_end"])
    holdout, issue, score_at = (
        _instant(report[k]) for k in ("holdout_start", "issued_as_of", "score_at")
    )
    if not (fit < end <= holdout and fit < issue <= score_at < holdout):
        raise ValueError("evaluation report cuts overlap holdout or precede fit")
    n_train = _count(report["n_train"], 0, MAX_DATASET_ANCHORS)
    up = _count(report["up_count"], 0, n_train)
    base = Fraction(up, n_train) if 0 < up < n_train else None
    baseline_reason = (
        "no_training_rows" if not n_train else "single_training_class" if base is None else None
    )
    if report["baseline_reason"] != baseline_reason or report[
        "baseline_probability_exact"
    ] != _ratio(base):
        raise ValueError("evaluation report prevalence differs from training counts")
    _fit_reason(report["fit_reason"], n_train, up)
    actual_counts, baseline, logistic = _metrics_from_rows(
        report["rows"],
        n_train=n_train,
        fitted=report["fit_reason"] is None,
        base=base,
        series=series,
        target=cast(Target, target),
        fit=fit,
        end=end,
        issue=issue,
        score_at=score_at,
    )
    declared_counts = _fields(report["counts"], " ".join(_COUNTS))
    if (
        any(_count(declared_counts[k], 0, MAX_DATASET_ANCHORS) != actual_counts[k] for k in _COUNTS)
        or report["baseline"] != _metric_wire(baseline)
        or report["logistic"] != _metric_wire(logistic)
    ):
        raise ValueError("evaluation report counts or matched metrics differ")
    return report

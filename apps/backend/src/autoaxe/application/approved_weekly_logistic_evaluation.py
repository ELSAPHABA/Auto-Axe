"""Read-only matched scoring of an exact approved synthetic RESEARCH_EOD issue.

A later outcome cut never enlarges the archived issuance cohort or refits using
new evidence. Actual S83 rebuild and actual S80 scoring are distinct; the
returned comparison is not an approved model, report, or trading signal.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

from autoaxe.domain.synthetic_bar_admission import _utc
from autoaxe.domain.weekly_daily_comparison import _events
from autoaxe.domain.weekly_dataset import MAX_DATASET_ROWS, MAX_TABLE_BYTES
from autoaxe.domain.weekly_fold import ValidationWeek, WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_comparison import (
    WeeklyLogisticComparisonScore,
    score_development_logistic_comparison,
)
from autoaxe.domain.weekly_logistic_inputs import _validation_projection
from autoaxe.domain.weekly_logistic_issue import WeeklyLogisticPrediction, _prediction
from autoaxe.domain.weekly_logistic_issue_artifact import (
    _anchor,
    _fit_wire,
    _prediction_wire,
    _series,
    verify_weekly_logistic_issue_artifact,
)
from autoaxe.domain.weekly_research import PriceFix, Target
from autoaxe.infrastructure.weekly_logistic_issue_registry import (
    _prefix,
    read_approved_weekly_logistic_issue_artifact,
)


@dataclass(frozen=True)
class ApprovedWeeklyLogisticEvaluation:
    issue_sha256: str
    approval_sha256: str
    issued_as_of: datetime
    score: WeeklyLogisticComparisonScore
    scope: Literal["synthetic-development"] = "synthetic-development"
    mode: Literal["RESEARCH_EOD"] = "RESEARCH_EOD"
    external_order_allowed: Literal[False] = False


def _outcomes(
    rows: tuple[PriceFix, ...],
    series_id: str,
    slots: frozenset[datetime],
    cut: datetime,
) -> tuple[PriceFix, ...]:
    if (
        type(rows) is not tuple
        or len(rows) > MAX_DATASET_ROWS
        or any(not isinstance(row, PriceFix) for row in rows)
    ):
        raise ValueError("invalid bounded logistic evaluation outcome tape")
    # No paired forecasts means no outcome event or payload is examined.
    if not slots:
        return ()
    tape = []
    for row in rows:
        if row.series_id != series_id:
            continue
        event = _utc(row.event_at)
        if event not in slots or event > cut:
            continue
        available = _utc(row.available_at)
        if available > cut:
            continue
        ingested = _utc(row.ingested_at)
        if ingested > cut:
            continue
        if event > min(available, ingested):
            raise ValueError("logistic evaluation outcome known before event")
        # PriceFix normally checks positivity at construction, while the
        # legacy S80 selected-revision check assumes that invariant. Reject
        # malformed visible facts here (including older/provisional ones)
        # before any selection can hide them or produce an invalid label.
        if (
            type(row.revision) is not int
            or row.revision < 1
            or type(row.final) is not bool
            or type(row.price) is not Decimal
            or not row.price.is_finite()
            or row.price <= 0
        ):
            raise ValueError(
                "invalid visible logistic evaluation outcome revision, final flag or price"
            )
        for identity in (row.series_id, row.ref, row.currency, row.adjustment, row.generation):
            if (
                type(identity) is not str
                or len(identity) > MAX_TABLE_BYTES
                or not identity.strip()
                or len(identity.encode("utf-8")) > MAX_TABLE_BYTES
            ):
                raise ValueError("invalid visible logistic evaluation outcome identity")
        # As with S93, ensure independent UTC clocks in the actual S80
        # selector, not just in this outer routing filter. Do not select a
        # revision here; S80 must see every relevant known revision.
        if type(row) is not PriceFix or any(
            type(stamp) is not datetime or stamp.tzinfo is not UTC
            for stamp in (row.event_at, row.available_at, row.ingested_at)
        ):
            row = PriceFix(
                row.series_id,
                row.ref,
                row.revision,
                event,
                available,
                ingested,
                row.price,
                row.currency,
                row.adjustment,
                row.generation,
                row.final,
            )
        tape.append(row)
    return tuple(tape)


def _slots(
    artifact: dict[str, Any],
    anchors: tuple[WeeklyAnchor, ...],
    plan: DevelopmentPlan,
    target: Target,
) -> frozenset[datetime]:
    window = plan.windows[0]
    validation = tuple(
        sorted(
            (
                anchor
                for anchor in anchors
                if window.fit_at <= anchor.cutoff < window.validation_end
            ),
            key=lambda anchor: anchor.cutoff,
        )
    )
    predictions = artifact["predictions"]
    if len(validation) != artifact["n_validation"] or len(validation) != len(predictions):
        raise ValueError("rebuilt logistic issue differs from approved validation anchors")
    slots: set[datetime] = set()
    for anchor, prediction in zip(validation, predictions, strict=True):
        if prediction["anchor"] != _anchor(anchor):
            raise ValueError("rebuilt logistic issuance anchor mismatch")
        if prediction["probability_hex"] is not None:
            slots.update(_events(anchor, target))
    return frozenset(slots)


def _verify_score(
    score: WeeklyLogisticComparisonScore,
    artifact: dict[str, Any],
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    cut: datetime,
) -> None:
    fit = score.fit
    train = artifact["training"]
    up = sum(row["label"]["up"] is True for row in train)
    n = len(train)
    base = Fraction(up, n) if 0 < up < n else None
    baseline_reason = (
        "no_training_rows" if not n else "single_training_class" if base is None else None
    )
    if (
        score.series_id != series_id
        or score.target != target
        or score.window != plan.windows[0]
        or score.holdout_start != plan.holdout_start
        or score.score_at != cut
        or fit.series_id != series_id
        or fit.target != target
        or fit.window != plan.windows[0]
        or fit.holdout_start != plan.holdout_start
        or _fit_wire(fit) != artifact["fit"]
        or score.n_train != n
        or score.up_count != up
        or score.baseline_probability_exact != base
        or score.baseline_reason != baseline_reason
        or score.validation_count != artifact["n_validation"]
        or len(score.rows) != len(artifact["predictions"])
        or score.not_yet_issued_count != 0
    ):
        raise ValueError("scored logistic fit or support differs from approved issuance")
    for row, expected in zip(score.rows, artifact["predictions"], strict=True):
        # Independently reproduce the complete archived prediction (including
        # binary64 x/probability hex and reason) from actual S80's fitted object
        # and frozen Friday proof, never a caller-supplied coefficient.
        if row.feature is None:
            if row.status == "FEATURE_DROPPED":
                prediction = WeeklyLogisticPrediction(
                    row.anchor, None, None, None, "feature_unavailable"
                )
            elif row.status == "ABSTAINED" and fit.reason is not None:
                prediction = WeeklyLogisticPrediction(row.anchor, None, None, None, "fit_abstained")
            else:
                raise ValueError("scored logistic feature differs from approved issuance")
        else:
            if fit.preprocessing is None or fit.intercept is None or fit.coefficient is None:
                raise ValueError("scored logistic feature lacks approved fit")
            x = _validation_projection(fit.preprocessing, ValidationWeek(row.anchor, row.feature))
            prediction = _prediction(row.anchor, row.feature, x, fit.intercept, fit.coefficient)
        if _prediction_wire(prediction, fit) != expected:
            raise ValueError("scored logistic prediction differs from exact approved issue")

        if prediction.probability is not None:
            valid = (
                row.logistic_probability_exact == Fraction(prediction.probability)
                and row.baseline_probability_exact == base
                and (
                    (row.status == "SCORED" and row.label is not None and row.reason is None)
                    or (row.status == "UNRESOLVED" and row.label is None and row.reason is not None)
                )
            )
        elif prediction.reason == "feature_unavailable":
            valid = (
                row.status == "FEATURE_DROPPED"
                and row.reason == prediction.reason
                and row.baseline_probability_exact is None
                and row.logistic_probability_exact is None
                and row.label is None
            )
        else:
            valid = (
                row.status == "ABSTAINED"
                and row.reason == prediction.reason
                and row.baseline_probability_exact == (base if row.feature is not None else None)
                and row.logistic_probability_exact is None
                and row.label is None
            )
        if not valid:
            raise ValueError("scored logistic row differs from approved matched support")

    scored = sum(row.status == "SCORED" for row in score.rows)
    unresolved = sum(row.status == "UNRESOLVED" for row in score.rows)
    if (
        score.scored_count != scored
        or score.unresolved_count != unresolved
        or score.paired_count != scored + unresolved
        or score.feature_dropped_count != sum(row.status == "FEATURE_DROPPED" for row in score.rows)
        or score.logistic_abstained_count != sum(row.status == "ABSTAINED" for row in score.rows)
        or score.baseline_abstained_count
        != sum(
            row.status == "ABSTAINED" and row.baseline_probability_exact is None
            for row in score.rows
        )
    ):
        raise ValueError("scored logistic aggregate differs from approved row support")


def evaluate_approved_weekly_logistic_issue(
    *,
    registry_root: Path,
    owner_subject_ref: str,
    report_id: str,
    trusted_sha256: str,
    approval_sha256: str,
    issued_as_of: datetime,
    score_at: datetime,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    issue_rows: tuple[PriceFix, ...],
    outcome_rows: tuple[PriceFix, ...],
    mode: Literal["RESEARCH_EOD"] = "RESEARCH_EOD",
) -> ApprovedWeeklyLogisticEvaluation:
    """Score only the immutable approved issuance, at a later/equal pre-holdout cut.

    Exact receipt identity and original raw rebuild must succeed before any
    inspection of the independently supplied outcome tape. No score is saved
    or approved by this function.
    """
    archived = read_approved_weekly_logistic_issue_artifact(
        registry_root=registry_root,
        owner_subject_ref=owner_subject_ref,
        report_id=report_id,
        trusted_sha256=trusted_sha256,
        approval_sha256=approval_sha256,
        issued_as_of=issued_as_of,
        mode=mode,
    )
    issue_cut, score_cut = _utc(issued_as_of), _utc(score_at)
    _series(series_id)
    if type(target) is not str or target not in ("MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"):
        raise ValueError("invalid approved logistic evaluation target")
    frozen, known_anchors, known_rows = _prefix(series_id, plan, anchors, issue_rows, issue_cut)
    if not issue_cut <= score_cut < frozen.holdout_start:
        raise ValueError("evaluation cut must reach issuance and precede holdout")
    verified = verify_weekly_logistic_issue_artifact(
        expected_payload=archived.payload,
        trusted_sha256=archived.sha256,
        series_id=series_id,
        target=target,
        plan=frozen,
        anchors=known_anchors,
        rows=known_rows,
    )
    # Parse only freshly generated S83 bytes after full independent
    # verification. No estimator, model state or probability is accepted
    # from caller bytes as an executable input.
    artifact = json.loads(verified.payload)
    slots = _slots(artifact, known_anchors, frozen, target)
    known_outcomes = _outcomes(outcome_rows, series_id, slots, score_cut)
    score = score_development_logistic_comparison(
        series_id=series_id,
        target=target,
        plan=frozen,
        anchors=known_anchors,
        issue_rows=known_rows,
        outcome_rows=known_outcomes,
        score_at=score_cut,
    )
    _verify_score(score, artifact, series_id, target, frozen, score_cut)
    return ApprovedWeeklyLogisticEvaluation(verified.sha256, approval_sha256, issue_cut, score)

"""Canonical evidence for frozen, synthetic development model comparisons."""

import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from hashlib import sha256

from autoaxe.domain.types import decimal_string, utc_string
from autoaxe.domain.weekly_baseline import BaselineFold, BaselinePrediction
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_knn import KNN_NEIGHBORS, KNNFold, KNNPrediction
from autoaxe.domain.weekly_manifest import _fix
from autoaxe.domain.weekly_model_compare import (
    MatchedDevelopmentReport,
    MatchedDevelopmentScore,
    MatchedModelScore,
    PooledMatchedModelScore,
    _visible_rows,
    score_matched_development_report,
)
from autoaxe.domain.weekly_preprocessing import WeeklyPreprocessing
from autoaxe.domain.weekly_research import PriceFix, Target, resolve_weekly_inputs
from autoaxe.domain.workflow_calendar import XNYS_VERSION

FORMAT_VERSION = "matched-development-manifest-v1"
POLICY_VERSION = "matched-synthetic-development-pool-v1"


@dataclass(frozen=True)
class MatchedDevelopmentManifest:
    canonical_json: str
    sha256: str


def _number(value: Decimal | None) -> str | None:
    return None if value is None else decimal_string(value)


def _anchor(anchor: WeeklyAnchor) -> dict[str, str]:
    return {"friday": anchor.friday.isoformat(), "cutoff": utc_string(anchor.cutoff)}


def _predictions(
    predictions: tuple[BaselinePrediction | KNNPrediction, ...],
) -> list[dict[str, object]]:
    result = []
    for prediction in sorted(predictions, key=lambda item: item.anchor.cutoff):
        fields: dict[str, object] = {
            "anchor": _anchor(prediction.anchor),
            "feature": _fix(prediction.feature),
            "probability": _number(prediction.probability),
        }
        if isinstance(prediction, KNNPrediction):
            fields["neighbor_refs"] = prediction.neighbor_refs
        result.append(fields)
    return result


def _preprocessing(fitted: WeeklyPreprocessing | None) -> dict[str, object] | None:
    if fitted is None:
        return None
    return {
        "version": fitted.version,
        "fit_at": utc_string(fitted.fit_at),
        "basis": fitted.basis,
        "train_refs": fitted.train_refs,
        "mean": _number(fitted.mean),
        "stddev": _number(fitted.stddev),
        "scale": _number(fitted.scale),
        "abstention": fitted.abstention,
    }


def _model_metrics(score: MatchedModelScore) -> dict[str, object]:
    fields: dict[str, object] = {
        "abstained_count": score.abstained_count,
        "brier_score": _number(score.brier_score),
        "accuracy": _number(score.accuracy),
    }
    if isinstance(score, PooledMatchedModelScore):
        fields["correct_count"] = score.correct_count
    return fields


def _metrics(score: MatchedDevelopmentScore | MatchedDevelopmentReport) -> dict[str, object]:
    return {
        "validation_count": score.validation_count,
        "mutual_prediction_count": score.mutual_prediction_count,
        "scored_count": score.scored_count,
        "pending_target_count": score.pending_target_count,
        "baseline": _model_metrics(score.baseline),
        "knn": _model_metrics(score.knn),
    }


def _scoring_evidence(
    anchor: WeeklyAnchor,
    series_id: str,
    target: Target,
    score_at: datetime,
    visible: tuple[PriceFix, ...],
) -> dict[str, object]:
    selected = resolve_weekly_inputs(anchor.friday, series_id, anchor.cutoff, score_at, visible)
    fact = next((label for label in selected.research().labels if label.target_id == target), None)
    if fact is None:
        return {"anchor": _anchor(anchor), "label": None}
    if target == "MONDAY_CLOSE":
        entry, exit_ = selected.friday_close, selected.monday_close
    elif target == "MONDAY_GAP":
        entry, exit_ = selected.friday_close, selected.monday_open
    else:
        entry, exit_ = selected.monday_open, selected.monday_close
    return {
        "anchor": _anchor(anchor),
        "label": {
            "target_id": fact.target_id,
            "return_pct": _number(fact.return_pct),
            "up": fact.up,
            "known_at": utc_string(fact.known_at),
            "refs": fact.refs,
            "entry": _fix(entry),
            "exit": _fix(exit_),
        },
    }


def _fold(
    baseline: BaselineFold,
    knn: KNNFold,
    score: MatchedDevelopmentScore,
    visible: tuple[PriceFix, ...],
) -> dict[str, object]:
    mutual = {p.anchor for p in baseline.predictions} & {p.anchor for p in knn.predictions}
    return {
        "window": {
            "fit_at": utc_string(score.window.fit_at),
            "validation_end": utc_string(score.window.validation_end),
        },
        "validation_anchors": [
            _anchor(anchor)
            for anchor in sorted(baseline.validation_anchors, key=lambda item: item.cutoff)
        ],
        "baseline": {
            "model_id": "constant-prevalence-v1",
            "fit": {
                "train_count": baseline.fit.train_count,
                "up_count": baseline.fit.up_count,
                "probability": _number(baseline.fit.probability),
                "abstention": baseline.fit.abstention,
            },
            "predictions": _predictions(baseline.predictions),
        },
        "knn": {
            "model_id": "fixed-1d-knn-v1",
            "neighbors": KNN_NEIGHBORS,
            "train_count": knn.train_count,
            "preprocessing": _preprocessing(knn.preprocessing),
            "abstention": knn.abstention,
            "predictions": _predictions(knn.predictions),
        },
        "scoring_evidence": [
            _scoring_evidence(anchor, score.series_id, score.target, score.score_at, visible)
            for anchor in sorted(mutual, key=lambda item: item.cutoff)
        ],
        "metrics": _metrics(score),
    }


def build_matched_development_manifest(
    pairs: tuple[tuple[BaselineFold, KNNFold], ...],
    rows: tuple[PriceFix, ...],
    score_at: datetime,
    holdout_start: datetime,
) -> MatchedDevelopmentManifest:
    """Bind validated frozen predictions and only their matched scoring evidence."""
    report = score_matched_development_report(pairs, rows, score_at, holdout_start)
    visible = (
        _visible_rows(rows, report.series_id, report.score_at)
        if report.mutual_prediction_count
        else ()
    )
    fields = {
        "format_version": FORMAT_VERSION,
        "policy_version": POLICY_VERSION,
        "calendar_version": XNYS_VERSION,
        "scope": "offline_synthetic_development",
        "series_id": report.series_id,
        "target": report.target,
        "score_at": utc_string(report.score_at),
        "holdout_start": utc_string(report.holdout_start),
        "folds": [
            _fold(baseline, knn, fold_score, visible)
            for (baseline, knn), fold_score in zip(pairs, report.fold_scores, strict=True)
        ],
        "pooled": _metrics(report),
    }
    canonical_json = json.dumps(
        fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return MatchedDevelopmentManifest(
        canonical_json, sha256(canonical_json.encode("utf-8")).hexdigest()
    )


def replay_matched_development_manifest(
    expected: MatchedDevelopmentManifest,
    trusted_sha256: str,
    pairs: tuple[tuple[BaselineFold, KNNFold], ...],
    rows: tuple[PriceFix, ...],
    score_at: datetime,
    holdout_start: datetime,
) -> MatchedDevelopmentManifest:
    """Rebuild exact bytes against a separately pinned checksum, not a source signature."""
    rebuilt = build_matched_development_manifest(pairs, rows, score_at, holdout_start)
    if rebuilt.sha256 != trusted_sha256 or rebuilt != expected:
        raise ValueError("comparison manifest differs from pinned evidence")
    return rebuilt

"""Canonical and replayable manifests of genuine synthetic paired development fits."""

import json
from dataclasses import replace
from datetime import timedelta, timezone
from decimal import ROUND_UP, Decimal, localcontext
from hashlib import sha256

import pytest
from test_phase4_weekly_model_compare import (
    B_TRAIN,
    C_TRAIN,
    D_TRAIN,
    H_TEST,
    MICRO,
    SERIES,
    TARGET,
    V_TEST,
    E,
    H,
    V,
)
from test_phase4_weekly_model_compare_report import (
    ALL_ANCHORS,
    ALL_ROWS,
    EARLY,
    F_TEST,
    FINAL,
    WINDOWS,
    F,
    fitted,
)

from autoaxe.domain.types import utc_string
from autoaxe.domain.weekly_model_compare import score_matched_development_report
from autoaxe.domain.weekly_model_compare_manifest import (
    build_matched_development_manifest,
    replay_matched_development_manifest,
)


def test_actual_two_window_manifest_replays_exact_bytes_and_equivalent_utc_clocks():
    pairs = fitted()
    artifact = build_matched_development_manifest(pairs, ALL_ROWS, FINAL, F.cutoff)
    body = json.loads(artifact.canonical_json)
    assert body["series_id"] == SERIES and body["target"] == TARGET
    assert body["format_version"] and body["policy_version"] and body["calendar_version"]
    assert body["score_at"] == utc_string(FINAL)
    assert body["holdout_start"] == utc_string(F.cutoff)
    first, second = body["folds"]
    assert (first["metrics"]["scored_count"], second["metrics"]["scored_count"]) == (1, 2)
    assert body["pooled"]["baseline"]["brier_score"] == "0.3608333333333333333333333333333333"
    assert body["pooled"]["knn"]["brier_score"] == "0.1851851851851851851851851851851852"
    assert body["pooled"]["baseline"]["correct_count"] == 1
    assert body["pooled"]["knn"]["correct_count"] == 2
    flat, up = second["scoring_evidence"]
    assert flat["anchor"]["friday"] == V.friday.isoformat()
    assert flat["label"]["up"] is False and flat["label"]["return_pct"] == "0"
    assert flat["label"]["exit"]["ref"] == V_TEST[2].ref
    assert up["anchor"]["friday"] == H.friday.isoformat() and up["label"]["up"] is True
    trusted = sha256(artifact.canonical_json.encode("utf-8")).hexdigest()
    assert trusted == artifact.sha256

    offset = timezone(timedelta(hours=9))
    alternate_rows = tuple(
        replace(
            row,
            event_at=row.event_at.astimezone(offset),
            available_at=row.available_at.astimezone(offset),
            ingested_at=row.ingested_at.astimezone(offset),
        )
        for row in reversed(ALL_ROWS)
    )
    alternate_pairs = fitted(alternate_rows, ALL_ANCHORS[::-1])
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.rounding = ROUND_UP
        rebuilt = replay_matched_development_manifest(
            artifact,
            trusted,
            alternate_pairs,
            alternate_rows,
            FINAL.astimezone(offset),
            F.cutoff.astimezone(offset),
        )
    assert rebuilt == artifact


def test_post_cut_revisions_and_final_holdout_do_not_enter_manifest():
    pairs = fitted()
    original = build_matched_development_manifest(pairs, ALL_ROWS, FINAL, F.cutoff)
    late_available = replace(
        H_TEST[2], revision=2, ref="late-availability", available_at=FINAL + MICRO
    )
    late_ingested = replace(H_TEST[2], revision=3, ref="late-ingestion", ingested_at=FINAL + MICRO)
    altered_holdout = replace(F_TEST[0], price=Decimal(1), ref="changed-final-holdout")
    changed = (*ALL_ROWS[:-3], late_available, late_ingested, altered_holdout)
    assert fitted(changed) == pairs
    rebuilt = build_matched_development_manifest(pairs, changed[::-1], FINAL, F.cutoff)
    assert rebuilt == original
    for row in (*F_TEST, late_available, late_ingested, altered_holdout):
        assert row.ref not in original.canonical_json


def test_mature_provenance_changes_identity_even_when_report_is_identical():
    pairs = fitted()
    original = build_matched_development_manifest(pairs, ALL_ROWS, FINAL, F.cutoff)
    correction = replace(
        V_TEST[2],
        ref="same-price-reviewed-revision",
        revision=2,
        ingested_at=V_TEST[2].ingested_at + MICRO,
    )
    changed = (*ALL_ROWS, correction)
    assert score_matched_development_report(pairs, changed, FINAL, F.cutoff) == (
        score_matched_development_report(pairs, ALL_ROWS, FINAL, F.cutoff)
    )
    updated = build_matched_development_manifest(pairs, changed, FINAL, F.cutoff)
    assert updated.sha256 != original.sha256
    assert (
        correction.ref in updated.canonical_json and correction.ref not in original.canonical_json
    )
    with pytest.raises(ValueError, match="pinned evidence"):
        replay_matched_development_manifest(
            original, original.sha256, pairs, changed, FINAL, F.cutoff
        )


@pytest.mark.parametrize("identity", ["cohort", "model", "window"])
def test_valid_changed_comparison_identity_is_not_the_same_manifest(identity):
    pairs = fitted()
    original = build_matched_development_manifest(pairs, ALL_ROWS, FINAL, F.cutoff)
    rows, anchors, windows = ALL_ROWS, ALL_ANCHORS, WINDOWS
    if identity == "cohort":
        anchors = tuple(replace(a, cutoff=a.cutoff + MICRO) if a == H else a for a in anchors)
    elif identity == "model":
        rows = tuple(
            replace(row, ref="changed-training-provenance") if row == B_TRAIN[0] else row
            for row in rows
        )
    else:
        first = replace(windows[0], validation_end=windows[0].validation_end - MICRO)
        windows = (first, windows[1])
    different_pairs = fitted(rows, anchors, windows)
    changed = build_matched_development_manifest(different_pairs, rows, FINAL, F.cutoff)
    assert (
        json.loads(changed.canonical_json)["pooled"]
        == json.loads(original.canonical_json)["pooled"]
    )
    assert changed.sha256 != original.sha256
    with pytest.raises(ValueError, match="pinned evidence"):
        replay_matched_development_manifest(
            original, original.sha256, different_pairs, rows, FINAL, F.cutoff
        )


def test_replay_rejects_changed_bytes_policy_and_untrusted_checksum():
    pairs = fitted()
    original = build_matched_development_manifest(pairs, ALL_ROWS, FINAL, F.cutoff)
    policy = json.loads(original.canonical_json)
    policy["policy_version"] += "-different"
    forged_text = json.dumps(policy, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    forged = replace(
        original, canonical_json=forged_text, sha256=sha256(forged_text.encode("utf-8")).hexdigest()
    )
    attempts = (
        (original, "0" * 64),
        (original, original.sha256.upper()),
        (replace(original, canonical_json=original.canonical_json + "\n"), original.sha256),
        (forged, original.sha256),
        (forged, forged.sha256),
    )
    for expected, trusted in attempts:
        with pytest.raises(ValueError, match="pinned evidence"):
            replay_matched_development_manifest(expected, trusted, pairs, ALL_ROWS, FINAL, F.cutoff)


def test_pending_and_abstained_evidence_remains_distinct():
    delayed = tuple(
        replace(row, ingested_at=E.cutoff) if row in (C_TRAIN[2], D_TRAIN[2]) else row
        for row in ALL_ROWS
    )
    artifact = build_matched_development_manifest(fitted(delayed), delayed, EARLY, F.cutoff)
    body = json.loads(artifact.canonical_json)
    first, second = body["folds"]
    assert first["scoring_evidence"] == []
    assert first["metrics"]["knn"]["abstained_count"] == 1
    assert first["metrics"]["knn"]["brier_score"] is None
    assert len(second["scoring_evidence"]) == 2
    pending = second["scoring_evidence"][1]
    assert pending["anchor"]["friday"] == H.friday.isoformat()
    assert pending["label"] is None
    assert body["pooled"]["pending_target_count"] == 1
    assert body["pooled"]["knn"]["brier_score"] == "0"


def test_invalid_comparison_never_produces_manifest():
    pairs = fitted()
    first, (baseline, knn) = pairs
    wrong_scope = (first, (baseline, replace(knn, target="MONDAY_GAP")))
    with pytest.raises(ValueError, match="scopes differ"):
        build_matched_development_manifest(wrong_scope, ALL_ROWS, FINAL, F.cutoff)
    with pytest.raises(ValueError, match="ordered and disjoint"):
        build_matched_development_manifest(pairs[::-1], ALL_ROWS, FINAL, F.cutoff)
    with pytest.raises(ValueError, match="precede final holdout"):
        build_matched_development_manifest(pairs, ALL_ROWS, F.cutoff, F.cutoff)
    with pytest.raises(ValueError, match="holdout differs from fitted boundary"):
        build_matched_development_manifest(pairs, ALL_ROWS, FINAL, F.cutoff + MICRO)

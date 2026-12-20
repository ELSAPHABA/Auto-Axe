"""Paired development-only comparison; synthetic points, not final holdout scoring."""

from dataclasses import replace
from decimal import ROUND_UP, Decimal, localcontext

import pytest
from test_phase4_weekly_fold import A_ROWS, MICRO, A, B, C, D, E, week
from test_phase4_weekly_research import SERIES

from autoaxe.domain import weekly_model_compare as compare
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_holdout import DevelopmentPlan, fit_development_baseline
from autoaxe.domain.weekly_knn import fit_development_knn
from autoaxe.domain.weekly_model_compare import score_matched_development

_, B_TRAIN = week((3, 6), ("90", "95", "100"))
_, C_TRAIN = week((3, 13), ("110", "105", "100"))
_, D_TRAIN = week((3, 20), ("120", "110", "100"))
_, E_TEST = week((3, 27), ("95", "90", "110"))
V, V_TEST = week((4, 10), ("119", "120", "119"))
H, H_TEST = week((4, 17), ("100", "100", "120"))
PLAN = DevelopmentPlan(H.cutoff, (BaselineWindow(E.cutoff, H.cutoff),))
ANCHORS = (A, B, C, D, E, V, H)
ROWS = (*A_ROWS, *B_TRAIN, *C_TRAIN, *D_TRAIN, *E_TEST, *V_TEST, *H_TEST)
EARLY = V.cutoff + MICRO
FINAL_DEVELOPMENT = V_TEST[2].event_at
TARGET = "MONDAY_CLOSE"


def pair(rows=ROWS, anchors=ANCHORS):
    baseline = fit_development_baseline(SERIES, TARGET, PLAN, anchors, rows)[0]
    knn = fit_development_knn(SERIES, TARGET, PLAN, anchors, rows)[0]
    return baseline, knn


def test_paired_metrics_ignore_pending_and_count_valid_zero_later():
    baseline, knn = pair()
    assert baseline.fit.probability == Decimal("0.25")
    assert [p.probability for p in knn.predictions] == [
        Decimal("0.3333333333333333333333333333333333"),
        Decimal(0),
    ]
    early = score_matched_development(baseline, knn, ROWS, EARLY, H.cutoff)
    assert (early.validation_count, early.mutual_prediction_count, early.scored_count) == (2, 2, 1)
    assert early.pending_target_count == 1
    assert early.baseline.abstained_count == early.knn.abstained_count == 0
    assert (early.baseline.brier_score, early.baseline.accuracy) == (Decimal("0.5625"), Decimal(0))
    assert early.knn.brier_score == Decimal("0.4444444444444444444444444444444445")
    assert early.knn.accuracy == Decimal(0)

    final = score_matched_development(baseline, knn, ROWS[::-1], FINAL_DEVELOPMENT, H.cutoff)
    assert (final.scored_count, final.pending_target_count) == (2, 0)
    assert (final.baseline.brier_score, final.baseline.accuracy) == (
        Decimal("0.3125"),
        Decimal("0.5"),
    )
    assert (final.knn.brier_score, final.knn.accuracy) == (
        Decimal("0.2222222222222222222222222222222222"),
        Decimal("0.5"),
    )
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.rounding = ROUND_UP
        assert score_matched_development(baseline, knn, ROWS, FINAL_DEVELOPMENT, H.cutoff) == final


def test_only_one_model_issues_no_unpaired_score_or_truth_lookup():
    rows = (*A_ROWS, *B_TRAIN, *E_TEST, *V_TEST)
    baseline, knn = pair(rows, (A, B, E, V))
    assert baseline.predictions and not knn.predictions
    score = score_matched_development(baseline, knn, (), FINAL_DEVELOPMENT, H.cutoff)
    assert (score.validation_count, score.mutual_prediction_count, score.scored_count) == (2, 0, 0)
    assert score.pending_target_count == 0
    assert (score.baseline.abstained_count, score.knn.abstained_count) == (0, 2)
    assert score.baseline.brier_score is score.knn.brier_score is None
    assert score.baseline.accuracy is score.knn.accuracy is None


def test_final_holdout_mutation_and_other_targets_stay_out():
    baseline, knn = pair()
    altered = (*ROWS[:-1], replace(H_TEST[2], price=Decimal(1), ref="changed-final-holdout"))
    assert pair(altered) == (baseline, knn)
    prior = score_matched_development(baseline, knn, ROWS, FINAL_DEVELOPMENT, H.cutoff)
    assert score_matched_development(baseline, knn, altered, FINAL_DEVELOPMENT, H.cutoff) == prior
    close_removed = tuple(row for row in ROWS if row != V_TEST[2])
    missing = score_matched_development(baseline, knn, close_removed, FINAL_DEVELOPMENT, H.cutoff)
    assert (missing.scored_count, missing.pending_target_count) == (1, 1)
    assert missing.baseline.brier_score == Decimal("0.5625")


def test_reject_mismatched_cohort_scope_or_full_feature():
    baseline, knn = pair()
    for invalid in (replace(knn, target="MONDAY_GAP"), replace(knn, series_id="other-series")):
        with pytest.raises(ValueError, match="scopes differ"):
            score_matched_development(baseline, invalid, ROWS, FINAL_DEVELOPMENT, H.cutoff)
    for cohort in ((V,), (E, E)):
        with pytest.raises(ValueError, match="cohorts differ"):
            score_matched_development(
                baseline, replace(knn, validation_anchors=cohort), ROWS, FINAL_DEVELOPMENT, H.cutoff
            )
    first, second = knn.predictions
    changed = replace(first, feature=replace(first.feature, price=Decimal(1)))
    with pytest.raises(ValueError, match="features differ between predictions"):
        score_matched_development(
            baseline, replace(knn, predictions=(changed, second)), ROWS, FINAL_DEVELOPMENT, H.cutoff
        )
    altered_evidence = tuple(
        replace(row, price=Decimal(1)) if row == E_TEST[0] else row for row in ROWS
    )
    with pytest.raises(ValueError, match="differs from point-in-time evidence"):
        score_matched_development(baseline, knn, altered_evidence, FINAL_DEVELOPMENT, H.cutoff)


def test_requires_separate_explicit_cut_before_final_holdout():
    baseline, knn = pair()
    for cut in (V.cutoff, H.cutoff, H.cutoff + MICRO):
        with pytest.raises(ValueError, match="precede final holdout"):
            score_matched_development(baseline, knn, ROWS, cut, H.cutoff)
    with pytest.raises(ValueError, match="timezone-aware"):
        score_matched_development(
            baseline, knn, ROWS, FINAL_DEVELOPMENT.replace(tzinfo=None), H.cutoff
        )


def test_only_visible_designated_rows_are_passed_to_truth_resolution(monkeypatch):
    baseline, knn = pair()
    resolve = compare.resolve_weekly_inputs
    observed = []

    def scoped_resolve(friday, series, prediction_cut, score_cut, rows):
        assert series == SERIES and score_cut == EARLY
        assert all(
            row.series_id == SERIES and max(row.available_at, row.ingested_at) <= EARLY
            for row in rows
        )
        observed.append(friday)
        return resolve(friday, series, prediction_cut, score_cut, rows)

    monkeypatch.setattr(compare, "resolve_weekly_inputs", scoped_resolve)
    other = replace(E_TEST[2], series_id="other-series", ref="other-close")
    score = compare.score_matched_development(baseline, knn, (*ROWS, other), EARLY, H.cutoff)
    assert observed == [E.friday, V.friday]
    assert (score.scored_count, score.pending_target_count) == (1, 1)


def test_supplied_holdout_cannot_move_later_than_frozen_boundary():
    baseline, knn = pair()
    assert knn.holdout_start == H.cutoff
    delayed_at = H.cutoff + MICRO
    delayed = tuple(
        replace(row, ingested_at=delayed_at) if row == V_TEST[2] else row for row in ROWS
    )
    before = score_matched_development(baseline, knn, delayed, H.cutoff - MICRO, H.cutoff)
    assert (before.scored_count, before.pending_target_count) == (1, 1)
    with pytest.raises(ValueError, match="holdout differs from fitted boundary"):
        score_matched_development(baseline, knn, delayed, delayed_at, delayed_at + MICRO)


def test_brier_rounds_once_over_exact_stored_probabilities():
    baseline, knn = pair()
    both_non_up = tuple(
        replace(row, price=E_TEST[0].price) if row == E_TEST[2] else row for row in ROWS
    )
    result = score_matched_development(baseline, knn, both_non_up, FINAL_DEVELOPMENT, H.cutoff)
    assert result.scored_count == 2
    assert result.knn.brier_score == Decimal("0.05555555555555555555555555555555554")
    assert result.knn.accuracy == Decimal(1)

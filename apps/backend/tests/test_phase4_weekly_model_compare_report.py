"""Collect exact paired development metrics before the final synthetic holdout."""

from dataclasses import replace
from datetime import timedelta, timezone
from decimal import ROUND_UP, Decimal, localcontext

import pytest
from test_phase4_weekly_model_compare import (
    A_ROWS,
    ANCHORS,
    B_TRAIN,
    C_TRAIN,
    D_TRAIN,
    E_TEST,
    H_TEST,
    MICRO,
    ROWS,
    SERIES,
    TARGET,
    V_TEST,
    A,
    B,
    E,
    H,
    V,
    week,
)

from autoaxe.domain import weekly_model_compare as compare
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_holdout import DevelopmentPlan, fit_development_baseline
from autoaxe.domain.weekly_knn import fit_development_knn
from autoaxe.domain.weekly_model_compare import score_matched_development_report

F, F_TEST = week((4, 24), ("130", "120", "125"))
ALL_ANCHORS = (*ANCHORS, F)
ALL_ROWS = (*ROWS, *F_TEST)
WINDOWS = (BaselineWindow(E.cutoff, V.cutoff), BaselineWindow(V.cutoff, F.cutoff))
EARLY = H.cutoff + MICRO
FINAL = H_TEST[2].event_at


def fitted(rows=ALL_ROWS, anchors=ALL_ANCHORS, windows=WINDOWS):
    plan = DevelopmentPlan(F.cutoff, windows)
    baseline = fit_development_baseline(SERIES, TARGET, plan, anchors, rows)
    knn = fit_development_knn(SERIES, TARGET, plan, anchors, rows)
    return tuple(zip(baseline, knn, strict=True))


def test_report_pools_three_settled_rows_not_unequal_fold_means():
    pairs = fitted()
    assert tuple(pair[0].fit.probability for pair in pairs) == (Decimal(".25"), Decimal(".4"))
    assert tuple(tuple(p.probability for p in knn.predictions) for _, knn in pairs) == (
        (Decimal("0.3333333333333333333333333333333333"),),
        (Decimal(0), Decimal("0.6666666666666666666666666666666667")),
    )
    early = score_matched_development_report(pairs, ALL_ROWS, EARLY, F.cutoff)
    assert tuple(fold.scored_count for fold in early.fold_scores) == (1, 1)
    assert (early.validation_count, early.mutual_prediction_count, early.scored_count) == (3, 3, 2)
    assert early.pending_target_count == 1
    assert early.baseline.brier_score == Decimal(".36125")
    assert early.knn.brier_score == Decimal("0.2222222222222222222222222222222222")
    assert early.baseline.correct_count == early.knn.correct_count == 1

    report = score_matched_development_report(pairs, ALL_ROWS[::-1], FINAL, F.cutoff)
    assert (report.series_id, report.target, report.score_at, report.holdout_start) == (
        SERIES,
        TARGET,
        FINAL,
        F.cutoff,
    )
    assert tuple(fold.scored_count for fold in report.fold_scores) == (1, 2)
    assert (report.validation_count, report.mutual_prediction_count, report.scored_count) == (
        3,
        3,
        3,
    )
    assert report.pending_target_count == 0
    assert report.baseline.abstained_count == report.knn.abstained_count == 0
    # E rises, V is flat, H rises. Constant losses .5625, .16 and .36.
    assert report.baseline.brier_score == Decimal("0.3608333333333333333333333333333333")
    assert report.knn.brier_score == Decimal("0.1851851851851851851851851851851852")
    assert (report.baseline.correct_count, report.knn.correct_count) == (1, 2)
    assert report.baseline.accuracy == Decimal("0.3333333333333333333333333333333333")
    assert report.knn.accuracy == Decimal("0.6666666666666666666666666666666667")
    assert fitted() == pairs


def test_report_rounds_once_across_original_probabilities():
    pairs = fitted()
    # Frozen KNN p=(stored 1/3, 0, stored 2/3), held-out y=(1, 1, 0).
    corrected = tuple(
        replace(row, price=Decimal(125))
        if row == V_TEST[2]
        else replace(row, price=H_TEST[0].price)
        if row == H_TEST[2]
        else row
        for row in ALL_ROWS
    )
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.rounding = ROUND_UP
        report = score_matched_development_report(pairs, corrected[::-1], FINAL, F.cutoff)
    assert report.scored_count == 3
    # Reweighting already-rounded fold means gives a different last digit (…6296).
    assert report.knn.brier_score == Decimal("0.6296296296296296296296296296296297")


def test_pending_and_model_abstentions_do_not_share_a_denominator():
    delayed = tuple(
        replace(row, ingested_at=E.cutoff) if row in (C_TRAIN[2], D_TRAIN[2]) else row
        for row in ALL_ROWS
    )
    pairs = fitted(delayed)
    report = score_matched_development_report(pairs, delayed, EARLY, F.cutoff)
    assert tuple(fold.scored_count for fold in report.fold_scores) == (0, 1)
    assert (report.validation_count, report.mutual_prediction_count, report.scored_count) == (
        3,
        2,
        1,
    )
    assert report.pending_target_count == 1
    assert (report.baseline.abstained_count, report.knn.abstained_count) == (0, 1)
    assert report.baseline.brier_score == Decimal(".16") and report.knn.brier_score == 0
    assert report.baseline.accuracy == report.knn.accuracy == 1


def test_no_common_predictions_means_no_truth_lookup_or_zero_metrics(monkeypatch):
    windows = (BaselineWindow(A.cutoff, B.cutoff), WINDOWS[0])
    pairs = fitted((*A_ROWS, *B_TRAIN, *E_TEST), windows=windows)

    def unexpected_lookup(*_args, **_kwargs):
        pytest.fail("model abstentions should not look up outcomes")

    monkeypatch.setattr(compare, "resolve_weekly_inputs", unexpected_lookup)
    report = score_matched_development_report(pairs, (), FINAL, F.cutoff)
    assert (report.validation_count, report.mutual_prediction_count, report.scored_count) == (
        2,
        0,
        0,
    )
    assert report.pending_target_count == 0
    assert (report.baseline.abstained_count, report.knn.abstained_count) == (1, 2)
    assert report.baseline.correct_count == report.knn.correct_count == 0
    assert report.baseline.brier_score is report.knn.brier_score is None
    assert report.baseline.accuracy is report.knn.accuracy is None


def test_one_frozen_holdout_and_strict_common_score_cut_must_precede_truth(monkeypatch):
    pairs = fitted()
    alt = timezone(timedelta(hours=9))
    changed_holdout = (*ROWS, *F_TEST[:2], replace(F_TEST[2], price=Decimal(1)))
    expected = score_matched_development_report(pairs, ROWS, FINAL, F.cutoff)
    assert fitted(changed_holdout) == pairs
    assert (
        score_matched_development_report(
            pairs, changed_holdout, FINAL.astimezone(alt), F.cutoff.astimezone(alt)
        )
        == expected
    )
    assert (
        score_matched_development_report(pairs, ALL_ROWS, F.cutoff - MICRO, F.cutoff).scored_count
        == 3
    )

    def unexpected_lookup(*_args, **_kwargs):
        pytest.fail("the whole report must pass cutoff checks before truth lookup")

    monkeypatch.setattr(compare, "resolve_weekly_inputs", unexpected_lookup)
    for cut in (H.cutoff, F.cutoff, F.cutoff + MICRO):
        with pytest.raises(ValueError, match="precede final holdout"):
            score_matched_development_report(pairs, ALL_ROWS, cut, F.cutoff)
    with pytest.raises(ValueError, match="holdout differs from fitted boundary"):
        score_matched_development_report(pairs, ALL_ROWS, FINAL, F.cutoff + MICRO)
    a, (baseline, knn) = pairs
    bad_second = (baseline, replace(knn, holdout_start=F.cutoff + MICRO))
    with pytest.raises(ValueError, match="holdout differs from fitted boundary"):
        score_matched_development_report((a, bad_second), ALL_ROWS, FINAL, F.cutoff)


def test_report_rejects_reordered_duplicate_overlapping_and_mixed_scope_folds():
    pairs = fitted()
    first, (baseline, knn) = pairs
    (overlapping,) = fitted(windows=(BaselineWindow(E.cutoff + MICRO, F.cutoff),))
    for invalid in (pairs[::-1], (first, first), (first, overlapping)):
        with pytest.raises(ValueError, match="ordered and disjoint"):
            score_matched_development_report(invalid, ALL_ROWS, FINAL, F.cutoff)
    other_series = (replace(baseline, series_id="other"), replace(knn, series_id="other"))
    for mismatch in (other_series, (baseline, replace(knn, target="MONDAY_GAP"))):
        with pytest.raises(ValueError, match="scopes differ"):
            score_matched_development_report((first, mismatch), ALL_ROWS, FINAL, F.cutoff)
    with pytest.raises(ValueError, match="at least one pair"):
        score_matched_development_report((), ALL_ROWS, FINAL, F.cutoff)


def test_same_friday_cannot_be_repeated_in_genuinely_disjoint_windows():
    later = replace(E, cutoff=E.cutoff + MICRO)
    (first,) = fitted(windows=(BaselineWindow(E.cutoff, later.cutoff),))
    (second,) = fitted(
        anchors=tuple(later if anchor == E else anchor for anchor in ALL_ANCHORS),
        windows=(BaselineWindow(later.cutoff, later.cutoff + MICRO),),
    )
    assert first[0].validation_anchors == (E,) and second[0].validation_anchors == (later,)
    with pytest.raises(ValueError, match="duplicate comparison validation week"):
        score_matched_development_report((first, second), ALL_ROWS, FINAL, F.cutoff)

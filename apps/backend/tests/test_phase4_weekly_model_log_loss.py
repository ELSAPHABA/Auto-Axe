"""Synthetic matched-development Log Loss without clipping or holdout scoring."""

from dataclasses import replace
from decimal import ROUND_UP, Decimal, localcontext

import pytest
from test_phase4_weekly_model_compare import (
    A_ROWS,
    B_TRAIN,
    C_TRAIN,
    D_TRAIN,
    E_TEST,
    H_TEST,
    V_TEST,
)
from test_phase4_weekly_model_compare_report import (
    ALL_ROWS,
    EARLY,
    FINAL,
    MICRO,
    WINDOWS,
    A,
    B,
    E,
    F,
    H,
    fitted,
)

from autoaxe.domain import weekly_model_compare as compare
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_model_compare import score_matched_development_log_loss_report
from autoaxe.domain.weekly_model_compare_manifest import (
    build_matched_development_manifest,
    replay_matched_development_manifest,
)

INFINITY = Decimal("Infinity")


def test_finite_log_loss_uses_the_same_shared_rows_and_pools_losses_not_means():
    pairs = fitted()
    early = score_matched_development_log_loss_report(pairs, ALL_ROWS, EARLY, F.cutoff)
    assert (early.validation_count, early.mutual_prediction_count, early.scored_count) == (3, 3, 2)
    assert early.pending_target_count == 1
    assert tuple(fold.scored_count for fold in early.fold_scores) == (1, 1)
    assert early.baseline.log_loss == Decimal("0.9485599924429406510199891696100075")
    assert early.knn.log_loss == Decimal("0.5493061443340548456976226184612629")

    # Independent oracle: -ln(product of true-class confidences) / scored.
    # Baseline confidences .25/.6/.4; KNN stored 1/3, exact 1, stored 2/3.
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.rounding = ROUND_UP
        report = score_matched_development_log_loss_report(pairs, ALL_ROWS[::-1], FINAL, F.cutoff)
    first, second = report.fold_scores
    assert (first.scored_count, second.scored_count, report.scored_count) == (1, 2, 3)
    assert report.pending_target_count == 0
    assert first.baseline.log_loss == Decimal("1.386294361119890618834464242916353")
    assert second.baseline.log_loss == Decimal("0.7135581778200728741945206540358365")
    assert first.knn.log_loss == Decimal("1.098612288668109691395245236922526")
    assert second.knn.log_loss == Decimal("0.2027325540540821909890065577321745")
    assert report.baseline.log_loss == Decimal("0.9378035722533454557411685169960087")
    assert report.knn.log_loss == Decimal("0.5013591322587580244577527841289583")
    assert report.baseline.unbounded_count == report.knn.unbounded_count == 0
    assert report.baseline.abstained_count == report.knn.abstained_count == 0
    assert fitted() == pairs


def test_one_wrong_knn_endpoint_is_unbounded_in_its_window_and_the_pool_only():
    pairs = fitted()
    correction = replace(
        V_TEST[2], price=V_TEST[0].price + 1, revision=2, ref="up-revision", ingested_at=FINAL
    )
    changed = (*ALL_ROWS, correction)
    assert fitted(changed) == pairs
    assert score_matched_development_log_loss_report(
        pairs, changed, FINAL - MICRO, F.cutoff
    ) == score_matched_development_log_loss_report(pairs, ALL_ROWS, FINAL - MICRO, F.cutoff)
    report = score_matched_development_log_loss_report(pairs, changed, FINAL, F.cutoff)
    first, second = report.fold_scores
    assert (first.scored_count, second.scored_count, report.scored_count) == (1, 2, 3)
    assert first.knn.unbounded_count == 0 and first.knn.log_loss is not None
    assert first.knn.log_loss.is_finite()
    assert second.knn.log_loss == report.knn.log_loss == INFINITY
    assert second.knn.unbounded_count == report.knn.unbounded_count == 1
    assert report.baseline.unbounded_count == 0
    assert report.baseline.log_loss is not None and report.baseline.log_loss.is_finite()


@pytest.mark.parametrize(("probability", "actual"), [(0, 0), (1, 1), (0, 1), (1, 0)])
def test_true_and_false_exact_endpoints_for_both_real_fitted_models(probability, actual):
    training = tuple(
        row
        for week in (A_ROWS, B_TRAIN, C_TRAIN, D_TRAIN)
        for row in (*week[:2], replace(week[2], price=week[0].price + probability))
    )
    rows = (*training, *E_TEST[:2], replace(E_TEST[2], price=E_TEST[0].price + actual))
    pairs = fitted(rows, windows=(WINDOWS[0],))
    ((baseline, knn),) = pairs
    assert baseline.predictions[0].probability == knn.predictions[0].probability == probability
    report = score_matched_development_log_loss_report(pairs, rows, FINAL, F.cutoff)
    assert report.scored_count == 1 and report.pending_target_count == 0
    expected = Decimal(0) if probability == actual else INFINITY
    for aggregation in (report, report.fold_scores[0]):
        for model in (aggregation.baseline, aggregation.knn):
            assert model.log_loss == expected
            assert model.unbounded_count == int(probability != actual)
            assert model.abstained_count == 0


def test_pending_and_model_abstention_are_excluded_from_the_shared_loss_count():
    delayed = tuple(
        replace(row, ingested_at=E.cutoff) if row in (C_TRAIN[2], D_TRAIN[2]) else row
        for row in ALL_ROWS
    )
    report = score_matched_development_log_loss_report(fitted(delayed), delayed, EARLY, F.cutoff)
    assert (report.validation_count, report.mutual_prediction_count, report.scored_count) == (
        3,
        2,
        1,
    )
    assert report.pending_target_count == 1
    assert (report.baseline.abstained_count, report.knn.abstained_count) == (0, 1)
    assert report.fold_scores[0].baseline.log_loss is report.fold_scores[0].knn.log_loss is None
    assert report.baseline.log_loss == Decimal("0.5108256237659906832055140963036619")
    assert report.knn.log_loss == 0 and report.knn.unbounded_count == 0


def test_empty_outcomes_and_no_common_predictions_are_not_zero_loss(monkeypatch):
    friday_facts = (E_TEST[0], V_TEST[0], H_TEST[0])
    pending = score_matched_development_log_loss_report(fitted(), friday_facts, FINAL, F.cutoff)
    assert (
        pending.mutual_prediction_count,
        pending.scored_count,
        pending.pending_target_count,
    ) == (3, 0, 3)
    assert pending.baseline.log_loss is pending.knn.log_loss is None
    assert pending.baseline.unbounded_count == pending.knn.unbounded_count == 0

    windows = (BaselineWindow(A.cutoff, B.cutoff), WINDOWS[0])
    pairs = fitted((*A_ROWS, *B_TRAIN, *E_TEST), windows=windows)

    def unexpected_lookup(*_args, **_kwargs):
        pytest.fail("no common predictions: nothing to read")

    monkeypatch.setattr(compare, "resolve_weekly_inputs", unexpected_lookup)
    report = score_matched_development_log_loss_report(pairs, (), FINAL, F.cutoff)
    assert (report.validation_count, report.mutual_prediction_count, report.scored_count) == (
        2,
        0,
        0,
    )
    assert report.pending_target_count == 0
    assert (report.baseline.abstained_count, report.knn.abstained_count) == (1, 2)
    assert report.baseline.unbounded_count == report.knn.unbounded_count == 0
    assert report.baseline.log_loss is report.knn.log_loss is None


@pytest.mark.parametrize("actual", [0, 1])
def test_frozen_near_endpoints_are_finite_and_not_clipped_or_rounded_to_zero(actual):
    # Precision witnesses use supplied frozen probabilities, not realistic fitting sizes.
    tiny = Decimal("1e-110")
    almost_one = Decimal("0." + "9" * 110)
    ((baseline, knn),) = fitted(windows=(WINDOWS[0],))
    baseline = replace(
        baseline,
        fit=replace(baseline.fit, probability=almost_one),
        predictions=(replace(baseline.predictions[0], probability=almost_one),),
    )
    knn = replace(knn, predictions=(replace(knn.predictions[0], probability=tiny),))
    rows = (*E_TEST[:2], replace(E_TEST[2], price=E_TEST[0].price + actual))
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.rounding = ROUND_UP
        report = score_matched_development_log_loss_report(
            ((baseline, knn),), rows, FINAL, F.cutoff
        )
    large = Decimal("253.2843602293450252419790600152801")
    expected = (tiny, large) if actual else (large, tiny)
    assert (report.baseline.log_loss, report.knn.log_loss) == expected
    assert report.scored_count == 1
    assert report.baseline.unbounded_count == report.knn.unbounded_count == 0


def test_original_comparison_cut_and_holdout_checks_remain_before_scoring(monkeypatch):
    pairs = fitted()

    def unexpected_lookup(*_args, **_kwargs):
        pytest.fail("invalid cut or holdout must fail before truth lookup")

    monkeypatch.setattr(compare, "resolve_weekly_inputs", unexpected_lookup)
    for cut in (H.cutoff, F.cutoff, F.cutoff + MICRO):
        with pytest.raises(ValueError, match="precede final holdout"):
            score_matched_development_log_loss_report(pairs, ALL_ROWS, cut, F.cutoff)
    with pytest.raises(ValueError, match="holdout differs from fitted boundary"):
        score_matched_development_log_loss_report(pairs, ALL_ROWS, FINAL, F.cutoff + MICRO)
    first, (baseline, knn) = pairs
    with pytest.raises(ValueError, match="holdout differs from fitted boundary"):
        invalid = (first, (baseline, replace(knn, holdout_start=F.cutoff + MICRO)))
        score_matched_development_log_loss_report(invalid, ALL_ROWS, FINAL, F.cutoff)


def test_s14_v1_manifest_keeps_the_clean_pre_log_loss_bytes():
    pairs = fitted()
    score_matched_development_log_loss_report(pairs, ALL_ROWS, FINAL, F.cutoff)
    artifact = build_matched_development_manifest(pairs, ALL_ROWS, FINAL, F.cutoff)
    # Exact S14 digest at the pre-S15 618e1ba baseline, not generated by this test.
    trusted = "62428584465d268c6c371a58a555b4e7e83e2c1130e0d5b796084877c6b852eb"
    assert artifact.sha256 == trusted and len(artifact.canonical_json.encode("utf-8")) == 7607
    assert "log_loss" not in artifact.canonical_json
    assert (
        replay_matched_development_manifest(artifact, trusted, pairs, ALL_ROWS, FINAL, F.cutoff)
        == artifact
    )

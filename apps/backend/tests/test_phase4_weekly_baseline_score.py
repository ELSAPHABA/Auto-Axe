"""Synthetic held-out scoring with explicit label visibility, never a model refit."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, localcontext

import pytest
from test_phase4_weekly_fold import A_ROWS, B_ROWS, C_ROWS, D_ROWS, E_ROWS, MICRO, A, B, C, D, E
from test_phase4_weekly_research import SERIES

from autoaxe.domain.weekly_baseline import BaselineWindow, walk_forward_baseline
from autoaxe.domain.weekly_baseline_score import score_baseline_fold

END = E.cutoff + timedelta(days=1)
TRAIN = (*A_ROWS, *B_ROWS, *C_ROWS, *D_ROWS)
CLOSE = E_ROWS[2]


def forecast(rows=E_ROWS):
    return walk_forward_baseline(
        SERIES, "MONDAY_CLOSE", (A, B, C, D, E), (*TRAIN, *rows), (BaselineWindow(E.cutoff, END),)
    )[0]


def test_distinct_scoring_cut_changes_metrics_not_past_prediction():
    delayed = replace(CLOSE, ingested_at=CLOSE.event_at + MICRO)
    amended = replace(
        delayed,
        ref="corrected-monday-close",
        price=Decimal("80"),
        revision=2,
        ingested_at=delayed.ingested_at + MICRO,
    )
    rows = (*E_ROWS[:2], delayed, amended)
    fold = forecast()
    assert fold == forecast(rows)
    assert fold.fit.probability == Decimal("0.75")

    pending = score_baseline_fold(fold, rows, delayed.ingested_at - MICRO)
    assert (pending.validation_count, pending.scored_count, pending.unknown_target_count) == (
        1,
        0,
        1,
    )
    assert pending.abstained_count == 0
    assert pending.brier_score is pending.accuracy is None

    with localcontext() as ctx:
        ctx.prec = 2
        known = score_baseline_fold(fold, rows, delayed.ingested_at)
    assert (known.scored_count, known.unknown_target_count, known.abstained_count) == (1, 0, 0)
    assert (known.brier_score, known.accuracy) == (Decimal("0.0625"), Decimal("1"))
    corrected = score_baseline_fold(fold, rows[::-1], amended.ingested_at)
    assert (corrected.brier_score, corrected.accuracy) == (Decimal("0.5625"), Decimal("0"))
    assert score_baseline_fold(fold, rows[::-1], delayed.ingested_at) == known
    assert fold == forecast() and fold.predictions[0].probability == Decimal("0.75")


def test_missing_or_wrong_target_is_not_a_negative_result():
    fold = forecast()
    provisional = replace(CLOSE, revision=2, final=False)
    for rows in (
        E_ROWS[:2],
        (*E_ROWS[:2], replace(CLOSE, series_id="other-series")),
        (*E_ROWS, provisional),
        (*E_ROWS[:2], replace(CLOSE, generation="different-generation")),
    ):
        score = score_baseline_fold(fold, rows, CLOSE.event_at)
        assert (score.scored_count, score.unknown_target_count, score.abstained_count) == (0, 1, 0)
        assert score.brier_score is score.accuracy is None


def test_frozen_friday_replay_and_explicit_boundary():
    fold = forecast()
    late_friday = replace(
        E_ROWS[0],
        revision=2,
        ref="late-friday",
        price=Decimal("1000"),
        available_at=E.cutoff + MICRO,
    )
    expected = score_baseline_fold(fold, E_ROWS, CLOSE.event_at)
    assert score_baseline_fold(fold, (*E_ROWS, late_friday), CLOSE.event_at) == expected
    changed = (replace(E_ROWS[0], price=Decimal("3")), *E_ROWS[1:])
    for rows in (changed, E_ROWS[1:]):
        with pytest.raises(ValueError, match="frozen Friday feature differs"):
            score_baseline_fold(fold, rows, CLOSE.event_at)
    with pytest.raises(ValueError, match="scoring cut must follow"):
        score_baseline_fold(fold, E_ROWS, E.cutoff)
    with pytest.raises(ValueError, match="timezone-aware"):
        score_baseline_fold(fold, E_ROWS, CLOSE.event_at.replace(tzinfo=None))


def test_empty_fit_abstains_without_looking_up_held_out_outcome():
    fold = walk_forward_baseline(
        SERIES, "MONDAY_CLOSE", (E,), E_ROWS, (BaselineWindow(E.cutoff, END),)
    )[0]
    score = score_baseline_fold(fold, (), CLOSE.event_at)
    assert (score.validation_count, score.scored_count, score.unknown_target_count) == (1, 0, 0)
    assert score.abstained_count == 1
    assert score.brier_score is score.accuracy is None


def test_compact_aggregate_includes_valid_zero_and_tie_is_non_up():
    fold = walk_forward_baseline(
        SERIES,
        "MONDAY_CLOSE",
        (A, B, D, E),
        (*A_ROWS, *B_ROWS, D_ROWS[0], E_ROWS[0]),
        (BaselineWindow(D.cutoff, END),),
    )[0]
    assert fold.fit.probability == Decimal("0.5")
    up = (*D_ROWS, *E_ROWS)
    flat = (*up[:-1], replace(CLOSE, price=Decimal("100")))
    before = score_baseline_fold(fold, flat, E.cutoff + MICRO)
    assert (before.scored_count, before.unknown_target_count, before.abstained_count) == (1, 1, 0)
    assert (before.brier_score, before.accuracy) == (Decimal("0.25"), Decimal("0"))
    assert score_baseline_fold(fold, up, CLOSE.event_at).accuracy == Decimal("0")
    score = score_baseline_fold(fold, flat, CLOSE.event_at)
    assert (score.validation_count, score.scored_count, score.unknown_target_count) == (2, 2, 0)
    assert (score.brier_score, score.accuracy) == (Decimal("0.25"), Decimal("0.5"))


def test_do_not_score_mixed_scopes_or_missing_predictions():
    fold = forecast()
    prediction = fold.predictions[0]
    for invalid in (
        (),
        (prediction, prediction),
        (replace(prediction, series_id="other-series"),),
        (replace(prediction, target="MONDAY_GAP"),),
        (replace(prediction, fit_at=E.cutoff - MICRO),),
        (replace(prediction, probability=Decimal("0.9")),),
    ):
        with pytest.raises(ValueError, match="invalid held-out predictions"):
            score_baseline_fold(replace(fold, predictions=invalid), E_ROWS, CLOSE.event_at)

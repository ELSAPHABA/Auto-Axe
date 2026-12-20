"""Synthetic micro-averaging across disjoint, frozen validation folds."""

from dataclasses import replace
from decimal import ROUND_UP, Decimal, localcontext

import pytest
from test_phase4_weekly_fold import (
    A_ROWS,
    ANCHORS,
    B_ROWS,
    C_ROWS,
    D_ROWS,
    E_ROWS,
    MICRO,
    A,
    B,
    C,
    D,
    E,
)
from test_phase4_weekly_research import SERIES

from autoaxe.domain.weekly_baseline import BaselineWindow, walk_forward_baseline
from autoaxe.domain.weekly_baseline_report import score_walk_forward_report
from autoaxe.domain.weekly_baseline_score import score_baseline_fold

EARLY_CUT = E_ROWS[2].event_at
LATE_CUT = EARLY_CUT + MICRO
ROWS = (
    *A_ROWS[:2],
    replace(A_ROWS[2], price=Decimal("110")),
    *B_ROWS[:2],
    replace(B_ROWS[2], price=Decimal("90")),
    *C_ROWS,
    *D_ROWS[:2],
    replace(D_ROWS[2], price=Decimal("100")),
    *E_ROWS[:2],
    replace(E_ROWS[2], price=Decimal("90"), ingested_at=LATE_CUT),
)
WINDOWS = (
    BaselineWindow(A.cutoff, B.cutoff),
    BaselineWindow(B.cutoff, C.cutoff),
    BaselineWindow(C.cutoff, E.cutoff + MICRO),
)


def fits():
    return walk_forward_baseline(SERIES, "MONDAY_CLOSE", ANCHORS, ROWS, WINDOWS)


def test_report_pools_unequal_scored_counts_and_keeps_exclusions_distinct():
    folds = fits()
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.rounding = ROUND_UP
        early = score_walk_forward_report(folds, ROWS, EARLY_CUT)
    assert (early.series_id, early.target, early.score_at) == (SERIES, "MONDAY_CLOSE", EARLY_CUT)
    assert early.fold_scores == tuple(score_baseline_fold(f, ROWS, EARLY_CUT) for f in folds)
    assert tuple(score.scored_count for score in early.fold_scores) == (0, 1, 2)
    assert (early.validation_count, early.scored_count, early.unknown_target_count) == (5, 3, 1)
    assert (early.abstained_count, early.correct_count) == (1, 1)
    # Sum of per-row losses is 1 + .25 + .25, not 3 times a fold-level mean.
    assert early.brier_score == Decimal("0.5")
    assert early.accuracy == Decimal("0.3333333333333333333333333333333333")

    late = score_walk_forward_report(folds, ROWS[::-1], LATE_CUT)
    assert (late.validation_count, late.scored_count, late.unknown_target_count) == (5, 4, 0)
    assert (late.abstained_count, late.correct_count) == (1, 2)
    assert (late.brier_score, late.accuracy) == (Decimal("0.4375"), Decimal("0.5"))
    assert folds == fits()
    assert early == score_walk_forward_report(folds, ROWS[::-1], EARLY_CUT)


def test_no_scored_rows_is_not_a_zero_metric():
    early = score_walk_forward_report(fits()[:2], B_ROWS[:1], EARLY_CUT)
    assert (early.validation_count, early.scored_count, early.unknown_target_count) == (2, 0, 1)
    assert (early.abstained_count, early.correct_count) == (1, 0)
    assert early.brier_score is early.accuracy is None


def test_report_scope_and_windows_are_checked_before_scoring():
    a, b, c = fits()
    with pytest.raises(ValueError, match="at least one fold"):
        score_walk_forward_report((), ROWS, EARLY_CUT)
    for changed in (replace(b, series_id="other-series"), replace(b, target="MONDAY_GAP")):
        with pytest.raises(ValueError, match="single series and target"):
            score_walk_forward_report((a, changed, c), ROWS, EARLY_CUT)
    for invalid in ((b, a), (a, a), (a, replace(b, window=WINDOWS[0]), c)):
        with pytest.raises(ValueError, match="ordered and disjoint"):
            score_walk_forward_report(invalid, ROWS, EARLY_CUT)
    with pytest.raises(ValueError, match="scoring cut must follow"):
        score_walk_forward_report((a, b, c), ROWS, E.cutoff)


def test_same_friday_cannot_appear_at_two_cuts_in_disjoint_windows():
    next_anchor = replace(D, cutoff=D.cutoff + MICRO)
    (first,) = walk_forward_baseline(
        SERIES, "MONDAY_CLOSE", (D,), D_ROWS, (BaselineWindow(D.cutoff, next_anchor.cutoff),)
    )
    (second,) = walk_forward_baseline(
        SERIES,
        "MONDAY_CLOSE",
        (next_anchor,),
        D_ROWS,
        (BaselineWindow(next_anchor.cutoff, next_anchor.cutoff + MICRO),),
    )
    assert first.validation_anchors == (D,) and second.validation_anchors == (next_anchor,)
    with pytest.raises(ValueError, match="duplicate baseline report validation week"):
        score_walk_forward_report((first, second), D_ROWS, EARLY_CUT)

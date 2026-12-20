"""Synthetic final holdout boundary; no model or holdout scoring."""

from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal

import pytest
from test_phase4_weekly_baseline import A_ROWS, ANCHORS, B_ROWS, C_ROWS, D_ROWS, E_ROWS, C, D, E
from test_phase4_weekly_research import SERIES

from autoaxe.domain.weekly_baseline import BaselineWindow, walk_forward_baseline
from autoaxe.domain.weekly_holdout import DevelopmentPlan, fit_development_baseline
from autoaxe.domain.weekly_research import Target

MICRO = timedelta(microseconds=1)
TARGET: Target = "MONDAY_CLOSE"
DEV_ANCHORS = ANCHORS[:-1]
DEV_ROWS = (*A_ROWS, *B_ROWS, *C_ROWS, *D_ROWS)
WINDOWS = (BaselineWindow(C.cutoff, D.cutoff), BaselineWindow(D.cutoff, E.cutoff))
PLAN = DevelopmentPlan(E.cutoff, WINDOWS)


def test_adjacent_development_windows_end_at_holdout_start():
    boundary = E.cutoff.astimezone(timezone(timedelta(hours=9)))
    plan = DevelopmentPlan(boundary, WINDOWS)
    assert plan.holdout_start == E.cutoff
    first, second = fit_development_baseline(SERIES, TARGET, plan, ANCHORS, (*DEV_ROWS, *E_ROWS))
    assert (first.fit.train_count, first.fit.up_count) == (2, 1)
    assert (second.fit.train_count, second.fit.up_count) == (3, 2)
    assert first.validation_anchors == (C,)
    assert second.validation_anchors == (D,)
    assert first.predictions[0].anchor == C
    assert second.predictions[0].anchor == D


@pytest.mark.parametrize("start", [D.cutoff, E.cutoff])
def test_a_development_window_may_not_cross_into_holdout(start):
    with pytest.raises(ValueError, match="precede the final holdout"):
        DevelopmentPlan(E.cutoff, (BaselineWindow(start, E.cutoff + MICRO),))


def test_holdout_price_changes_and_removal_do_not_change_development():
    expected = walk_forward_baseline(SERIES, TARGET, DEV_ANCHORS, DEV_ROWS, WINDOWS)
    assert fit_development_baseline(SERIES, TARGET, PLAN, DEV_ANCHORS, DEV_ROWS) == expected
    modified = replace(E_ROWS[0], price=Decimal("999"), ref="fixture-holdout-change")
    rows = (*DEV_ROWS, *E_ROWS, modified)  # Conflicting holdout revision is never considered.
    assert fit_development_baseline(SERIES, TARGET, PLAN, ANCHORS[::-1], rows[::-1]) == expected


def test_holdout_inputs_are_not_passed_to_the_development_fitter(monkeypatch):
    def inspect(series_id, target, anchors, rows, windows):
        assert anchors == DEV_ANCHORS
        assert rows == DEV_ROWS
        return walk_forward_baseline(series_id, target, anchors, rows, windows)

    monkeypatch.setattr("autoaxe.domain.weekly_holdout.walk_forward_baseline", inspect)
    visible_at_boundary = replace(B_ROWS[2], revision=2, available_at=E.cutoff)
    ingested_at_boundary = replace(B_ROWS[2], revision=3, ingested_at=E.cutoff)
    rows = (*DEV_ROWS, visible_at_boundary, ingested_at_boundary, *E_ROWS)
    assert len(fit_development_baseline(SERIES, TARGET, PLAN, ANCHORS, rows)) == 2


def test_duplicate_development_weeks_are_rejected_but_holdout_duplicates_are_out_of_scope():
    expected = fit_development_baseline(SERIES, TARGET, PLAN, DEV_ANCHORS, DEV_ROWS)
    assert (
        fit_development_baseline(SERIES, TARGET, PLAN, (*ANCHORS, E), (*DEV_ROWS, *E_ROWS))
        == expected
    )
    with pytest.raises(ValueError, match="duplicate weekly anchor"):
        fit_development_baseline(SERIES, TARGET, PLAN, (*ANCHORS, D), DEV_ROWS)


def test_holdout_start_requires_an_aware_clock():
    with pytest.raises(ValueError, match="timezone-aware"):
        DevelopmentPlan(E.cutoff.replace(tzinfo=None), WINDOWS)

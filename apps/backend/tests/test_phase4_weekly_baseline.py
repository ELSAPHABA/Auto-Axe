"""Offline constant-prevalence fits must never see their own validation labels."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import ROUND_UP, Decimal, localcontext

import pytest
from test_phase4_weekly_research import SERIES, fix

from autoaxe.domain.weekly_baseline import BaselineFit, BaselineWindow, walk_forward_baseline
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

MICRO = timedelta(microseconds=1)


def week(month: int, day: int, close: str) -> tuple[WeeklyAnchor, tuple[PriceFix, ...]]:
    friday = date(2026, month, day)
    fri_session = bounds(friday, XNYS_VERSION)
    mon_session = bounds(friday + timedelta(days=3), XNYS_VERSION)
    assert fri_session is not None and mon_session is not None
    anchor = WeeklyAnchor(friday, fri_session[1])
    return anchor, (
        fix(f"{friday}-fri", anchor.cutoff, "100"),
        fix(f"{friday}-open", mon_session[0], "100"),
        fix(f"{friday}-close", mon_session[1], close),
    )


A, A_ROWS = week(2, 27, "110")
B, B_ROWS = week(3, 6, "90")
C, C_ROWS = week(3, 13, "120")
D, D_ROWS = week(3, 20, "110")
E, E_ROWS = week(3, 27, "90")
ANCHORS = (A, B, C, D, E)
FIRST = BaselineWindow(D.cutoff, E.cutoff)
SECOND = BaselineWindow(E.cutoff, E.cutoff + MICRO)


def test_historical_refits_never_see_a_label_at_their_own_cutoff():
    late_close = replace(C_ROWS[2], ingested_at=D.cutoff)
    rows = (*A_ROWS, *B_ROWS, *C_ROWS[:2], late_close, *D_ROWS, *E_ROWS)
    first, second = walk_forward_baseline(SERIES, "MONDAY_CLOSE", ANCHORS, rows, (FIRST, SECOND))
    assert first.fit == BaselineFit(2, 1, Decimal("0.5"), None)
    assert second.fit == BaselineFit(4, 3, Decimal("0.75"), None)
    assert first.validation_anchors == (D,) and second.validation_anchors == (E,)
    prediction = first.predictions[0]
    assert prediction.series_id == SERIES and prediction.target == "MONDAY_CLOSE"
    assert prediction.anchor == D and prediction.feature == D_ROWS[0]
    assert prediction.fit_at == D.cutoff and prediction.validation_end == E.cutoff
    assert prediction.probability == Decimal("0.5") and not hasattr(prediction, "label")
    assert second.predictions[0].anchor == E
    assert second.predictions[0].probability == Decimal("0.75")

    # The changed outcome is held out of the first fit, but known by the next fit.
    changed_outcome = replace(D_ROWS[2], price=Decimal("90"))
    changed = (*A_ROWS, *B_ROWS, *C_ROWS[:2], late_close, *D_ROWS[:2], changed_outcome, *E_ROWS)
    repeated_first, new_second = walk_forward_baseline(
        SERIES, "MONDAY_CLOSE", ANCHORS, changed, (FIRST, SECOND)
    )
    assert repeated_first == first
    assert new_second.fit == BaselineFit(4, 2, Decimal("0.5"), None)
    assert (first, second) == walk_forward_baseline(
        SERIES, "MONDAY_CLOSE", ANCHORS[::-1], rows[::-1], (FIRST, SECOND)
    )


def test_no_history_abstains_without_losing_validation_anchor():
    (fold,) = walk_forward_baseline(SERIES, "MONDAY_CLOSE", (D,), D_ROWS, (FIRST,))
    assert fold.fit == BaselineFit(0, 0, None, "no_training_rows")
    assert fold.validation_anchors == (D,)
    assert fold.predictions == ()


def test_probability_is_deterministic_in_other_decimal_contexts():
    zero_close = replace(C_ROWS[2], price=Decimal("100"))
    rows = (*A_ROWS, *B_ROWS, *C_ROWS[:2], zero_close, *D_ROWS)
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.rounding = ROUND_UP
        (fold,) = walk_forward_baseline(SERIES, "MONDAY_CLOSE", ANCHORS, rows, (FIRST,))
    expected = Decimal("0.3333333333333333333333333333333333")
    assert fold.fit == BaselineFit(3, 1, expected, None)
    assert fold.predictions[0].probability == expected


@pytest.mark.parametrize("close,probability", [("100", "0"), ("110", "1")])
def test_endpoint_probabilities_are_not_abstentions(close: str, probability: str):
    rows = (*A_ROWS[:2], replace(A_ROWS[2], price=Decimal(close)), *D_ROWS)
    (fold,) = walk_forward_baseline(SERIES, "MONDAY_CLOSE", (A, D), rows, (FIRST,))
    assert fold.fit.probability == Decimal(probability)
    assert fold.fit.abstention is None
    assert fold.predictions[0].probability == Decimal(probability)


def test_invalid_and_overlapping_windows_are_rejected():
    with pytest.raises(ValueError, match="invalid baseline validation window"):
        BaselineWindow(D.cutoff, D.cutoff)
    with pytest.raises(ValueError, match="timezone-aware"):
        BaselineWindow(D.cutoff.replace(tzinfo=None), E.cutoff)
    overlap = BaselineWindow(D.cutoff + MICRO, E.cutoff + MICRO)
    for windows in ((FIRST, overlap), (SECOND, FIRST)):
        with pytest.raises(ValueError, match="ordered and disjoint"):
            walk_forward_baseline(SERIES, "MONDAY_CLOSE", ANCHORS, (), windows)

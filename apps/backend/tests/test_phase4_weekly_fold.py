"""Chronological synthetic eligibility and exclusive fit-cutoff evidence."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from test_phase4_weekly_research import SERIES, fix

from autoaxe.domain.weekly_fold import WeeklyAnchor, build_weekly_fold
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

MICRO = timedelta(microseconds=1)


def week(day, prices=("100", "90", "110")):
    friday = date(2026, *day)
    session = bounds(friday, XNYS_VERSION)
    monday = bounds(friday + timedelta(days=3), XNYS_VERSION)
    assert session is not None and monday is not None
    anchor = WeeklyAnchor(friday, session[1])
    fixes = tuple(
        fix(f"{friday}-{suffix}", stamp, value)
        for suffix, stamp, value in zip(
            ("fri", "open", "close"), (anchor.cutoff, *monday), prices, strict=True
        )
    )
    return anchor, fixes


A, A_ROWS = week((2, 27), ("100", "90", "100"))
B, B_ROWS = week((3, 6))
C, C_ROWS = week((3, 13))
D, D_ROWS = week((3, 20))
E, E_ROWS = week((3, 27))
ANCHORS = (A, B, C, D, E)


@pytest.mark.parametrize(("delay", "admit"), [(-MICRO, True), (timedelta(), False), (MICRO, False)])
def test_fit_cutoff_excludes_equality_only_for_the_affected_target(delay, admit):
    rows = (
        *A_ROWS,
        *B_ROWS,
        *C_ROWS[:2],
        replace(C_ROWS[2], ingested_at=D.cutoff + delay),
        *D_ROWS,
        *E_ROWS,
    )
    close = build_weekly_fold(SERIES, "MONDAY_CLOSE", ANCHORS, rows, D.cutoff, E.cutoff)
    gap = build_weekly_fold(SERIES, "MONDAY_GAP", ANCHORS, rows, D.cutoff, E.cutoff)
    assert tuple(x.anchor for x in close.train) == ((A, B, C) if admit else (A, B))
    assert tuple(x.anchor for x in gap.train) == (A, B, C)
    assert close.train[0].label.return_pct == 0 and not close.train[0].label.up
    assert tuple(x.anchor for x in close.validation) == (D,)
    assert not hasattr(close.validation[0], "label")
    assert all(x.label.known_at < D.cutoff for x in close.train)
    assert close == build_weekly_fold(
        SERIES, "MONDAY_CLOSE", ANCHORS[::-1], rows[::-1], D.cutoff, E.cutoff
    )


def test_late_revisions_do_not_shadow_historical_visible_labels_or_features():
    rows = (*A_ROWS, *B_ROWS, *C_ROWS, *D_ROWS)
    expected = build_weekly_fold(SERIES, "MONDAY_CLOSE", ANCHORS, rows, D.cutoff, E.cutoff)
    late_label = replace(B_ROWS[2], ingested_at=D.cutoff, revision=2, final=False)
    late_feature = replace(B_ROWS[0], ingested_at=B.cutoff + MICRO, revision=2, final=False)
    assert expected == build_weekly_fold(
        SERIES, "MONDAY_CLOSE", ANCHORS, (*rows, late_label, late_feature), D.cutoff, E.cutoff
    )
    earlier = replace(late_label, ingested_at=D.cutoff - MICRO)
    changed = build_weekly_fold(
        SERIES, "MONDAY_CLOSE", ANCHORS, (*rows, earlier), D.cutoff, E.cutoff
    )
    assert tuple(x.anchor for x in changed.train) == (A, C)


def test_intraday_label_without_friday_feature_cannot_train_and_holidays_do_not_roll():
    holiday = WeeklyAnchor(date(2026, 4, 3), datetime(2026, 4, 3, 21, tzinfo=UTC))
    rows = (*A_ROWS[1:], *B_ROWS, *D_ROWS)
    fold = build_weekly_fold(
        SERIES, "MONDAY_INTRADAY", (*ANCHORS, holiday), rows, D.cutoff, holiday.cutoff + MICRO
    )
    assert tuple(x.anchor for x in fold.train) == (B,)
    assert tuple(x.anchor for x in fold.validation) == (D,)


def test_duplicate_week_rejects_before_partition_and_naive_clock_is_invalid():
    with pytest.raises(ValueError, match="duplicate weekly anchor"):
        build_weekly_fold(
            SERIES,
            "MONDAY_CLOSE",
            (D, replace(D, cutoff=D.cutoff + MICRO)),
            D_ROWS,
            D.cutoff + MICRO,
            E.cutoff,
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        build_weekly_fold(
            SERIES, "MONDAY_CLOSE", ANCHORS, (), D.cutoff.replace(tzinfo=None), E.cutoff
        )
    with pytest.raises(ValueError, match="invalid weekly fold"):
        build_weekly_fold(SERIES, "MONDAY_CLOSE", ANCHORS, (), D.cutoff, D.cutoff)

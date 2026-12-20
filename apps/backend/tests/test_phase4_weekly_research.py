"""Synthetic-only point-in-time weekly research acceptance."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from autoaxe.domain.weekly_research import PriceFix, weekly_labels
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

FRI = datetime(2026, 3, 6, 21, tzinfo=UTC)
MON_OPEN = datetime(2026, 3, 9, 13, 30, tzinfo=UTC)
MON_CLOSE = datetime(2026, 3, 9, 20, tzinfo=UTC)
LATE = timedelta(seconds=2)
SERIES = "fixture-series"


def fix(ref: str, when: datetime, price: str) -> PriceFix:
    return PriceFix(SERIES, ref, 1, when, when, when, Decimal(price), "USD", "split", "v1", True)


F = fix("friday-v1", FRI, "100")
OPEN_FIX = fix("monday-open", MON_OPEN, "80")
C = replace(fix("monday-close", MON_CLOSE, "88"), ingested_at=MON_CLOSE + LATE)


def sample(cutoff: datetime, rows: tuple[PriceFix, ...] = (F, OPEN_FIX, C)):
    return weekly_labels(FRI.date(), SERIES, FRI, cutoff, rows)


def test_dst_and_independent_label_boundaries():
    assert bounds(FRI.date(), XNYS_VERSION)[1] == FRI
    assert bounds(MON_OPEN.date(), XNYS_VERSION) == (MON_OPEN, MON_CLOSE)
    assert sample(MON_OPEN - timedelta(milliseconds=1)).labels == ()
    gap = sample(MON_OPEN).labels
    assert [(x.target_id, x.return_pct, x.refs, x.known_at) for x in gap] == [
        ("MONDAY_GAP", Decimal("-20"), (F.ref, OPEN_FIX.ref), MON_OPEN)
    ]
    assert sample(MON_CLOSE + LATE - timedelta(milliseconds=1)).labels == gap
    final = sample(MON_CLOSE + LATE)
    assert final.session_mask == (True,) * 5
    assert [(x.target_id, x.return_pct, x.up) for x in final.labels] == [
        ("MONDAY_CLOSE", Decimal("-12"), False),
        ("MONDAY_GAP", Decimal("-20"), False),
        ("MONDAY_INTRADAY", Decimal("10"), True),
    ]
    assert final.labels[0].known_at == MON_CLOSE + LATE
    assert final.labels[2].refs == (OPEN_FIX.ref, C.ref)
    assert final == sample(MON_CLOSE + LATE, (C, OPEN_FIX, F, OPEN_FIX))


def test_late_revision_never_rewrites_frozen_friday_anchor():
    after = MON_CLOSE + LATE
    amended = replace(F, revision=2, ref="late-friday", available_at=MON_OPEN, price=Decimal("50"))
    newer = replace(C, revision=2, ref="close-v2", available_at=after + LATE, price=Decimal("100"))
    rows = (newer, F, OPEN_FIX, amended, C)
    assert sample(after, rows) == sample(after)
    label = sample(after + LATE, rows).labels[0]
    assert label.refs == (F.ref, newer.ref)
    assert label.return_pct == Decimal(0)
    assert not label.up


def test_no_schedule_time_shortcut_or_fallback_to_provisional_or_other_source():
    late_open = replace(OPEN_FIX, available_at=MON_CLOSE)
    after = MON_CLOSE + LATE
    assert sample(MON_OPEN, (F, late_open, C)).labels == ()
    assert sample(after, (F, late_open, C)).labels[1].known_at == MON_CLOSE
    provisional = replace(C, revision=2, ref="partial-v2", final=False)
    other = replace(C, series_id="fixture-alternative")
    for rows in (
        (F, OPEN_FIX, C, provisional),
        (F, OPEN_FIX, other),
        (F, OPEN_FIX, replace(C, generation="v2")),
    ):
        assert tuple(x.target_id for x in sample(after, rows).labels) == ("MONDAY_GAP",)
    with pytest.raises(ValueError, match="conflicting price revisions"):
        sample(after, (F, OPEN_FIX, C, replace(C, price=Decimal("999"))))


@pytest.mark.parametrize(
    ("friday", "reason", "mask"),
    [
        (date(2026, 4, 3), "target_session_closed", (True, True, True, True, False)),
        (date(2026, 9, 4), "target_session_closed", (True,) * 5),
        (date(2026, 11, 27), "incomplete_feature_week", (True, True, True, False, True)),
    ],
)
def test_closed_sessions_never_roll_forward(friday, reason, mask):
    cutoff = datetime(friday.year, friday.month, friday.day, 22, tzinfo=UTC)
    row = weekly_labels(friday, SERIES, cutoff, cutoff + timedelta(days=6), ())
    assert row.excluded_reason == reason
    assert row.session_mask == mask
    assert row.labels == ()
    if friday.month == 11:
        assert bounds(friday, XNYS_VERSION)[1].hour == 18


@pytest.mark.parametrize("price", ["0", "-1", "NaN", "Infinity"])
def test_invalid_price_cannot_become_a_zero_label(price):
    with pytest.raises(ValueError, match="invalid price fix"):
        fix("bad", FRI, price)

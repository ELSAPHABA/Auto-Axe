"""Development folds of raw Friday-known daily return vectors, with no fitted model."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import pytest
from test_phase4_weekly_correlation import US, _t
from test_phase4_weekly_research import SERIES, fix

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_daily_feature_fold import build_weekly_daily_feature_fold
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan

D = Decimal


def _anchor(day, clock="20:00"):
    t = _t(day, clock)
    return WeeklyAnchor(t.date(), t)


T1, T2, V1, V2, END, HOLD = (
    _anchor("2026-03-06", "21:00"),
    _anchor("2026-03-13"),
    _anchor("2026-03-20"),
    _anchor("2026-03-27"),
    _anchor("2026-04-10"),
    _anchor("2026-04-17"),
)
WINDOW = BaselineWindow(V1.cutoff, END.cutoff)
PLAN = DevelopmentPlan(HOLD.cutoff, (WINDOW,))
# Close vectors physically overlap at each consecutive Friday; Monday closes can
# legitimately serve both an earlier train target and a later week's feature.
QUOTES = (
    ("2026-02-27", "21:00", 100),
    ("2026-03-02", "21:00", 110),
    ("2026-03-03", "21:00", 99),
    ("2026-03-04", "21:00", 99),
    ("2026-03-05", "21:00", 90),
    ("2026-03-06", "21:00", 100),
    ("2026-03-09", "20:00", 88),
    ("2026-03-10", "20:00", 99),
    ("2026-03-11", "20:00", 111),
    ("2026-03-12", "20:00", 115),
    ("2026-03-13", "20:00", 120),
    ("2026-03-16", "20:00", 96),
    ("2026-03-17", "20:00", 98),
    ("2026-03-18", "20:00", 100),
    ("2026-03-19", "20:00", 103),
    ("2026-03-20", "20:00", 102),
    ("2026-03-23", "20:00", 112),
    ("2026-03-24", "20:00", 118),
    ("2026-03-25", "20:00", 121),
    ("2026-03-26", "20:00", 126),
    ("2026-03-27", "20:00", 128),
)
CLOSE = tuple(fix(f"close-{day}", _t(day, clock), str(value)) for day, clock, value in QUOTES)
OPEN = tuple(
    fix(f"open-{day}", _t(day, "13:30"), str(value))
    for day, value in (
        ("2026-03-09", 80),
        ("2026-03-16", 120),
        ("2026-03-23", 108),
        ("2026-03-30", 100),
    )
)
ROWS = (*CLOSE, *OPEN)
ANCHORS = (T1, T2, V1, V2, END, HOLD)


def _fold(rows=ROWS, anchors=ANCHORS, target="MONDAY_CLOSE", plan=PLAN, series=SERIES):
    return build_weekly_daily_feature_fold(
        series_id=series, target=target, plan=plan, anchors=anchors, rows=rows
    )


def _strip(rows, *remove):
    return tuple(r for r in rows if r not in remove)


def _swap(rows, old, new):
    return tuple(new if row == old else row for row in rows)


def _want_x(fixes):
    return tuple(
        Fraction(b.price) / Fraction(a.price) - 1
        for a, b in zip(fixes[:-1], fixes[1:], strict=True)
    )


@pytest.mark.parametrize(
    ("target", "y_values", "refs", "times"),
    [
        (
            "MONDAY_CLOSE",
            ("-12", "-20"),
            ((CLOSE[5], CLOSE[6]), (CLOSE[10], CLOSE[11])),
            (CLOSE[6], CLOSE[11]),
        ),
        (
            "MONDAY_GAP",
            ("-20", "0"),
            ((CLOSE[5], OPEN[0]), (CLOSE[10], OPEN[1])),
            (OPEN[0], OPEN[1]),
        ),
        (
            "MONDAY_INTRADAY",
            ("10", "-20"),
            ((OPEN[0], CLOSE[6]), (OPEN[1], CLOSE[11])),
            (CLOSE[6], CLOSE[11]),
        ),
    ],
)
def test_chronological_full_vectors_and_independent_target_units_exact_sources_and_maturity(
    target, y_values, refs, times
):
    r = _fold(target=target)
    assert (r.series_id, r.target, r.window, r.holdout_start, r.basis) == (
        SERIES,
        target,
        WINDOW,
        HOLD.cutoff,
        (SERIES, "USD", "split", "v1"),
    )
    assert tuple(x.anchor for x in r.train) == (T1, T2)
    assert tuple(x.anchor for x in r.validation) == (V1, V2)
    assert r.dropped == ()
    assert r == _fold(ROWS[::-1], ANCHORS[::-1], target)
    for i, item in enumerate((*r.train, *r.validation)):
        want = CLOSE[i * 5 : i * 5 + 6]
        assert item.feature_fixes == want and item.x == _want_x(want)
        assert len(item.feature_fixes) == 6 and len(item.x) == 5
        assert all(type(value) is Fraction for value in item.x)
        assert all(
            max(q.ingested_at, q.available_at) <= item.anchor.cutoff for q in item.feature_fixes
        )
    assert r.train[0].x == (
        Fraction(1, 10),
        Fraction(-1, 10),
        Fraction(0),
        Fraction(-1, 11),
        Fraction(1, 9),
    )
    for i, item in enumerate(r.train):
        label = item.label
        assert label.target_id == target and label.return_pct == D(y_values[i])
        assert label.up is (D(y_values[i]) > 0)
        assert label.refs == tuple(q.ref for q in refs[i])
        assert label.known_at == times[i].event_at and label.known_at < WINDOW.fit_at


def test_frozen_friday_revision_receipts_survive_a_correction_between_friday_and_fit():
    original = CLOSE[5]
    amended = replace(
        original, revision=2, price=D(200), ref="after-friday", available_at=T1.cutoff + US
    )
    got = _fold((*ROWS, amended), anchors=(T1,), target="MONDAY_CLOSE")
    baseline = _fold(anchors=(T1,), target="MONDAY_CLOSE")
    assert got == baseline
    assert got.train[0].feature_fixes[-1] == original
    assert got.train[0].label.refs[0] == original.ref
    # A slightly later SAME-Friday decision can use it, for both x and the label origin.
    at = T1.cutoff + US
    new_anchor = WeeklyAnchor(T1.friday, at)
    now = _fold((*ROWS, amended), anchors=(new_anchor,), target="MONDAY_CLOSE").train[0]
    assert now.feature_fixes[-1] == amended and now.label.refs[0] == amended.ref
    assert now.label.return_pct == D("-56")
    assert now.x[:-1] == baseline.train[0].x[:-1] and now.x[-1] == Fraction(200, 90) - 1


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
@pytest.mark.parametrize("shift", [-1, 0, 1])
def test_monday_close_target_matures_strictly_before_fit_while_gap_already_knows_its_open(
    clock, shift
):
    close = CLOSE[11]
    rewritten = replace(close, **{clock: WINDOW.fit_at + shift * US})
    data = _swap(ROWS, close, rewritten)
    for target in ("MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"):
        r = _fold(data, (T2,), target)
        ready = target == "MONDAY_GAP" or shift < 0
        if ready:
            assert (len(r.train), r.dropped) == (1, ())
            assert r.train[0].label.known_at == (
                OPEN[1].event_at if target == "MONDAY_GAP" else WINDOW.fit_at - US
            )
        else:
            assert r.train == () and r.basis is None
            assert [(x.anchor, x.split, x.reason, x.day_reasons) for x in r.dropped] == [
                (T2, "TRAIN", "label_unavailable_at_fit", ())
            ]


@pytest.mark.parametrize("which", ["missing", "nonfinal", "basis"])
@pytest.mark.parametrize("anchor,split,index", [(T1, "TRAIN", 3), (V1, "VALIDATION", 13)])
def test_missing_or_discontinuous_middle_close_has_only_adjacent_day_reasons_no_imputed_vector(
    which, anchor, split, index
):
    w = CLOSE[index]
    if which == "missing":
        data = _strip(ROWS, w)
    elif which == "nonfinal":
        data = (*ROWS, replace(w, revision=2, ref="withdrawn-wednesday", final=False))
    else:
        data = _swap(ROWS, w, replace(w, currency="EUR"))
    r = _fold(data, (anchor,))
    assert r.train == r.validation == () and r.basis is None
    (drop,) = r.dropped
    assert (drop.anchor, drop.split, drop.reason) == (anchor, split, "incomplete_features")
    why = (
        ("price_basis_mismatch", "price_basis_mismatch")
        if which == "basis"
        else ("current_close_unavailable", "prior_close_unavailable")
    )
    assert drop.day_reasons == (
        (w.event_at.date(), why[0]),
        ((w.event_at + timedelta(days=1)).date(), why[1]),
    )


def test_an_incomplete_train_feature_never_resolves_even_a_conflicting_future_target():
    # Duplicate closing quotes at the same revision would fail if the Monday
    # target were selected. A missing Wednesday must finish this row first.
    no_wed = _strip(ROWS, CLOSE[3])
    r = _fold((*no_wed, replace(CLOSE[6], ref="conflicting-target")), anchors=(T1,))
    assert r.dropped[0].reason == "incomplete_features" and r.train == ()


@pytest.mark.parametrize(
    ("target", "unneeded"), [("MONDAY_CLOSE", OPEN[0]), ("MONDAY_GAP", CLOSE[6])]
)
def test_a_training_target_does_not_resolve_a_conflicting_but_unused_monday_endpoint(
    target, unneeded
):
    baseline = _fold(anchors=(T1,), target=target)
    assert (
        _fold((*ROWS, replace(unneeded, ref="irrelevant-conflict")), anchors=(T1,), target=target)
        == baseline
    )


def test_intraday_must_match_friday_basis_and_missing_precedes_mismatch():
    data = _swap(
        _swap(ROWS, OPEN[0], replace(OPEN[0], currency="EUR")),
        CLOSE[6],
        replace(CLOSE[6], currency="EUR"),
    )
    r = _fold(data, (T1,), "MONDAY_INTRADAY")
    assert (r.train, r.basis) == ((), None)
    assert [(e.reason, e.day_reasons) for e in r.dropped] == [("label_basis_mismatch", ())]
    half = _strip(data, replace(CLOSE[6], currency="EUR"))
    r2 = _fold(half, (T1,), "MONDAY_INTRADAY")
    assert (r2.dropped[0].reason, r2.dropped[0].day_reasons) == ("label_unavailable_at_fit", ())


def test_same_monday_is_no_validation_label_but_later_is_a_known_next_week_feature():
    ctrl = _fold(anchors=(T1, V1, V2))
    later = CLOSE[16]  # Mar 23, after V1 cutoff but before V2 cutoff
    changed = replace(later, price=D(224), ref="different-monday-close")
    new = _fold(_swap(ROWS, later, changed), anchors=(T1, V1, V2))
    assert new.train == ctrl.train and new.validation[0] == ctrl.validation[0]
    first, second = new.validation
    assert (first.anchor, second.anchor) == (V1, V2)
    assert second.feature_fixes[1] == changed and second.x[0:2] != ctrl.validation[1].x[0:2]
    assert second.x[2:] == ctrl.validation[1].x[2:]
    assert all(
        tuple(f.name for f in fields(v)) == ("anchor", "x", "feature_fixes") for v in new.validation
    )
    # If no later Friday is requested, even mutually conflicting V1 Monday prices are ignored.
    poison = (*ROWS, replace(later, price=D(777)), replace(OPEN[2], price=D(1)))
    assert _fold(poison, (T1, V1)) == _fold(anchors=(T1, V1))


def _april_evidence():
    # Apr 3 itself was Good Friday, so Apr 10's first endpoint is Apr 2 (Thursday).
    prices = ("02", "06", "07", "08", "09", "10", "13", "14", "15", "16", "17")
    return tuple(
        fix("unused-" + day, _t("2026-04-" + day, "20:00"), str(100 + i))
        for i, day in enumerate(prices)
    )


def test_validation_end_and_final_holdout_are_not_materialized_even_when_complete_or_conflicting():
    future = _april_evidence()
    probe = BaselineWindow(END.cutoff, HOLD.cutoff + US)
    alt = DevelopmentPlan(HOLD.cutoff + timedelta(days=10), (probe,))
    ready = _fold((*ROWS, *future), (END, HOLD), plan=alt)
    assert tuple(r.anchor for r in ready.validation) == (END, HOLD)
    ctrl = _fold(anchors=(T1, V1))
    poison = (*future, replace(future[4], price=D(333)), replace(future[-1], price=D(444)))
    assert _fold((*ROWS, *poison), (HOLD, V1, END, T1)) == ctrl
    assert tuple(r.anchor for r in ctrl.validation) == (
        V1,
    )  # Equality at fit is validation, not train.


def test_train_or_validation_basis_is_determined_from_admitted_rows_only():
    # The disjoint V2 vector has a coherent, different generation. A dropped
    # training row must not supply a stale cohort basis.
    data = ROWS
    for fix_ in CLOSE[15:21]:
        data = _swap(data, fix_, replace(fix_, generation="v2"))
    with pytest.raises(ValueError):
        _fold(data, (T1, V2))
    only_valid = _fold(_strip(data, OPEN[0]), (T1, V2), "MONDAY_GAP")
    assert only_valid.train == () and tuple(r.anchor for r in only_valid.validation) == (V2,)
    assert only_valid.dropped[0].reason == "label_unavailable_at_fit"
    assert only_valid.basis == (SERIES, "USD", "split", "v2")
    alone = _fold(data, (V2,))
    assert alone.basis == only_valid.basis


def test_features_may_be_all_zero_without_a_fit_or_probability():
    data = ROWS
    for fix_ in CLOSE[:6]:
        data = _swap(data, fix_, replace(fix_, price=D(100)))
    r = _fold(data, (T1,))
    assert len(r.train) == 1 and r.train[0].x == (Fraction(0),) * 5
    assert tuple(f.name for f in fields(r)) == (
        "series_id",
        "target",
        "window",
        "holdout_start",
        "basis",
        "train",
        "validation",
        "dropped",
    )
    assert tuple(f.name for f in fields(r.train[0])) == ("anchor", "x", "feature_fixes", "label")
    with pytest.raises(FrozenInstanceError):
        r.train[0].x = ()


@pytest.mark.parametrize(
    "kind",
    [
        "invalid_target",
        "zero_windows",
        "multiple_windows",
        "duplicate_anchor",
        "too_many_anchors",
        "too_many_prices",
    ],
)
def test_invalid_contract_is_not_treated_as_an_empty_dataset(kind):
    with pytest.raises(ValueError):
        if kind == "invalid_target":
            _fold(target="NEXT_TRADABLE_DAY")
        elif kind == "zero_windows":
            _fold(plan=DevelopmentPlan(HOLD.cutoff, ()))
        elif kind == "multiple_windows":
            _fold(plan=DevelopmentPlan(HOLD.cutoff, (BaselineWindow(T1.cutoff, V1.cutoff), WINDOW)))
        elif kind == "duplicate_anchor":
            _fold(anchors=(T1, replace(T1, cutoff=T1.cutoff + US)))
        elif kind == "too_many_anchors":
            _fold(anchors=(T1,) * 1025)
        else:
            _fold((CLOSE[0],) * 8193, (T1,))


def test_semantically_identical_timezone_and_order_are_accepted_as_the_same_six_receipts():
    off = timezone(timedelta(hours=9))
    data = tuple(
        replace(
            q,
            event_at=q.event_at.astimezone(off),
            available_at=q.available_at.astimezone(off),
            ingested_at=q.ingested_at.astimezone(off),
        )
        for q in reversed(ROWS)
    )
    assert _fold(data, tuple(reversed(ANCHORS))) == _fold()


def test_holiday_has_five_dated_reasons_without_affecting_another_validation():
    good_friday = _anchor("2026-04-03")
    r = _fold(anchors=(V1, good_friday))
    assert tuple(item.anchor for item in r.validation) == (V1,)
    (drop,) = r.dropped
    assert (drop.anchor, drop.split, drop.reason) == (
        good_friday,
        "VALIDATION",
        "incomplete_features",
    )
    assert drop.day_reasons == tuple(
        (good_friday.friday - timedelta(days=n), "target_session_closed") for n in range(4, -1, -1)
    )


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_late_monday_invalidation_at_fit_cannot_replace_older_mature_label(clock):
    # Select latest visible BEFORE fit, rather than taking latest then filtering.
    v2 = replace(CLOSE[6], ref="late-invalid", revision=2, final=False, **{clock: WINDOW.fit_at})
    baseline = _fold(anchors=(T1,), target="MONDAY_CLOSE")
    assert _fold((*ROWS, v2), (T1,), "MONDAY_CLOSE") == baseline
    visible = replace(v2, **{clock: WINDOW.fit_at - US})
    rejected = _fold((*ROWS, visible), (T1,), "MONDAY_CLOSE")
    assert [r.reason for r in rejected.dropped] == ["label_unavailable_at_fit"]
    assert rejected.train == () and rejected.basis is None


def test_a_midweek_late_fix_must_be_visible_at_friday_not_merely_well_before_model_fit():
    wed = CLOSE[3]
    held = _swap(ROWS, wed, replace(wed, ingested_at=T1.cutoff + US))
    rejected = _fold(held, (T1,))
    assert rejected.train == () and rejected.dropped[0].reason == "incomplete_features"
    accepted = _fold(held, (replace(T1, cutoff=T1.cutoff + US),))
    assert accepted.train[0].x == _want_x(CLOSE[:6])
    receipt = accepted.train[0].feature_fixes[3]
    assert (receipt.ref, receipt.available_at, receipt.ingested_at) == (
        wed.ref,
        wed.available_at,
        T1.cutoff + US,
    )


def test_multiple_drops_stay_chronological_and_never_use_the_cohort_from_heldout_rows():
    # T1 lacks a vector; T2 has a vector but its chosen Monday GAP is absent;
    # V2 lacks a vector and V1 is the only admitted feature-only row.
    data = _strip(ROWS, CLOSE[3], OPEN[1], CLOSE[18])
    r = _fold(data, (HOLD, V2, V1, T2, T1), "MONDAY_GAP")
    assert r.train == () and tuple(v.anchor for v in r.validation) == (V1,)
    assert [(drop.anchor, drop.split, drop.reason) for drop in r.dropped] == [
        (T1, "TRAIN", "incomplete_features"),
        (T2, "TRAIN", "label_unavailable_at_fit"),
        (V2, "VALIDATION", "incomplete_features"),
    ]

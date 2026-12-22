"""Describe mature percentage returns without confusing hit rate with return magnitude."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, ROUND_UP, Context, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction

import pytest
from test_phase4_weekly_correlation import (
    ANCHORS,
    FIT,
    HOLD,
    PLAN,
    SERIES,
    STAMPS,
    US,
    _fix,
    _raw,
    _t,
)

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_return_distribution import summarize_development_return_distribution
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

D = Decimal
THIRD = D("0.3333333333333333333333333333333333")
TWO_THIRDS = D("0.6666666666666666666666666666666667")


def _report(rows, **changes):
    args = dict(series_id=SERIES, target="MONDAY_INTRADAY", plan=PLAN, anchors=ANCHORS, rows=rows)
    return summarize_development_return_distribution(**(args | changes))


def _triple(stamps, suffix, value):
    # Monday open=100 makes its intraday percentage arithmetically equal to
    # value. Preserve tiny differences in this fixture rather than pre-rounding.
    fri, op, cl = stamps
    with localcontext(Context(prec=150, rounding=ROUND_HALF_EVEN)):
        close = D(100) + D(value)
    return (
        _fix(fri, 100, f"f-{suffix}"),
        _fix(op, 100, f"o-{suffix}"),
        _fix(cl, close, f"c-{suffix}"),
    )


def _rows(*values):
    return tuple(row for i, value in enumerate(values) for row in _triple(STAMPS[i], i, value))


def _stat(entry):
    assert type(entry.exact_pct) is Fraction
    assert type(entry.pct) is D
    return entry.exact_pct, entry.pct


def _rate(entry):
    if entry.exact_rate is not None:
        assert type(entry.exact_rate) is Fraction
        assert type(entry.rate) is D
    return entry.count, entry.exact_rate, entry.rate


def test_two_out_of_three_up_can_still_have_negative_mean_and_fifth_percentile():
    r = _report(_rows("1", "1", "-10"))
    assert (r.series_id, r.target, r.window, r.holdout_start, r.n) == (
        SERIES,
        "MONDAY_INTRADAY",
        PLAN.windows[0],
        HOLD,
        3,
    )
    assert _stat(r.mean) == (Fraction(-8, 3), D("-2.666666666666666666666666666666667"))
    assert _stat(r.median) == (Fraction(1), D(1))
    assert _stat(r.p05) == (Fraction(-10), D(-10))
    assert _rate(r.loss) == (1, Fraction(1, 3), THIRD)
    assert _rate(r.flat) == (0, Fraction(0), D(0))
    assert _rate(r.up) == (2, Fraction(2, 3), TWO_THIRDS)


def test_empty_and_known_zero_are_distinct_across_all_magnitudes_and_rates():
    empty = _report(())
    assert (empty.n, empty.mean, empty.median, empty.p05) == (0, None, None, None)
    assert [_rate(bucket) for bucket in (empty.loss, empty.flat, empty.up)] == [(0, None, None)] * 3
    for size in (1, 4):
        flat = _report(_rows(*([0] * size)))
        assert flat.n == size
        assert all(_stat(s) == (Fraction(0), D(0)) for s in (flat.mean, flat.median, flat.p05))
        assert _rate(flat.loss) == _rate(flat.up) == (0, Fraction(0), D(0))
        assert _rate(flat.flat) == (size, Fraction(1), D(1))


@pytest.mark.parametrize(
    ("values", "median", "p05", "sign_counts"),
    [
        ((3,), 3, 3, (0, 0, 1)),
        ((2, 5, 2, 6), Fraction(7, 2), 2, (0, 0, 4)),
        ((-1, -2, -7, -3), Fraction(-5, 2), -7, (4, 0, 0)),
        ((0, 9, 0, -1), 0, -1, (1, 2, 1)),
    ],
)
def test_even_midpoint_ties_and_positive_fifth_percentile_are_not_clamped(
    values, median, p05, sign_counts
):
    raw = _rows(*values)
    r = _report(raw)
    assert r.median.exact_pct == Fraction(median)
    assert r.p05.exact_pct == Fraction(p05)
    assert (r.loss.count, r.flat.count, r.up.count) == sign_counts
    assert _report(raw[::-1], anchors=ANCHORS[::-1]) == r


def test_nearest_rank_steps_from_first_of_twenty_to_second_of_twenty_one_without_interpolation():
    # These reviewed regular Friday weeks (and following Mondays) are just a
    # source of valid timestamps. Neither the quantile nor its rank is derived
    # using the venue calendar or the production statistic.
    days = [
        "01-09",
        "01-30",
        "02-06",
        "02-27",
        "03-06",
        "03-13",
        "03-20",
        "03-27",
        "04-10",
        "04-17",
        "04-24",
        "05-01",
        "05-08",
        "05-15",
        "06-05",
        "06-12",
        "06-26",
        "07-10",
        "07-17",
        "07-24",
        "07-31",
    ]
    values = (5, -70, 1, 2, 7, 3, 0, 4, 2, 1, -30, 5, 8, 0, 6, 7, 6, 5, 8, 1, -30)
    anchors, raw = [], []
    for name, value in zip(days, values, strict=True):
        friday = date.fromisoformat(f"2026-{name}")
        f, m = bounds(friday, XNYS_VERSION), bounds(friday + timedelta(days=3), XNYS_VERSION)
        assert f is not None and m is not None
        anchors.append(WeeklyAnchor(friday, f[1]))
        raw.extend(_triple((f[1], m[0], m[1]), name, value))
    end = _t("2026-08-14", "20:00")
    plan = DevelopmentPlan(end, (BaselineWindow(_t("2026-08-07", "20:00"), end),))
    first = _report(tuple(raw[:-3]), anchors=tuple(anchors), plan=plan)
    next_ = _report(tuple(raw[::-1]), anchors=tuple(anchors[::-1]), plan=plan)
    assert (first.n, first.p05.exact_pct) == (20, Fraction(-70))
    assert (next_.n, next_.p05.exact_pct) == (21, Fraction(-30))
    assert (first.p05.pct, next_.p05.pct) == (D(-70), D(-30))


def test_exact_cancellation_and_caller_flags_do_not_erase_a_real_tiny_return():
    raw = _rows("99", "1E-40", "-99")
    small = Fraction(1, 10**40)
    with localcontext() as caller:
        caller.prec = 2
        caller.rounding = ROUND_UP
        caller.traps[Inexact] = caller.traps[Rounded] = True
        caller.flags[Inexact] = True
        before = (dict(caller.flags), dict(caller.traps))
        r = _report(raw)
        assert (dict(caller.flags), dict(caller.traps)) == before
        assert (caller.prec, caller.rounding) == (2, ROUND_UP)
    # A Decimal34 running sum of [99,tiny,-99] loses tiny; exact sum does not.
    assert _stat(r.mean) == (small / 3, D("3.333333333333333333333333333333333E-41"))
    assert _stat(r.median) == (small, D("1E-40"))
    assert _stat(r.p05) == (Fraction(-99), D(-99))


@pytest.mark.parametrize(
    ("left_digit", "right_digit", "expected_digit"),
    [(0, 1, 0), (1, 2, 2), (1, 3, 2)],
)
def test_even_median_and_mean_round_once_after_exact_midpoint(
    left_digit, right_digit, expected_digit
):
    def nine(digit):
        return D("9." + "0" * 32 + str(digit))

    left, right = nine(left_digit), nine(right_digit)
    # Adding two ~9 values first under Decimal34 discards a unit before /2.
    r = _report(_rows(left, right))
    exact = (Fraction(left) + Fraction(right)) / 2
    assert _stat(r.mean) == _stat(r.median) == (exact, nine(expected_digit))


def test_exact_rational_is_of_the_stored_s02_percentage_not_unrounded_raw_prices():
    f, o, c = STAMPS[0]
    raw = (_fix(f, 100, "f"), _fix(o, 3, "o"), _fix(c, 4, "c"))
    r = _report(raw)
    admitted = D("33." + "3" * 32)
    assert r.n == 1
    assert _stat(r.mean) == _stat(r.median) == _stat(r.p05) == (Fraction(admitted), admitted)
    assert r.mean.exact_pct != Fraction(100, 3)


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_maturity_at_fit_and_latest_known_nonfinal_do_not_turn_unavailable_into_flat(clock):
    raw = list(_rows("1", "1", "-10"))
    raw[-1] = replace(raw[-1], **{clock: FIT})
    waiting = _report(tuple(raw))
    assert (waiting.n, waiting.loss.count, waiting.flat.count, waiting.up.count) == (2, 0, 0, 2)
    assert waiting.mean.exact_pct == waiting.p05.exact_pct == 1
    assert _report(tuple(raw), target="MONDAY_GAP").n == 3
    raw[-1] = replace(raw[-1], **{clock: FIT - US})
    mature = _report(tuple(raw))
    assert (mature.n, mature.mean.exact_pct, mature.p05.exact_pct) == (3, Fraction(-8, 3), -10)
    withdrawn = replace(raw[-1], revision=2, final=False)
    assert _report((*raw, withdrawn)) == waiting


def test_other_target_can_move_mean_and_sign_counts_on_the_same_week():
    raw = _raw((100, 200, 300, 400), (100, 210, 270, 400), (95, 205, 290, 401))
    close = _report(raw, target="MONDAY_CLOSE")
    gap = _report(raw, target="MONDAY_GAP")
    intra = _report(raw, target="MONDAY_INTRADAY")
    assert (close.up.count, close.flat.count, close.loss.count) == (2, 0, 2)
    assert (gap.up.count, gap.flat.count, gap.loss.count) == (1, 2, 1)
    assert (intra.up.count, intra.flat.count, intra.loss.count) == (2, 0, 2)
    assert len({close.mean.exact_pct, gap.mean.exact_pct, intra.mean.exact_pct}) == 3


def test_heldout_validation_foreign_and_nonadmitted_rows_do_not_change_the_distribution():
    raw = _rows("1", "1", "-10")
    validation, holdout = WeeklyAnchor(FIT.date(), FIT), WeeklyAnchor(HOLD.date(), HOLD)
    later = (
        _fix(FIT, 5, "v1"),
        _fix(FIT, 400, "v2"),
        _fix(HOLD, 1000, "h1"),
        _fix(HOLD, 1, "h2"),
        replace(raw[2], available_at=FIT, revision=99, price=D("1E+50")),
        replace(raw[-1], series_id="compatible", price=D(999)),
    )
    assert _report(
        later + raw, anchors=(*ANCHORS, validation, validation, holdout, holdout)
    ) == _report(raw)


def test_unusable_feature_drops_support_but_mixed_admitted_basis_is_rejected():
    raw = list(_rows("1", "1", "-10"))
    raw[-3] = replace(raw[-3], currency="EUR")
    with pytest.raises(ValueError):
        _report(tuple(raw))
    raw[-3] = replace(raw[-3], final=False)
    r = _report(tuple(raw))
    assert (r.n, r.mean.exact_pct, r.flat.count) == (2, Fraction(1), 0)


def test_frozen_result_contains_no_forecast_order_or_external_effect(monkeypatch):
    def no_effect(*args, **kwargs):
        pytest.fail("external I/O for synthetic descriptive statistics")

    raw = _rows(1, 0, -1)
    with monkeypatch.context() as guard:
        for target in ("builtins.open", "socket.socket", "subprocess.Popen"):
            guard.setattr(target, no_effect)
        r = _report(raw)
    assert tuple(f.name for f in fields(r)) == (
        "series_id",
        "target",
        "window",
        "holdout_start",
        "n",
        "mean",
        "median",
        "p05",
        "loss",
        "flat",
        "up",
    )
    assert tuple(f.name for f in fields(r.mean)) == ("exact_pct", "pct")
    assert tuple(f.name for f in fields(r.loss)) == ("count", "exact_rate", "rate")
    with pytest.raises(FrozenInstanceError):
        r.n = 0
    with pytest.raises(FrozenInstanceError):
        r.loss.count = 0

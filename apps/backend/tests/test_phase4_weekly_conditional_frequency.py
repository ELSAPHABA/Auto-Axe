"""Denominators and phase boundaries for one caller-supplied weekly price threshold."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import timedelta, timezone
from decimal import ROUND_UP, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction

import pytest
from test_phase4_weekly_correlation import ANCHORS, FIT, HOLD, PLAN, SERIES, US, _fix, _pairs, _raw

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_conditional_frequency import (
    SyntheticFridayCloseThreshold,
    summarize_development_conditional_frequency,
)
from autoaxe.domain.weekly_correlation import summarize_development_correlation
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan

D = Decimal
THIRD = D("0.3333333333333333333333333333333333")
TWO_THIRDS = D("0.6666666666666666666666666666666667")


DEFAULT = SyntheticFridayCloseThreshold(
    SERIES, "USD", "split", "v1", D(200), ANCHORS[0].cutoff - US
)


def _report(rows, threshold=DEFAULT, **changes):
    policy = (
        threshold
        if isinstance(threshold, SyntheticFridayCloseThreshold)
        else replace(DEFAULT, value=threshold)
    )
    query = dict(series_id=SERIES, target="MONDAY_INTRADAY", plan=PLAN, anchors=ANCHORS, rows=rows)
    return summarize_development_conditional_frequency(threshold=policy, **(query | changes))


def _bucket(bucket):
    if bucket.n:
        assert type(bucket.exact_rate) is Fraction
        assert bucket.exact_rate == Fraction(bucket.up_count, bucket.n)
    else:
        assert bucket.exact_rate is None
    return bucket.n, bucket.up_count, bucket.rate


def _counts(r):
    return _bucket(r.overall), _bucket(r.below), _bucket(r.at_or_above)


EMPTY = (0, 0, None)


def test_denominator_is_mature_pairs_in_each_bin_and_exact_equalities_join_upper():
    rows = _pairs((100, 200, 200, 300), (4, 0, -1, 2))
    actual = _report(rows)
    # Lower is week 1 (+4), upper = weeks 2..4 (0, -1, +2). The base rate
    # 2/4 is pooled, not the unweighted average of 1/1 and 1/3.
    assert _counts(actual) == ((4, 2, D(".5")), (1, 1, D(1)), (3, 1, THIRD))
    assert (
        actual.series_id,
        actual.target,
        actual.window,
        actual.holdout_start,
        actual.threshold,
    ) == (
        SERIES,
        "MONDAY_INTRADAY",
        PLAN.windows[0],
        HOLD,
        DEFAULT,
    )
    assert _report(rows[::-1], anchors=ANCHORS[::-1]) == actual


def test_fixed_threshold_can_move_all_equal_rows_together_without_changing_base_or_rounding_price():
    rows = _pairs((100, 200, 200, 300), (4, 0, -1, 2))
    just_over = D("200.0000000000000000000000000000000000000001")
    equal, after = _report(rows), _report(rows, just_over)
    assert equal.overall == after.overall
    assert _bucket(after.below) == (3, 1, THIRD)
    assert _bucket(after.at_or_above) == (1, 1, D(1))
    assert _counts(_report(rows, D("200.000"))) == _counts(equal)


@pytest.mark.parametrize(
    ("features", "returns", "threshold", "base", "lower", "upper"),
    [
        ((100,) * 4, (0,) * 4, 100, (4, 0, D(0)), EMPTY, (4, 0, D(0))),
        ((100,) * 4, (-2,) * 4, 101, (4, 0, D(0)), (4, 0, D(0)), EMPTY),
        ((100,) * 4, (4,) * 4, 99, (4, 4, D(1)), EMPTY, (4, 4, D(1))),
    ],
    ids=("zero-real-not-empty", "all-lower-no-positive", "all-upper-all-positive"),
)
def test_empty_denominator_is_none_and_nonempty_constant_returns_remain_descriptive(
    features, returns, threshold, base, lower, upper
):
    assert _counts(_report(_pairs(features, returns), D(threshold))) == (base, lower, upper)


def test_no_mature_target_and_single_known_zero_are_different():
    rows = _pairs(intraday=(0, 2, 3, 4))
    assert _counts(_report(())) == (EMPTY, EMPTY, EMPTY)
    assert _counts(_report(rows[1:3])) == (EMPTY, EMPTY, EMPTY)
    assert _counts(_report(rows[:3])) == ((1, 0, D(0)), (1, 0, D(0)), EMPTY)


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("MONDAY_GAP", ((4, 1, D(".25")), (2, 1, D(".5")), (2, 0, D(0)))),
        ("MONDAY_CLOSE", ((4, 2, D(".5")), (2, 1, D(".5")), (2, 1, D(".5")))),
        ("MONDAY_INTRADAY", ((4, 2, D(".5")), (2, 0, D(0)), (2, 2, D(1)))),
    ],
)
def test_monday_target_changes_only_the_correct_label_pairs(target, expected):
    rows = _raw((100, 200, 300, 400), (100, 210, 270, 400), (95, 205, 290, 401))
    assert _counts(_report(rows, D(300), target=target)) == expected


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
@pytest.mark.parametrize(("offset", "mature"), [(-US, True), (0 * US, False), (US, False)])
def test_strict_target_maturity_before_fit_controls_each_denominator(clock, offset, mature):
    fixtures = list(_pairs((100, 200, 200, 300), (4, 0, -1, 2)))
    fixtures[-1] = replace(fixtures[-1], **{clock: FIT + offset})
    base, lower, upper = _counts(_report(tuple(fixtures)))
    assert lower == (1, 1, D(1))
    assert base == ((4, 2, D(".5")) if mature else (3, 1, THIRD))
    assert upper == ((3, 1, THIRD) if mature else (2, 0, D(0)))
    assert _report(tuple(fixtures), target="MONDAY_GAP").overall.n == 4


def test_selected_nonfinal_target_removes_support_instead_of_counting_a_down_week():
    rows = _pairs((100, 200, 200, 300), (4, 0, -1, 2))
    withdrawn = replace(rows[-1], revision=2, final=False, ref="withdrawn", ingested_at=FIT)
    assert _report((*rows, withdrawn)) == _report(rows)
    known = replace(withdrawn, ingested_at=FIT - US)
    assert _counts(_report((*rows, known))) == ((3, 1, THIRD), (1, 1, D(1)), (2, 0, D(0)))


def test_unseen_friday_correction_does_not_move_a_historical_week_into_another_bin():
    rows = _pairs((100, 200, 200, 300), (4, 0, -1, 2))
    late = replace(rows[0], revision=2, price=D(999), ingested_at=ANCHORS[0].cutoff + US)
    assert _report((*rows, late)) == _report(rows)
    ontime = replace(late, ingested_at=ANCHORS[0].cutoff)
    assert _counts(_report((*rows, ontime))) == ((4, 2, D(".5")), EMPTY, (4, 2, D(".5")))


def test_holdout_truth_validation_conflicts_and_held_out_duplicate_anchors_are_not_used():
    raw = _pairs()
    val, hold = WeeklyAnchor(FIT.date(), FIT), WeeklyAnchor(HOLD.date(), HOLD)
    junk = (
        _fix(FIT, 1, "v-a"),
        _fix(FIT, 999999, "v-b"),
        _fix(HOLD, 1, "h-a"),
        _fix(HOLD, 999999, "h-b"),
        replace(raw[1], revision=3, ingested_at=HOLD, ref="delayed"),
    )
    assert _report((*raw, *junk), anchors=(*ANCHORS, val, val, hold, hold)) == _report(raw)
    assert _report(junk[::-1] + raw[::-1], anchors=(hold, val, *ANCHORS[::-1])) == _report(raw)


def test_nonmatching_series_and_unmatched_price_basis_do_not_create_support():
    rows = list(_pairs())
    rows[0] = replace(rows[0], series_id="compatible")
    rows[5] = replace(rows[5], adjustment="mismatch")
    assert _counts(_report(tuple(rows), D(350))) == ((2, 2, D(1)), (1, 1, D(1)), (1, 1, D(1)))
    # Metamorphic cross-check of selection only; counts above were derived independently.
    correlation = summarize_development_correlation(
        series_id=SERIES, target="MONDAY_INTRADAY", plan=PLAN, anchors=ANCHORS, rows=tuple(rows)
    )
    assert correlation.n == 2
    rows[-3] = replace(rows[-3], currency="EUR")
    with pytest.raises(ValueError):
        _report(tuple(rows))


def test_nonterminating_decimal_rates_keep_caller_rounding_traps_and_sticky_flags():
    rows = _pairs((100, 200, 200, 300), (4, 0, 1, 2))
    with localcontext() as context:
        context.prec = 2
        context.rounding = ROUND_UP
        context.traps[Inexact] = context.traps[Rounded] = True
        context.flags[Inexact] = True
        previous = (dict(context.flags), dict(context.traps), context.prec, context.rounding)
        result = _report(rows)
        assert _counts(result) == ((4, 3, D(".75")), (1, 1, D(1)), (3, 2, TWO_THIRDS))
        assert (
            dict(context.flags),
            dict(context.traps),
            context.prec,
            context.rounding,
        ) == previous


@pytest.mark.parametrize("bad", [None, True, 3.5, "100", D(0), D(-1), D("NaN"), D("Infinity")])
def test_invalid_threshold_is_rejected_even_in_an_empty_development_cohort(bad):
    with pytest.raises(ValueError):
        _report((), bad)


@pytest.mark.parametrize(
    "change",
    [
        {"target": "not-a-weekly-target"},
        {"series_id": ""},
        {"plan": DevelopmentPlan(HOLD, ())},
        {"plan": DevelopmentPlan(HOLD, (BaselineWindow(FIT, HOLD), BaselineWindow(FIT, HOLD)))},
    ],
)
def test_bad_development_scope_not_converted_to_zero_count(change):
    with pytest.raises(ValueError):
        _report((), **change)


def test_declaration_precedes_first_admitted_close_not_just_delayed_anchor_cutoff():
    rows = _pairs()
    first = ANCHORS[0].cutoff
    delayed_anchor = replace(ANCHORS[0], cutoff=first + timedelta(seconds=2))
    anchors = (delayed_anchor, *ANCHORS[1:])
    for declaration in (first, first + US):
        with pytest.raises(ValueError):
            _report(rows, replace(DEFAULT, declared_at=declaration), anchors=anchors)
    assert _report(rows, replace(DEFAULT, declared_at=first - US), anchors=anchors).overall.n == 4
    # A week with no Friday feature is not evidence for a pair; the declaration
    # may follow that unobserved close if it still predates the first admitted week.
    later = replace(DEFAULT, declared_at=first + US)
    assert _report(rows[1:], later, anchors=anchors).overall.n == 3
    assert _report(rows[:2] + rows[3:], later, anchors=anchors).overall.n == 3


@pytest.mark.parametrize(("offset", "ok"), [(-US, True), (0 * US, False), (US, False)])
def test_declaration_always_predates_fit_even_if_there_are_no_pairs(offset, ok):
    threshold = replace(DEFAULT, declared_at=FIT + offset)
    if ok:
        assert _counts(_report((), threshold)) == (EMPTY, EMPTY, EMPTY)
    else:
        with pytest.raises(ValueError):
            _report((), threshold)


@pytest.mark.parametrize("key", ["series_id", "currency", "adjustment", "generation"])
def test_threshold_metadata_must_be_declared_and_match_admitted_scope(key):
    with pytest.raises(ValueError):
        _report((), replace(DEFAULT, **{key: ""}))
    different = replace(DEFAULT, **{key: "other"})
    with pytest.raises(ValueError):
        _report(_pairs(), different)
    if key == "series_id":
        with pytest.raises(ValueError):
            _report((), different)
    else:
        assert _counts(_report((), different)) == (EMPTY, EMPTY, EMPTY)


@pytest.mark.parametrize("value", [D("1E-1025"), D("1E+1025"), D("1." + "0" * 1024)])
def test_threshold_numeric_resource_bounds_apply_even_without_observations(value):
    with pytest.raises(ValueError):
        _report((), value)


def test_alias_of_declaration_time_preserves_utc_receipt_and_naive_is_not_accepted():
    when = DEFAULT.declared_at
    local = timezone(timedelta(hours=9))
    alternative = replace(DEFAULT, declared_at=when.astimezone(local))
    result = _report(_pairs(), alternative)
    assert result == _report(_pairs(), DEFAULT)
    assert result.threshold.declared_at.utcoffset() == timedelta(0)
    with pytest.raises(ValueError):
        _report((), replace(DEFAULT, declared_at=when.replace(tzinfo=None)))


def test_local_frequency_is_not_a_prediction_or_execution_signal(monkeypatch):
    def no_effect(*args, **kwargs):
        pytest.fail("synthetic frequency attempted external I/O")

    rows = _pairs()
    with monkeypatch.context() as guard:
        for target in ("builtins.open", "socket.socket", "subprocess.Popen"):
            guard.setattr(target, no_effect)
        result = _report(rows)
    assert tuple(f.name for f in fields(result)) == (
        "series_id",
        "target",
        "window",
        "holdout_start",
        "threshold",
        "overall",
        "below",
        "at_or_above",
    )
    assert tuple(f.name for f in fields(result.overall)) == ("n", "up_count", "exact_rate", "rate")
    with pytest.raises(FrozenInstanceError):
        result.overall = result.below
    with pytest.raises(FrozenInstanceError):
        result.overall.n = 0

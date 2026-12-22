"""Independent fixtures for development-only correlation of mature weekly research pairs."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, ROUND_UP, Context, Decimal, Inexact, Rounded, localcontext

import pytest

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_correlation import summarize_development_correlation
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_research import PriceFix

D = Decimal
SERIES = "correlation-fixture"
US = timedelta(microseconds=1)


def _t(date, clock):
    return datetime.fromisoformat(f"{date}T{clock}+00:00")


# Actual regular fixture instants, not selected by the correlation implementation.
STAMPS = (
    (_t("2026-02-27", "21:00"), _t("2026-03-02", "14:30"), _t("2026-03-02", "21:00")),
    (_t("2026-03-06", "21:00"), _t("2026-03-09", "13:30"), _t("2026-03-09", "20:00")),
    (_t("2026-03-13", "20:00"), _t("2026-03-16", "13:30"), _t("2026-03-16", "20:00")),
    (_t("2026-03-20", "20:00"), _t("2026-03-23", "13:30"), _t("2026-03-23", "20:00")),
)
ANCHORS = tuple(WeeklyAnchor(f.date(), f) for f, _, _ in STAMPS)
FIT, HOLD = _t("2026-03-27", "20:00"), _t("2026-04-10", "20:00")
PLAN = DevelopmentPlan(HOLD, (BaselineWindow(FIT, HOLD),))


def _fix(at, price, name):
    return PriceFix(SERIES, name, 1, at, at, at, D(price), "USD", "split", "v1", True)


def _raw(features, opens, closes):
    rows = []
    for i, (stamps, x, o, c) in enumerate(zip(STAMPS, features, opens, closes, strict=True)):
        for at, value, suffix in zip(stamps, (x, o, c), ("fri", "open", "close"), strict=True):
            rows.append(_fix(at, value, f"{i}-{suffix}"))
    return tuple(rows)


def _pairs(features=(100, 200, 300, 400), intraday=(1, 2, 3, 4)):
    return _raw(features, (100,) * 4, tuple(100 + y for y in intraday))


def _report(rows, *, anchors=ANCHORS, plan=PLAN, target="MONDAY_INTRADAY", series_id=SERIES):
    return summarize_development_correlation(
        series_id=series_id, target=target, plan=plan, anchors=anchors, rows=rows
    )


def _read(r):
    return r.n, r.pearson, r.spearman, r.reason


@pytest.mark.parametrize(
    ("returns", "r"),
    [((1, 2, 3, 4), 1), ((4, 3, 2, 1), -1), ((2, -1, -1, 2), 0)],
    ids=("all-up-positive", "all-up-negative", "nonconstant-real-zero"),
)
def test_exact_perfect_negative_and_zero_correlations_use_continuous_returns(returns, r):
    actual = _report(_pairs(intraday=returns))
    assert _read(actual) == (4, D(r), D(r), None)
    assert (actual.series_id, actual.target, actual.window, actual.holdout_start) == (
        SERIES,
        "MONDAY_INTRADAY",
        PLAN.windows[0],
        HOLD,
    )


def test_target_is_pinned_and_distinct_from_the_other_monday_price():
    # All eight GAP/CLOSE signs are up; magnitudes move in opposite directions.
    raw = _raw((100, 200, 300, 400), (101, 204, 309, 416), (104, 206, 306, 404))
    assert _read(_report(raw, target="MONDAY_GAP")) == (4, D(1), D(1), None)
    assert _read(_report(raw, target="MONDAY_CLOSE")) == (4, D(-1), D(-1), None)


def _round34(number):
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        return +number


def test_average_tied_ranks_on_both_axes_match_hand_derived_coefficients():
    # x ranks (1.5,1.5,3,4); y ranks (2.5,1,2.5,4). Centered rank dot 15/4,
    # both rank norms squared 9/2, so rho = 5/6 (ordinal ranks give another answer).
    # Rescale x to (1,1,3,4) and y to (1,0,1,4) => Pearson = 13/sqrt(243).
    with localcontext(Context(prec=110)):
        pearson = _round34(D(13) / D(243).sqrt())
        rho = _round34(D(5) / 6)
    original = _pairs((100, 100, 300, 400), (25, 0, 25, 100))
    assert _read(_report(original)) == (4, pearson, rho, None)
    reversed_input = _report(original[::-1], anchors=ANCHORS[::-1])
    assert reversed_input == _report(original)
    mirror = _pairs((100, 100, 300, 400), (5, 30, 5, -70))
    assert _read(_report(mirror)) == (4, pearson.copy_negate(), rho.copy_negate(), None)
    monotone = _report(_pairs((100, 100, 900, 1600), (3, 0, 3, 130)))
    assert monotone.spearman == rho and monotone.pearson != pearson


@pytest.mark.parametrize(
    ("features", "returns", "reason"),
    [
        ((10, 10, 10, 10), (1, 2, 3, 4), "constant_feature"),
        ((10, 20, 30, 40), (0, 0, 0, 0), "constant_return"),
        ((10, 10, 10, 10), (0, 0, 0, 0), "constant_both"),
    ],
)
def test_constant_pairs_are_not_reported_as_a_zero_coefficient(features, returns, reason):
    assert _read(_report(_pairs(features, returns))) == (4, None, None, reason)


@pytest.mark.parametrize("n", [0, 1, 2])
def test_insufficient_count_precedes_constant_diagnostic_and_two_nonconstant_pairs_suffice(n):
    got = _report(_pairs()[: n * 3])
    if n < 2:
        assert _read(got) == (n, None, None, "insufficient_pairs")
    else:
        assert _read(got) == (2, D(1), D(1), None)


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
@pytest.mark.parametrize(("delay", "n"), [(-US, 4), (timedelta(0), 3), (US, 3)])
def test_each_target_clock_must_be_strictly_before_fit_and_only_its_own_pair_changes(
    clock, delay, n
):
    rows = list(_pairs())
    rows[-1] = replace(rows[-1], **{clock: FIT + delay})
    assert _read(_report(tuple(rows))) == (n, D(1), D(1), None)
    # An independent Monday open is already available for GAP.
    assert _report(tuple(rows), target="MONDAY_GAP").n == 4


def test_latest_known_target_and_frozen_feature_never_fall_back_to_an_older_final():
    rows = _pairs()
    newer = replace(rows[-1], revision=2, ref="withdrawn", ingested_at=FIT, final=False)
    # The later Friday feature cannot replace the one seen at its own anchor.
    revised_fri = replace(rows[-3], revision=2, ingested_at=ANCHORS[-1].cutoff + US, price=D(1))
    assert _report((*rows, newer, revised_fri)) == _report(rows)
    usable = replace(newer, ingested_at=FIT - US)
    assert _read(_report((*rows, usable))) == (3, D(1), D(1), None)
    assert _read(
        _report((*rows, replace(revised_fri, ingested_at=ANCHORS[-1].cutoff, final=False)))
    ) == (
        3,
        D(1),
        D(1),
        None,
    )


def test_missing_unusable_and_foreign_rows_are_excluded_not_zero_filled():
    rows = list(_pairs(intraday=(0, 2, 3, 4)))
    # The confirmed zero return on week 1 is usable. Week 2 has no Friday, week 3
    # has a foreign Monday close and week 4 has an incompatible target basis.
    rows[3] = replace(rows[3], final=False)
    rows[8] = replace(rows[8], series_id="compatible")
    rows[11] = replace(rows[11], adjustment="other")
    assert _read(_report(tuple(rows))) == (1, None, None, "insufficient_pairs")


@pytest.mark.parametrize(
    ("key", "value"), [("currency", "EUR"), ("generation", "other"), ("adjustment", "raw")]
)
def test_incompatible_admitted_friday_bases_rejected_but_nonadmitted_week_cannot_poison(key, value):
    rows = list(_pairs())
    rows[-3] = replace(rows[-3], **{key: value})
    with pytest.raises(ValueError):
        _report(tuple(rows))
    assert _read(_report(tuple(rows[:-1]))) == (3, D(1), D(1), None)


def test_development_result_ignores_validation_and_holdout_even_under_conflicting_evidence():
    clean = _pairs()
    validation = WeeklyAnchor(FIT.date(), FIT)
    holdout = WeeklyAnchor(HOLD.date(), HOLD)
    after = _fix(FIT, "999999", "validation")
    held = _fix(HOLD, "999999", "holdout")
    late = replace(clean[0], revision=9, ref="post-holdout", available_at=HOLD)
    contaminated = (
        *clean,
        after,
        held,
        replace(after, price=D(3)),
        replace(held, price=D(2)),
        late,
        replace(late, price=D(1)),
    )
    anchors = (*ANCHORS, validation, validation, holdout, holdout)
    assert _report(contaminated, anchors=anchors) == _report(clean)
    assert _report(contaminated[::-1], anchors=anchors[::-1]) == _report(clean)


def test_colliding_exact_feature_differences_survive_rounded_display_and_ambient_decimal_context():
    # Every Friday close rounds to the same Decimal34 number; the exact differences
    # still have the ratio 1:1:1. The Monday percentages are independently exact.
    xs = tuple("100000000000000000000.000000000000000" + str(i) for i in (1, 2, 3, 4))
    assert len({_round34(D(x)) for x in xs}) == 1
    rows = _pairs(xs)
    with localcontext() as caller:
        caller.prec = 3
        caller.rounding = ROUND_UP
        caller.traps[Inexact] = True
        caller.traps[Rounded] = True
        caller.flags[Inexact] = True
        previous = (dict(caller.flags), dict(caller.traps))
        assert _read(_report(rows)) == (4, D(1), D(1), None)
        assert (dict(caller.flags), dict(caller.traps)) == previous
        assert (caller.prec, caller.rounding) == (3, ROUND_UP)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"target": "UNKNOWN"},
        {"series_id": ""},
        {"plan": DevelopmentPlan(HOLD, ())},
        {"plan": DevelopmentPlan(HOLD, (BaselineWindow(FIT, HOLD), BaselineWindow(FIT, HOLD)))},
        {"anchors": (ANCHORS[0], ANCHORS[0])},
    ],
)
def test_invalid_scope_is_not_an_empty_correlation(kwargs):
    with pytest.raises(ValueError):
        _report((), **kwargs)


@pytest.mark.parametrize("huge", ["1E+1025", "1E-1025", "1." + "0" * 1024])
def test_fraction_expansion_refuses_only_an_admitted_out_of_range_feature(huge):
    rows = list(_pairs())
    rows[-3] = replace(rows[-3], price=D(huge))
    with pytest.raises(ValueError):
        _report(tuple(rows))
    assert _read(_report(tuple(rows[:-1]))) == (3, D(1), D(1), None)


def test_immutable_descriptive_result_has_no_forecast_or_execution_surface(monkeypatch):
    def no_effect(*args, **kwargs):
        pytest.fail("synthetic correlation attempted external I/O")

    raw = _pairs()
    with monkeypatch.context() as guard:
        for target in ("builtins.open", "socket.socket", "subprocess.Popen"):
            guard.setattr(target, no_effect)
        answer = _report(raw)
    assert tuple(f.name for f in fields(answer)) == (
        "series_id",
        "target",
        "window",
        "holdout_start",
        "n",
        "pearson",
        "spearman",
        "reason",
    )
    with pytest.raises(FrozenInstanceError):
        answer.n = 0


@pytest.mark.parametrize(
    ("skip", "rest", "expected"),
    [
        (1, (262143, 723, 39, 6), "0.9999999999708961695432662963867188"),
        (3, (454046, 811, 39, 29), "0.9999999999126885086297988891601562"),
    ],
    ids=("midpoint-round-up-to-even", "midpoint-stays-even"),
)
@pytest.mark.parametrize("sign", [-1, 1])
def test_exact_half_even_midpoints_do_not_depend_on_which_side_of_zero(skip, rest, expected, sign):
    # Pair ten Friday prices symmetrically around N+7, with only the first pair
    # carrying nonzero returns. Pearson is exactly sign * a / 2**35; the 35th
    # decimal digit is 5 with no further digits in each witness.
    n = 2**35
    a = n - skip
    offsets = (a, *rest)
    assert sum(k * k for k in offsets) == n * n
    prices = tuple(p for k in offsets for p in (n + 7 + k, n + 7 - k))
    returns = (sign, -sign) + (0,) * 8
    start = _t("2026-09-18", "20:00").date()
    anchors, rows = [], []
    for i, (price, ret) in enumerate(zip(prices, returns, strict=True)):
        f = start + timedelta(weeks=i)
        m = f + timedelta(days=3)
        fri_close = _t(f.isoformat(), "20:00" if i < 7 else "21:00")
        mon_open = _t(m.isoformat(), "13:30" if i < 6 else "14:30")
        mon_close = _t(m.isoformat(), "20:00" if i < 6 else "21:00")
        anchors.append(WeeklyAnchor(f, fri_close))
        rows.extend(
            (
                _fix(fri_close, price, f"f{i}"),
                _fix(mon_open, 100, f"o{i}"),
                _fix(mon_close, 100 + ret, f"c{i}"),
            )
        )
    fit, end = _t("2026-11-27", "18:00"), _t("2026-12-04", "21:00")
    plan = DevelopmentPlan(end, (BaselineWindow(fit, end),))
    r = _report(tuple(rows), anchors=tuple(anchors), plan=plan)
    assert (r.n, r.pearson, r.reason) == (10, D(expected).copy_sign(D(sign)), None)

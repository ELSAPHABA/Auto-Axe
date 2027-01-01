"""S82: descriptive exact ten-bin reliability on actual S81 matched support only."""

import builtins
from dataclasses import FrozenInstanceError, fields, replace
from datetime import timedelta, timezone
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Context, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from math import nextafter

import pytest
from test_phase4_weekly_correlation import ANCHORS, FIT, US, _fix, _t
from test_phase4_weekly_logistic_comparison import CLOSE, CLOSE2, FEATURE2, OPEN, OPEN2, VAL2
from test_phase4_weekly_logistic_fit import _long
from test_phase4_weekly_logistic_inputs import TRAIN, V_FIX, V
from test_phase4_weekly_logistic_issue import INDEPENDENT, REVERSE
from test_phase4_weekly_logistic_pooled_report import (
    APR24,
    CLOSE3,
    CUT,
    FEATURE3,
    FEATURE4,
    HOLD,
    MAY1,
    OPEN3,
    OUTCOMES,
    PINS,
    TAPE,
    VAL3,
    VAL4,
    WA,
    WB,
    _args,
)

from autoaxe.domain import weekly_logistic_reliability as reliability
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_pooled_report import (
    score_pooled_development_logistic_comparison,
)

D, F = Decimal, Fraction


def assess(issue_rows=TAPE, **changes):
    return reliability.assess_pooled_logistic_reliability(**_args(issue_rows, **changes))


def _display(ratio):
    if ratio is None:
        return None
    return Context(prec=34, rounding=ROUND_HALF_EVEN).divide(
        D(ratio.numerator), D(ratio.denominator)
    )


def _oracle(profile, samples):
    """Independent rational interval membership by explicit comparisons.

    Do not copy the product's floor(10*p) expression or rounded displays.
    Mean/observed gap is forecast minus realized; ECE is pooled weighted abs.
    """
    assert profile.n == len(samples) and profile.up_count == sum(y for _, y in samples)
    assert len(profile.bins) == 10
    total, abs_sum = 0, F(0)
    for i, bin_ in enumerate(profile.bins):
        lower, upper = F(i, 10), F(i + 1, 10)
        assert (bin_.index, bin_.lower, bin_.upper, bin_.upper_inclusive) == (
            i,
            lower,
            upper,
            i == 9,
        )
        included = tuple(
            (p, y) for p, y in samples if lower <= p and (p <= upper if i == 9 else p < upper)
        )
        n = len(included)
        up = sum(y for _, y in included)
        assert (bin_.n, bin_.up_count) == (n, up)
        total += n
        mean = observed = signed = absolute = None
        if n:
            mean = sum((p for p, _ in included), F(0)) / n
            observed = F(up, n)
            signed = mean - observed
            absolute = abs(signed)
            abs_sum += n * absolute
        exact = mean, observed, signed, absolute
        assert (
            bin_.mean_probability_exact,
            bin_.observed_up_rate_exact,
            bin_.signed_gap_exact,
            bin_.absolute_gap_exact,
        ) == exact
        assert (
            bin_.mean_probability,
            bin_.observed_up_rate,
            bin_.signed_gap,
            bin_.absolute_gap,
        ) == tuple(map(_display, exact))
        if n:
            assert all(type(v) is F for v in exact)
    assert total == len(samples)
    expected = abs_sum / total if total else None
    assert profile.ece_exact == expected and profile.ece == _display(expected)


def _assert_actual(report, args):
    assert report.pooled == score_pooled_development_logistic_comparison(**args)
    rows = tuple(
        row for fold in report.pooled.fold_scores for row in fold.rows if row.status == "SCORED"
    )
    assert len(rows) == report.pooled.scored_count
    one = tuple((row.baseline_probability_exact, row.label.up) for row in rows)
    two = tuple((row.logistic_probability_exact, row.label.up) for row in rows)
    _oracle(report.baseline, one)
    _oracle(report.logistic, two)
    assert report.baseline.n == report.logistic.n == report.pooled.scored_count
    assert report.baseline.up_count == report.logistic.up_count == sum(row.label.up for row in rows)
    return rows


def test_unequal_actual_windows_weight_exact_rows_not_equal_weight_bin_or_fold_averages():
    result = assess()
    rows = _assert_actual(result, _args())
    assert [fold.scored_count for fold in result.pooled.fold_scores] == [1, 2]
    assert [row.baseline_probability_exact for row in rows] == [F(1, 2), F(3, 5), F(3, 5)]
    assert [row.label.up for row in rows] == [True, False, True]
    assert result.baseline.bins[5].n == 1 and result.baseline.bins[5].signed_gap_exact == -F(1, 2)
    assert result.baseline.bins[6].n == 2 and result.baseline.bins[6].signed_gap_exact == F(1, 10)
    assert result.baseline.ece_exact == F(7, 30)
    assert result.baseline.ece_exact != (F(1, 2) + F(1, 10)) / 2
    assert [i for i, bin_ in enumerate(result.baseline.bins) if bin_.n] == [5, 6]
    assert assess(TAPE[::-1], anchors=PINS[::-1], outcome_rows=OUTCOMES[::-1]) == result


def test_same_bin_pools_opposite_signed_gaps_across_windows_before_absolute_value():
    # A later fit cannot learn from score tape alone. All three baseline
    # probabilities stay exactly 1/2, while observed outcomes are [1,0,0].
    raw = (*TRAIN, V_FIX, FEATURE2, FEATURE3)
    nonup3 = replace(CLOSE3, price=OPEN3.price)
    outcomes = (OPEN, CLOSE, OPEN2, CLOSE2, OPEN3, nonup3)
    result = assess(raw, outcome_rows=outcomes)
    rows = _assert_actual(result, _args(raw, outcome_rows=outcomes))
    assert tuple(row.baseline_probability_exact for row in rows) == (F(1, 2),) * 3
    assert tuple(row.label.up for row in rows) == (True, False, False)
    bin_ = result.baseline.bins[5]
    assert bin_.n == 3 and bin_.up_count == 1
    assert bin_.mean_probability_exact == F(1, 2) and bin_.observed_up_rate_exact == F(1, 3)
    assert bin_.signed_gap_exact == F(1, 6) and result.baseline.ece_exact == F(1, 6)
    # Per-window ECE would be .5 for each, so even count-weighting it is wrong.
    assert result.baseline.ece_exact != F(1, 2)


@pytest.mark.parametrize("k", range(1, 10))
def test_actual_prevalence_exact_tenth_boundaries_use_the_right_hand_bin(k):
    # Ten real mature fixture weeks at first fit, with exact k/10 prevalence.
    raw, anchors = _long(tuple(range(100, 116)), tuple(int(i < k) for i in range(16)))
    trained = raw[:30]
    fit_at = _t("2026-05-01", "20:00")
    end = _t("2026-05-15", "20:00")
    holdout = _t("2026-05-22", "20:00")
    validation = WeeklyAnchor(fit_at.date(), fit_at)
    feature = _fix(fit_at, 112, "tenth-boundary-friday")
    start = _fix(_t("2026-05-04", "13:30"), 100, "tenth-open")
    finish = _fix(_t("2026-05-04", "20:00"), 101 if k % 2 else 100, "tenth-close")
    args = _args(
        (*trained, feature),
        plan=DevelopmentPlan(holdout, (BaselineWindow(fit_at, end),)),
        anchors=(*anchors[:10], validation),
        outcome_rows=(start, finish),
        score_at=finish.event_at,
    )
    result = reliability.assess_pooled_logistic_reliability(**args)
    rows = _assert_actual(result, args)
    assert len(rows) == 1 and result.pooled.fold_scores[0].n_train == 10
    assert rows[0].baseline_probability_exact == F(k, 10)
    assert [s.index for s in result.baseline.bins if s.n] == [k]
    assert result.baseline.bins[k].mean_probability_exact == F(k, 10)


@pytest.mark.parametrize("k", range(1, 10))
def test_exact_tenths_and_adjacent_binary64_neighbors_use_exact_not_text_rounded_membership(k):
    rational = F(k, 10)
    represented = float(rational)
    samples = (
        (rational, True),
        (F.from_float(nextafter(represented, 0.0)), False),
        (F.from_float(represented), True),
        (F.from_float(nextafter(represented, 1.0)), False),
    )
    assert reliability._bin_index(rational) == k
    assert reliability._bin_index(samples[1][0]) == k - 1
    assert reliability._bin_index(samples[-1][0]) == k
    assert reliability._bin_index(samples[2][0]) == (k - 1 if samples[2][0] < rational else k)
    _oracle(reliability._model_reliability(samples), samples)


def test_binary64_point_three_is_below_exact_three_tenths_and_minimum_and_maximum_inside_end_bins():
    # Native 0.3 is below 3/10 despite str(float) spelling exactly '0.3'.
    native = F.from_float(0.3)
    exact = F(3, 10)
    tiny = F(1, 2**1074)
    last = 1 - F(1, 2**53)
    assert native < exact
    assert reliability._bin_index(native) == 2 and reliability._bin_index(exact) == 3
    assert reliability._bin_index(tiny) == 0 and reliability._bin_index(last) == 9
    samples = ((native, True), (exact, False), (tiny, False), (last, True))
    _oracle(reliability._model_reliability(samples), samples)


@pytest.mark.parametrize(
    "invalid", [F(0), F(1), F(-1, 10), F(11, 10), 0.3, D("0.3"), True, 1, None]
)
def test_bin_membership_does_not_admit_endpoints_nonnative_fractions_or_clipping(invalid):
    with pytest.raises(ValueError):
        reliability._bin_index(invalid)


def test_actual_binary64_logistic_probabilities_on_either_side_of_half_use_neighboring_bins():
    first = replace(V_FIX, price=D("99.999999999999995"))
    second = replace(FEATURE2, price=D("100.000000000000005"))
    raw = (*TRAIN, first, second)
    args = _args(
        raw,
        anchors=(*ANCHORS, V, VAL2),
        outcome_rows=(OPEN, CLOSE, OPEN2, CLOSE2),
        score_at=CLOSE2.event_at,
    )
    result = reliability.assess_pooled_logistic_reliability(**args)
    rows = _assert_actual(result, args)
    ps = tuple(row.logistic_probability_exact for row in rows)
    assert ps[0] < F(1, 2) < ps[1]
    assert [r.index for r in result.logistic.bins if r.n] == [4, 5]
    assert result.logistic.bins[4].mean_probability_exact == ps[0]
    assert result.logistic.bins[5].mean_probability_exact == ps[1]


def test_exact_minimum_subnormal_correct_probability_stays_positive_in_mean_and_ece():
    first = replace(V_FIX, price=D("7244"))
    second = replace(FEATURE2, price=D("7235"))
    raw = (*REVERSE, first, second)
    outcomes = (OPEN, replace(CLOSE, price=OPEN.price), OPEN2, replace(CLOSE2, price=OPEN2.price))
    args = _args(raw, anchors=(*ANCHORS, V, VAL2), outcome_rows=outcomes, score_at=CLOSE2.event_at)
    result = reliability.assess_pooled_logistic_reliability(**args)
    rows = _assert_actual(result, args)
    assert tuple(row.logistic_probability_exact for row in rows) == (F(1, 2**1074), F(2, 2**1074))
    bin_ = result.logistic.bins[0]
    expected = F(3, 2**1075)
    assert bin_.n == 2 and bin_.up_count == 0 and bin_.observed_up_rate_exact == 0
    assert (
        bin_.mean_probability_exact
        == bin_.signed_gap_exact
        == bin_.absolute_gap_exact
        == result.logistic.ece_exact
        == expected
    )
    assert result.logistic.ece > 0 and result.logistic.ece.adjusted() == -324
    assert bin_.observed_up_rate == 0 and bin_.mean_probability > 0


def test_exact_zero_gap_in_populated_bin_distinct_from_empty_bins_and_zero_common_support():
    raw = (*INDEPENDENT, V_FIX, FEATURE2)
    args = _args(
        raw,
        anchors=(*ANCHORS, V, VAL2),
        outcome_rows=(OPEN, CLOSE, OPEN2, CLOSE2),
        score_at=CLOSE2.event_at,
    )
    result = reliability.assess_pooled_logistic_reliability(**args)
    _assert_actual(result, args)
    for model in (result.baseline, result.logistic):
        bin_ = model.bins[5]
        assert bin_.n == 2 and bin_.up_count == 1
        assert model.ece_exact == model.ece == 0
        assert (
            bin_.signed_gap_exact
            == bin_.absolute_gap_exact
            == bin_.signed_gap
            == bin_.absolute_gap
            == 0
        )
        empty = model.bins[0]
        assert empty.n == empty.up_count == 0
        assert (
            empty.mean_probability_exact
            is empty.observed_up_rate_exact
            is empty.signed_gap_exact
            is empty.absolute_gap_exact
            is None
        )
    pending = reliability.assess_pooled_logistic_reliability(**(args | {"outcome_rows": ()}))
    _assert_actual(pending, args | {"outcome_rows": ()})
    assert pending.pooled.paired_count == pending.pooled.unresolved_count == 2
    for model in (pending.baseline, pending.logistic):
        assert model.n == model.up_count == 0 and model.ece_exact is model.ece is None
        assert all(b.n == 0 and b.mean_probability_exact is None for b in model.bins)


def test_future_dropped_abstained_and_unresolved_rows_excluded_from_both_shared_bins():
    holiday = _t("2026-04-03", "20:00")
    closed = WeeklyAnchor(holiday.date(), holiday)
    plan = DevelopmentPlan(HOLD, (WA, BaselineWindow(WB.fit_at, MAY1)))
    anchors = (*ANCHORS, V, closed, VAL2, VAL3, VAL4)
    bad = replace(FEATURE2, price=D("1e400"))
    future = replace(FEATURE4, generation="future-incompatible")
    raw = (*TRAIN, V_FIX, OPEN, CLOSE, bad, FEATURE3, future, replace(future, price=D(999)))
    outcomes = (OPEN, CLOSE, CLOSE2, replace(CLOSE2, ref="ignored-unpaired-conflict"))
    args = _args(raw, plan=plan, anchors=anchors, score_at=CLOSE3.event_at, outcome_rows=outcomes)
    result = reliability.assess_pooled_logistic_reliability(**args)
    rows = _assert_actual(result, args)
    assert [r.status for fold in result.pooled.fold_scores for r in fold.rows] == [
        "SCORED",
        "FEATURE_DROPPED",
        "ABSTAINED",
        "UNRESOLVED",
        "NOT_YET_ISSUED",
    ]
    assert len(rows) == result.baseline.n == result.logistic.n == 1
    assert result.baseline.up_count == result.logistic.up_count == 1
    no_future = tuple(r for r in raw if r.event_at != VAL4.cutoff)
    assert (
        reliability.assess_pooled_logistic_reliability(**(args | {"issue_rows": no_future}))
        == result
    )


def test_target_arithmetic_unresolved_and_unpaired_fit_abstention_do_not_enter_reliability():
    tiny = replace(V_FIX, price=D("1e-1000000"))
    raw = (*TRAIN, tiny, FEATURE2)
    args = _args(
        raw,
        target="MONDAY_CLOSE",
        anchors=(*ANCHORS, V, VAL2),
        score_at=CLOSE2.event_at,
        outcome_rows=(CLOSE, CLOSE2),
    )
    result = reliability.assess_pooled_logistic_reliability(**args)
    matched = _assert_actual(result, args)
    assert result.pooled.fold_scores[0].rows[0].reason == "target_unsupported_arithmetic"
    assert len(matched) == result.logistic.n == 1 and matched[0].anchor == VAL2
    # No training rows means no endpoint or reliability estimate even with
    # an outcome tape. All validation decisions remain on the abstention side.
    empty = assess((), outcome_rows=OUTCOMES)
    _assert_actual(empty, _args((), outcome_rows=OUTCOMES))
    assert empty.pooled.logistic_abstained_count == 3
    assert empty.baseline.n == empty.logistic.n == 0
    assert empty.baseline.ece is empty.logistic.ece is None


def test_s81_recomputed_once_and_score_only_outcome_changes_do_not_refit(
    monkeypatch,
):
    expected = assess()
    actual = reliability.score_pooled_development_logistic_comparison
    calls = []

    def tracked(**kwargs):
        calls.append(kwargs)
        return actual(**kwargs)

    monkeypatch.setattr(reliability, "score_pooled_development_logistic_comparison", tracked)
    assert assess() == expected
    assert calls == [_args()]
    # Corrected outcome-only truth changes calibration but not issuance fit.
    changed_close = replace(CLOSE, price=OPEN.price, ref="changed-score-only")
    changed = assess(outcome_rows=tuple(changed_close if row == CLOSE else row for row in OUTCOMES))
    assert tuple(f.fit for f in changed.pooled.fold_scores) == tuple(
        f.fit for f in expected.pooled.fold_scores
    )
    assert changed.baseline.bins[5].signed_gap_exact == -expected.baseline.bins[5].signed_gap_exact
    assert changed.baseline.ece_exact == expected.baseline.ece_exact


@pytest.mark.parametrize(
    "kind",
    (
        "fit-at-cut",
        "holdout-cut",
        "naive-cut",
        "overlap",
        "empty-plan",
        "reversed",
        "duplicate-validation",
        "too-many-anchors",
        "too-many-prices",
        "too-many-outcomes",
        "too-many-windows",
        "wrong-anchor-type",
        "wrong-price-type",
        "bad-series",
    ),
)
def test_raw_invalid_scope_and_caps_are_still_rejected_by_actual_s81(kind):
    invalid = {
        "fit-at-cut": {"score_at": WB.fit_at},
        "holdout-cut": {"score_at": HOLD},
        "naive-cut": {"score_at": CUT.replace(tzinfo=None)},
        "overlap": {"plan": DevelopmentPlan(HOLD, (WA, BaselineWindow(WA.fit_at + US, APR24)))},
        "empty-plan": {"plan": DevelopmentPlan(HOLD, ())},
        "reversed": {"plan": DevelopmentPlan(HOLD, (WB, WA))},
        "duplicate-validation": {"anchors": (*PINS, VAL2)},
        "too-many-anchors": {"anchors": (V,) * 1025},
        "too-many-prices": {"issue_rows": (V_FIX,) * 8193},
        "too-many-outcomes": {"outcome_rows": (OPEN,) * 8193},
        "too-many-windows": {
            "plan": DevelopmentPlan(
                HOLD, tuple(BaselineWindow(FIT + i * US, FIT + (i + 1) * US) for i in range(17))
            )
        },
        "wrong-anchor-type": {"anchors": (object(),)},
        "wrong-price-type": {"issue_rows": (object(),)},
        "bad-series": {"series_id": ""},
    }[kind]
    with pytest.raises(ValueError):
        reliability.assess_pooled_logistic_reliability(**(_args() | invalid))


def test_cross_window_known_basis_conflict_including_withheld_fit_still_rejected_by_s81():
    start = ANCHORS[2].cutoff
    plan = DevelopmentPlan(HOLD, (BaselineWindow(start, FIT), BaselineWindow(FIT, APR24)))
    withdrawn = tuple(
        replace(
            TRAIN[i],
            revision=2,
            ref="withdrawn-" + TRAIN[i].ref,
            available_at=start + US,
            ingested_at=start + US,
            final=False,
        )
        for i in (2, 5)
    )
    later = tuple(replace(r, generation="v2") for r in TRAIN[6:])
    later = (
        *later[:3],
        replace(later[3], price=D(120)),
        later[4],
        replace(later[-1], price=D(100)),
    )
    validation = tuple(replace(r, generation="v2") for r in (V_FIX, FEATURE2, FEATURE3))
    raw = (*TRAIN[:6], *withdrawn, *later, *validation)
    with pytest.raises(ValueError, match="pooled logistic price bases differ"):
        assess(raw, plan=plan, outcome_rows=())


def test_one_common_cut_normalization_no_external_dependency_io_or_decimal_context_mutation(
    monkeypatch,
):
    first = replace(V_FIX, price=D("7244"))
    second = replace(FEATURE2, price=D("7235"))
    raw = (*REVERSE, first, second)
    outcomes = (OPEN, replace(CLOSE, price=OPEN.price), OPEN2, replace(CLOSE2, price=OPEN2.price))
    args = _args(raw, anchors=(*ANCHORS, V, VAL2), outcome_rows=outcomes, score_at=CLOSE2.event_at)
    expected = reliability.assess_pooled_logistic_reliability(**args)
    original = builtins.__import__

    def forbidden(*args, **kwargs):
        pytest.fail("external dependency or I/O reached descriptive reliability calculation")

    def no_model(name, *args, **kwargs):
        if name.split(".")[0] in {"sklearn", "scipy", "numpy", "joblib", "threadpoolctl"}:
            forbidden()
        return original(name, *args, **kwargs)

    with localcontext() as ctx, monkeypatch.context() as guard:
        ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax = 3, ROUND_DOWN, -9, 9
        ctx.traps[Inexact] = ctx.traps[Rounded] = True
        ctx.clear_flags()
        ctx.flags[Inexact] = True
        saved = ctx.flags.copy(), ctx.traps.copy()
        guard.setattr(builtins, "__import__", no_model)
        for name in ("builtins.open", "socket.socket", "subprocess.Popen"):
            guard.setattr(name, forbidden)
        alias = args["score_at"].astimezone(timezone(timedelta(hours=5, minutes=45)))
        assert (
            reliability.assess_pooled_logistic_reliability(**(args | {"score_at": alias}))
            == expected
        )
        assert (ctx.flags, ctx.traps) == saved
    assert {field.name for field in fields(expected)} == {"pooled", "baseline", "logistic"}
    assert {field.name for field in fields(expected.logistic)} == {
        "n",
        "up_count",
        "bins",
        "ece_exact",
        "ece",
    }
    with pytest.raises(FrozenInstanceError):
        expected.logistic.bins[0].n = 99

"""Train-only five-column population scaling from genuine synthetic S56 input receipts."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, ROUND_UP, Context, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction

import pytest
from test_phase4_weekly_correlation import US
from test_phase4_weekly_daily_feature_fold import (
    ANCHORS,
    CLOSE,
    END,
    HOLD,
    OPEN,
    PLAN,
    ROWS,
    T1,
    T2,
    V1,
    V2,
    _april_evidence,
    _fold,
    _strip,
    _swap,
)
from test_phase4_weekly_research import SERIES, fix

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_daily_scaler import prepare_weekly_daily_scaling
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

D = Decimal
F = Fraction
THREE = DevelopmentPlan(HOLD.cutoff, (BaselineWindow(V2.cutoff, END.cutoff),))


def _scale(rows=ROWS, anchors=ANCHORS, plan=PLAN, target="MONDAY_GAP"):
    return prepare_weekly_daily_scaling(
        series_id=SERIES, target=target, plan=plan, anchors=anchors, rows=rows
    )


def _d(q):
    return D(q.numerator) / D(q.denominator)


def _once(q, variance=None):
    # Independent high-precision direct definition, NOT a root of a rounded
    # squared z. These fixtures' finite projections are separated from ties.
    with localcontext(Context(prec=180, rounding=ROUND_HALF_EVEN)):
        v = _d(q) if variance is None else _d(q) / _d(variance).sqrt()
        with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
            return +v if v else D(0)


def _sqrt(q):
    with localcontext(Context(prec=180, rounding=ROUND_HALF_EVEN)):
        ans = _d(q).sqrt()
        with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
            return +ans


def _cohort(mondays=(1, 2, 4, 3), prior=1, *, mutated_val_tuesday=False):
    # Consecutive synthetic full weeks. Every Friday closes at prior, so each
    # Monday is comparable without creating conflicting duplicated Fridays.
    vals = [prior]
    for i, m in enumerate(mondays):
        tue = 3 * m if i == 3 and mutated_val_tuesday else 2 * m
        vals.extend((m, tue, 2 * m, 4 * m, prior))
    data = []
    for i, value in enumerate(vals):
        data.append(replace(CLOSE[i], price=D(value)))
    return (*data, *OPEN)


def _moments(xs):
    mu = sum(xs, F(0)) / len(xs)
    # Centered squared deviations, independent of product's raw-moment formula.
    var = sum(((x - mu) ** 2 for x in xs), F(0)) / len(xs)
    return mu, var


def test_hand_computed_population_scaler_uses_only_training_and_five_independent_weekdays():
    data = _cohort(mutated_val_tuesday=True)
    r = _scale(data, (T1, T2, V1, V2), THREE)
    assert r.reason is None and all(s.reason is None for s in (*r.train, *r.validation))
    fit = r.fit
    assert (fit.version, fit.fit_at, fit.basis, fit.n_train) == (
        "weekly-daily-population-scaler-v1",
        V2.cutoff,
        (SERIES, "USD", "split", "v1"),
        3,
    )
    assert len(fit.columns) == 5
    c0 = fit.columns[0]  # Raw Monday returns 0,1,3; validation feature 2 is unseen at fit.
    assert (c0.mean_exact, c0.variance_exact, c0.scale) == (F(4, 3), F(14, 9), _sqrt(F(14, 9)))
    assert [s.z[0] for s in (*r.train, *r.validation)] == [
        _once(F(z, 3), F(14, 9)) for z in (-4, -1, 5, 2)
    ]
    c1 = fit.columns[1]
    assert (c1.mean_exact, c1.variance_exact, c1.scale) == (1, 0, D(1))
    assert [t.z[1] for t in r.train] == [D(0)] * 3
    # A constant train column is centered at its own mean with scale one,
    # not dropped or forced to zero for a different subsequent validation value.
    assert r.fold.validation[0].x[1] == 2 and r.validation[0].z[1] == 1
    for index, column in enumerate(fit.columns):
        xs = [row.x[index] for row in r.fold.train]
        mu, var = _moments(xs)
        assert type(column.mean_exact) is F and type(column.variance_exact) is F
        assert (column.mean_exact, column.variance_exact, column.scale) == (
            mu,
            var,
            _sqrt(var) if var else D(1),
        )
        for frozen, projected in zip(
            (*r.fold.train, *r.fold.validation), (*r.train, *r.validation), strict=True
        ):
            assert projected.anchor == frozen.anchor
            assert type(projected.z[index]) is D
            assert projected.z[index] == _once(frozen.x[index] - mu, var if var else None)
    assert r.fold == _fold(data, (T1, T2, V1, V2), "MONDAY_GAP", THREE)


@pytest.mark.parametrize("direction", ["large_origin", "near_minus_one"])
def test_distinct_raw_features_with_identical_display_decimals_still_have_nonzero_spread(direction):
    origin = 10**100
    if direction == "large_origin":
        data = _cohort((origin, origin + 1, origin + 3, origin + 4), 1)
        a, b = F(origin - 1), F(origin)
    else:
        data = _cohort((1, 2, 3, 4), origin)
        a, b = F(1, origin) - 1, F(2, origin) - 1
    r = _scale(data, (T1, T2, V1))
    mu, var = _moments([a, b])
    col = r.fit.columns[0]
    assert a != b and _once(a) == _once(b)
    assert (col.mean_exact, col.variance_exact, col.scale) == (mu, var, _sqrt(var))
    assert (r.train[0].z[0], r.train[1].z[0]) == (D(-1), D(1))
    assert r.validation[0].z[0] == (D(5) if direction == "large_origin" else D(3))
    # A wrong algorithm using printed values for centering cannot recover this.
    assert r.reason is None and var > 0


def test_single_training_week_is_not_empty_and_returns_unit_scale_per_column():
    data = _cohort()
    r = _scale(data, (T1, V2))
    assert r.reason is None and r.fit.n_train == 1
    assert all((c.variance_exact, c.scale) == (F(0), D(1)) for c in r.fit.columns)
    assert [c.mean_exact for c in r.fit.columns] == list(r.fold.train[0].x)
    (trained,) = r.train
    assert trained.z == (D(0),) * 5
    assert all(x.as_tuple() == D(0).as_tuple() for x in trained.z)
    expected = tuple(
        _once(x - mu) for x, mu in zip(r.fold.validation[0].x, r.fold.train[0].x, strict=True)
    )
    assert r.validation[0].z == expected


@pytest.mark.parametrize("anchors", [(), (V1, V2), (T1, V2)])
def test_no_training_rows_never_borrow_validation_to_fit_or_mask_existing_fold_reasons(anchors):
    data = _strip(ROWS, OPEN[0])  # T1 target, when present, cannot mature.
    r = _scale(data, anchors)
    assert (r.fit, r.reason, r.train) == (None, "no_training_rows", ())
    assert r.fold == _fold(data, anchors, "MONDAY_GAP")
    assert [s.anchor for s in r.validation] == [e.anchor for e in r.fold.validation]
    assert all((s.z, s.reason) == (None, "no_training_rows") for s in r.validation)
    if T1 in anchors:
        assert [(d.anchor, d.reason) for d in r.fold.dropped] == [(T1, "label_unavailable_at_fit")]


def test_mutating_validation_an_unused_monday_or_final_holdout_never_changes_fit_or_train():
    r = _scale(anchors=(T1, T2, V2, END, HOLD))
    quote = CLOSE[17]  # March 24, visible only to the validation vector.
    changed = _swap(ROWS, quote, replace(quote, price=D(333), ref="val-revision"))
    nxt = fix("after-validation", V2.cutoff + timedelta(days=3), "999")
    future = _april_evidence()
    poisoned = (*changed, nxt, replace(nxt, price=D(222)), *future, replace(future[-1], price=D(2)))
    edited = _scale(poisoned, (HOLD, T1, END, V2, T2))
    assert edited.fit == r.fit and edited.train == r.train and edited.fold.train == r.fold.train
    assert edited.validation[0].z != r.validation[0].z
    assert edited.validation[0].z[0] == r.validation[0].z[0]
    assert edited.validation[0].z[3:] == r.validation[0].z[3:]
    assert edited.fold.validation[0].feature_fixes[2].ref == "val-revision"


def test_equal_admission_and_changed_label_values_do_not_change_fitted_input_statistics():
    control = _scale(anchors=(T1, T2, V1, V2))
    changed = _scale(
        _swap(ROWS, OPEN[0], replace(OPEN[0], ref="monday-target-v2", price=D(160))),
        (T1, T2, V1, V2),
    )
    assert control.fold.train[0].label.return_pct != changed.fold.train[0].label.return_pct
    assert (control.fit, control.train, control.validation) == (
        changed.fit,
        changed.train,
        changed.validation,
    )
    # The report retains S56 labels in the raw train fold only, not scaled matrices.
    assert tuple(f.name for f in fields(changed.validation[0])) == ("anchor", "z", "reason")
    assert tuple(f.name for f in fields(changed.fit.columns[0])) == (
        "mean_exact",
        "variance_exact",
        "scale",
    )
    assert tuple(f.name for f in fields(changed)) == (
        "fold",
        "fit",
        "train",
        "validation",
        "reason",
    )
    with pytest.raises(FrozenInstanceError):
        changed.fit.n_train = 40
    with pytest.raises(FrozenInstanceError):
        changed.validation[0].z = ()


def test_excluded_training_rows_never_enter_the_moments_and_validation_drops_stay_visible():
    data = _strip(ROWS, CLOSE[3], CLOSE[18])  # Missing Wednesday in T1 and V2.
    r = _scale(data)
    assert r.fold == _fold(data, target="MONDAY_GAP")
    assert [(d.anchor, d.split, d.reason) for d in r.fold.dropped] == [
        (T1, "TRAIN", "incomplete_features"),
        (V2, "VALIDATION", "incomplete_features"),
    ]
    assert (
        r.fit.n_train == 1
        and [s.anchor for s in r.train] == [T2]
        and [s.anchor for s in r.validation] == [V1]
    )
    assert all(col.mean_exact == r.fold.train[0].x[i] for i, col in enumerate(r.fit.columns))


def test_scaling_does_not_change_caller_decimal_precision_traps_or_sticky_flags():
    baseline = _scale(_cohort(), (T1, T2, V1, V2), THREE)
    with localcontext() as c:
        c.prec = 2
        c.rounding = ROUND_UP
        c.clear_flags()
        c.traps[Inexact] = c.traps[Rounded] = True
        c.flags[Inexact] = True
        state = (dict(c.flags), dict(c.traps), c.prec, c.rounding)
        check = _scale(_cohort(), (V2, V1, T2, T1), THREE)
        assert state == (dict(c.flags), dict(c.traps), c.prec, c.rounding)
    assert check == baseline


def _numeric_tape(n, validation_denominators=(10**126 + 1987, 10**120 + 1)):
    # Calendar calls here only create physically admissible raw fixture dates;
    # numerical limits below are independently derived from particular ratios.
    prices = {}
    anchors = []
    current = date(2024, 1, 12)

    def put(stamp, value):
        if stamp in prices:
            assert prices[stamp].price == value
        else:
            prices[stamp] = fix("receipt-" + stamp.isoformat(), stamp, str(value))

    while len(anchors) < n + len(validation_denominators):
        week = [bounds(current - timedelta(days=i), XNYS_VERSION) for i in range(4, -1, -1)]
        after = bounds(current + timedelta(days=3), XNYS_VERSION)
        if all(week) and after:
            prior = next(
                s for i in range(7, 12) if (s := bounds(current - timedelta(days=i), XNYS_VERSION))
            )
            j = len(anchors)
            denominator = 10**120 + j + 1 if j < n else validation_denominators[j - n]
            put(prior[1], 1)
            for session, price in zip(week, (denominator, 1, 1, 1, 1), strict=True):
                put(session[1], price)
            put(after[0], 1)
            anchors.append(WeeklyAnchor(current, week[-1][1]))
        current += timedelta(days=7)
    cut = anchors[n].cutoff
    end = anchors[-1].cutoff + US
    plan = DevelopmentPlan(end + timedelta(days=7), (BaselineWindow(cut, end),))
    return tuple(prices.values()), tuple(anchors), plan


def _width(q):
    return max(q.numerator.bit_length(), q.denominator.bit_length())


@pytest.mark.parametrize("n", [41, 42])
def test_actual_raw_fractions_hit_training_and_validation_limits_separately_without_mocking_the_cap(
    n,
):
    tape, anchors, plan = _numeric_tape(n)
    r = _scale(tape, anchors, plan)
    assert len(r.fold.train) == n and len(r.fold.validation) == 2 and r.fold.dropped == ()
    xs = [F(1, 10**120 + i) - 1 for i in range(1, n + 1)]
    assert [week.x[1] for week in r.fold.train] == xs
    mu, var = _moments(xs)
    if n == 42:
        assert _width(var) == 33239 > 32768
        assert (r.fit, r.reason) == (None, "training_numeric_limit")
        assert all(
            (p.z, p.reason) == (None, "training_numeric_limit") for p in (*r.train, *r.validation)
        )
        return
    assert (_width(mu), _width(var)) == (16221, 32442)
    assert r.reason is None and r.fit.n_train == 41
    assert r.fit.columns[1].mean_exact == mu and r.fit.columns[1].variance_exact == var
    assert all(s.z is not None and s.reason is None for s in r.train)
    unseen = F(1, 10**126 + 1987) - 1
    assert r.fold.validation[0].x[1] == unseen
    assert _width((unseen - mu) ** 2) == 33238 > 32768  # Before reduction by the variance!
    assert _width((unseen - mu) ** 2 / var) == 32448 < 32768
    assert (r.validation[0].z, r.validation[0].reason) == (None, "validation_numeric_limit")
    assert r.validation[1].reason is None and r.validation[1].z == r.train[0].z
    without_bad = _scale(tape, (*anchors[:n], anchors[-1]), plan)
    assert without_bad.fit == r.fit and without_bad.train == r.train
    assert without_bad.validation == (r.validation[1],)


@pytest.mark.parametrize("numerator_offset", [1, 3])
@pytest.mark.parametrize("sign", [-1, 1])
def test_signed_nonconstant_z_uses_half_even_at_a_real_35th_decimal_midpoint(
    numerator_offset, sign
):
    p = 2**35
    a = sign * (p - numerator_offset)
    # Training Monday ratios are 0 and 2 (mean=1, population scale=1).
    # Validation gives x=1+a/p: z is therefore a/p exactly.
    data = _cohort((p, 3 * p, 2 * p + a, p), p)
    r = _scale(data, (T1, T2, V1))
    col = r.fit.columns[0]
    assert (col.mean_exact, col.variance_exact, col.scale) == (1, 1, D(1))
    with localcontext(Context(prec=80, rounding=ROUND_HALF_EVEN)):
        precise = D(a) / D(p)
    assert precise.as_tuple().exponent == -35 and precise.as_tuple().digits[-1] == 5
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        expected = +precise
    assert r.validation[0].z[0] == expected
    assert expected.as_tuple().digits[-1] % 2 == 0


def test_exact_reduced_intermediate_width_32768_is_admissible_and_32769_is_local_only():
    denoms = (2**166 + 13, 2**163 + 11, 2**165 + 7)
    tape, anchors, plan = _numeric_tape(41, denoms)
    r = _scale(tape, anchors, plan)
    xs = [F(1, 10**120 + i) - 1 for i in range(1, 42)]
    mu, var = _moments(xs)
    assert r.reason is None and r.fit.n_train == 41
    assert all(t.z is not None for t in r.train)
    for original, projection, denom, width in zip(
        r.fold.validation, r.validation, denoms, (32767, 32768, 32769), strict=True
    ):
        value = F(1, denom) - 1
        assert original.x[1] == value
        square = (value - mu) ** 2
        assert _width(square) == width
        assert _width(square / var) < 32768
        if width <= 32768:
            assert projection.reason is None and projection.z is not None
        else:
            assert (projection.reason, projection.z) == ("validation_numeric_limit", None)

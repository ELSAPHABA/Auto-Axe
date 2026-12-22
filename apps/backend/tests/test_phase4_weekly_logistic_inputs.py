"""Synthetic, mature training matrices and label-free validation features; no model fit."""

from dataclasses import FrozenInstanceError, fields, replace
from decimal import ROUND_UP, Decimal, Inexact, Rounded, localcontext

import pytest
from test_phase4_weekly_correlation import (
    ANCHORS,
    FIT,
    HOLD,
    PLAN,
    SERIES,
    US,
    _fix,
    _pairs,
    _raw,
    _t,
)

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_inputs import prepare_development_logistic_inputs

D = Decimal
V = WeeklyAnchor(FIT.date(), FIT)
H = WeeklyAnchor(HOLD.date(), HOLD)
V_FIX = _fix(FIT, 150, "validation-fri")
TRAIN = _pairs((90, 90, 110, 110), (-1, 0, 1, 6))
PINS = (*ANCHORS, V, H)


def _run(rows, **changes):
    args = dict(series_id=SERIES, target="MONDAY_INTRADAY", plan=PLAN, anchors=PINS, rows=rows)
    return prepare_development_logistic_inputs(**(args | changes))


def test_training_only_mean_scale_and_label_free_features_are_not_a_fitted_probability():
    got = _run((*TRAIN, V_FIX))
    assert (got.series_id, got.target, got.window, got.holdout_start) == (
        SERIES,
        "MONDAY_INTRADAY",
        PLAN.windows[0],
        HOLD,
    )
    assert got.reason is None
    scaler = got.preprocessing
    # Population SD is 10 for [90,90,110,110], not the sample SD.
    assert (scaler.mean, scaler.stddev, scaler.scale) == (D(100), D(10), D(10))
    assert scaler.basis == (SERIES, "USD", "split", "v1")
    assert scaler.train_refs == tuple(row.ref for row in TRAIN[::3])
    assert tuple(w.anchor for w in got.train) == ANCHORS
    assert tuple(w.x for w in got.train) == (D(-1), D(-1), D(1), D(1))
    assert tuple(w.y for w in got.train) == (0, 0, 1, 1)
    assert all(type(w.x) is float and type(w.y) is int for w in got.train)
    assert (got.n_train, got.n_validation) == (4, 1)
    assert tuple(w.feature_ref for w in got.train) == tuple(row.ref for row in TRAIN[::3])
    assert tuple(w.label_refs for w in got.train) == tuple(
        (TRAIN[i + 1].ref, TRAIN[i + 2].ref) for i in range(0, 12, 3)
    )
    assert tuple(w.known_at for w in got.train) == tuple(row.ingested_at for row in TRAIN[2::3])
    assert got.validation[0].reason is None and type(got.validation[0].x) is float
    assert [(w.anchor, w.feature_ref, w.x) for w in got.validation] == [(V, V_FIX.ref, D(5))]
    assert _run((*TRAIN, V_FIX)[::-1], anchors=PINS[::-1]) == got


def test_changing_only_validation_feature_changes_only_its_standardized_value():
    ref = _run((*TRAIN, V_FIX))
    bigger = _run((*TRAIN, replace(V_FIX, price=D(170), ref="alternative-validation")))
    assert (bigger.train, bigger.preprocessing) == (ref.train, ref.preprocessing)
    assert bigger.validation[0].x == D(7)
    assert _run(TRAIN).train == ref.train and _run(TRAIN).validation == ()


def test_validation_monday_outcome_noise_and_all_final_holdout_mutations_are_inert():
    old = _run((*TRAIN, V_FIX))
    mo, mc = _t("2026-03-30", "13:30"), _t("2026-03-30", "20:00")
    future = (
        _fix(mo, 80000, "val-open"),
        _fix(mc, 3, "val-close-a"),
        _fix(mc, 999, "val-close-b"),
        _fix(HOLD, 90, "holdout-a"),
        _fix(HOLD, 4, "holdout-b"),
        replace(TRAIN[0], revision=99, ref="late-training", available_at=HOLD),
    )
    assert _run((*future, V_FIX, *TRAIN), anchors=(*PINS, H)) == old


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_strict_training_label_maturity_and_target_specific_inclusion(clock):
    rows = list(TRAIN)
    rows[-1] = replace(rows[-1], **{clock: FIT})
    omitted = _run((*rows, V_FIX))
    assert omitted.n_train == 3
    assert _run((*rows, V_FIX), target="MONDAY_GAP").n_train == 4
    rows[-1] = replace(rows[-1], **{clock: FIT - US})
    included = _run((*rows, V_FIX))
    assert included.n_train == 4
    assert included.train[-1].y


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_validation_feature_clock_is_inclusive_at_friday_anchor_and_no_later(clock):
    vlate = replace(V_FIX, **{clock: FIT + US})
    assert not _run((*TRAIN, vlate)).validation
    va = replace(V, cutoff=FIT + US)
    visible = _run((*TRAIN, vlate), anchors=(*ANCHORS, va))
    assert (visible.validation[0].anchor, visible.validation[0].x) == (va, D(5))
    assert _run((*TRAIN, V_FIX)).validation[0].feature_ref == V_FIX.ref


def test_after_anchor_revision_cannot_rewrite_training_friday_but_visible_nonfinal_invalidates():
    old = _run((*TRAIN, V_FIX))
    late = replace(
        TRAIN[0], revision=2, ref="new", price=D(999), ingested_at=ANCHORS[0].cutoff + US
    )
    assert _run((*TRAIN, V_FIX, late)) == old
    retired = replace(late, ingested_at=ANCHORS[0].cutoff, final=False)
    assert _run((*TRAIN, V_FIX, retired)).n_train == 3


@pytest.mark.parametrize(
    ("features", "returns", "limit", "why"),
    [
        ((100, 100, 100, 100), (-1, 0, 1, 2), 0, "insufficient_training_rows"),
        ((100, 100, 100, 100), (-1, 0, 1, 2), 1, "insufficient_training_rows"),
        ((100, 100, 100, 100), (0, 0, 0, 0), 4, "single_training_class"),
        ((90, 90, 110, 110), (1, 2, 3, 4), 4, "single_training_class"),
        ((100, 100, 100, 100), (-1, 0, 1, 2), 4, "constant_training_feature"),
    ],
)
def test_whole_abstention_retains_counts_and_no_partially_released_matrices(
    features, returns, limit, why
):
    raw = _pairs(features, returns)[: 3 * limit]
    r = _run((*raw, V_FIX))
    assert (r.n_train, r.n_validation, r.reason) == (limit, 1, why)
    assert (r.preprocessing, r.train, r.validation) == (None, (), ())


@pytest.mark.parametrize(
    ("target", "labels"),
    [
        ("MONDAY_GAP", (False, True, False, False)),
        ("MONDAY_CLOSE", (False, True, False, True)),
        ("MONDAY_INTRADAY", (False, False, True, True)),
    ],
)
def test_one_fixed_target_only_and_zero_returns_are_negative_class(target, labels):
    rows = _raw((100, 200, 300, 400), (100, 210, 270, 400), (95, 205, 290, 401))
    got = _run(rows, target=target)
    assert tuple(w.y for w in got.train) == labels


def test_incompatible_basis_and_sole_foreign_validation_do_not_become_admitted_features():
    with pytest.raises(ValueError):
        _run((*TRAIN, replace(V_FIX, generation="wrong")))
    poisoned = (replace(TRAIN[0], currency="EUR"), *TRAIN[1:])
    with pytest.raises(ValueError):
        _run(poisoned)
    assert not _run((*TRAIN, replace(V_FIX, series_id="compatible"))).validation


def test_minimum_two_distinct_training_features_with_both_outcomes_are_sufficient():
    rows = _pairs((90, 110, 120, 130), (-1, 1, 1, 1))[:6]
    r = _run(rows)
    assert (r.n_train, r.n_validation, r.reason, r.validation) == (2, 0, None, ())
    assert [w.x for w in r.train] == [-1.0, 1.0]


def test_distinct_raw_training_prices_must_not_collapse_to_the_same_binary64_input():
    prices = (100, 200, 300, D("300." + "0" * 27 + "1"))
    rows = _pairs(prices, (-1, 0, 1, 6))
    r = _run((*rows, V_FIX))
    assert (r.n_train, r.n_validation, r.reason) == (4, 1, "unsupported_projection")
    assert (r.preprocessing, r.train, r.validation) == (None, (), ())


def test_nonzero_z_underflow_to_zero_blocks_the_entire_training_matrix():
    tiny = D("100." + "0" * 399 + "1")
    # The S10 Decimal34 mean is 100. The second observation differs from 100
    # by 1e-400 and so has a truly nonzero Decimal z-score but binary64 zero.
    r = _run((*_pairs((1, tiny, 99, 200), (-1, 0, 1, 6)), V_FIX))
    assert (r.reason, r.n_train, r.n_validation, r.train, r.validation) == (
        "unsupported_projection",
        4,
        1,
        (),
        (),
    )


@pytest.mark.parametrize("price", [D("1E+400"), D("100." + "0" * 399 + "1")])
def test_validation_overflow_or_nonzero_underflow_abstains_only_on_that_projection(price):
    control = _run((*TRAIN, V_FIX))
    r = _run((*TRAIN, replace(V_FIX, price=price)))
    assert (r.n_train, r.n_validation, r.reason) == (4, 1, None)
    assert (r.preprocessing, r.train) == (control.preprocessing, control.train)
    assert [(w.anchor, w.feature_ref, w.x, w.reason) for w in r.validation] == [
        (V, V_FIX.ref, None, "unsupported_projection"),
    ]
    # An exact zero z-score is fully usable, not an underflow.
    mean = _run((*TRAIN, replace(V_FIX, price=D(100)))).validation[0]
    assert mean.x == 0.0 and mean.reason is None


@pytest.mark.parametrize(
    "change",
    [
        {"target": "unsupported"},
        {"series_id": ""},
        {"plan": DevelopmentPlan(HOLD, ())},
        {"plan": DevelopmentPlan(HOLD, (BaselineWindow(FIT, HOLD), BaselineWindow(FIT, HOLD)))},
    ],
)
def test_invalid_fit_scope_is_not_a_mere_insufficient_class_abstention(change):
    with pytest.raises(ValueError):
        _run((), **change)


def test_validation_has_no_labels_and_preparation_has_no_fit_import_or_external_effect(monkeypatch):
    import builtins

    def no_effect(*args, **kwargs):
        pytest.fail("model dependency or external I/O in input-only fixture preparation")

    original = builtins.__import__

    def no_model(name, *args, **kwargs):
        if name.split(".")[0] == "sklearn":
            no_effect()
        return original(name, *args, **kwargs)

    with localcontext() as context, monkeypatch.context() as guard:
        context.prec, context.rounding = 3, ROUND_UP
        context.traps[Inexact] = context.traps[Rounded] = True
        context.flags[Inexact] = True
        before = (dict(context.flags), dict(context.traps))
        guard.setattr(builtins, "__import__", no_model)
        for name in ("builtins.open", "socket.socket", "subprocess.Popen"):
            guard.setattr(name, no_effect)
        r = _run((*TRAIN, V_FIX))
        assert (dict(context.flags), dict(context.traps)) == before
    assert tuple(f.name for f in fields(r)) == (
        "series_id",
        "target",
        "window",
        "holdout_start",
        "n_train",
        "n_validation",
        "preprocessing",
        "train",
        "validation",
        "reason",
    )
    assert tuple(f.name for f in fields(r.train[0])) == (
        "anchor",
        "feature_ref",
        "label_refs",
        "known_at",
        "x",
        "y",
    )
    assert tuple(f.name for f in fields(r.validation[0])) == (
        "anchor",
        "feature_ref",
        "x",
        "reason",
    )
    with pytest.raises(FrozenInstanceError):
        r.validation[0].x = 0.0


def test_noninteger_ready_coordinates_are_binary64_projections_of_training_only_population_scaler():
    rows = _pairs((1, 2, 3, 4), (-1, 0, 1, 2))
    r = _run((*rows, replace(V_FIX, price=D(5))))
    with localcontext() as independent:
        independent.prec = 100
        sqrt5 = D(5).sqrt()
        train_expected = tuple(float(D(k) / sqrt5) for k in (-3, -1, 1, 3))
        validation_expected = float(sqrt5)
    assert (r.preprocessing.mean, tuple(w.x for w in r.train), r.validation[0].x) == (
        D("2.5"),
        train_expected,
        validation_expected,
    )


@pytest.mark.parametrize(
    ("shifts", "reason"),
    [((0, 1, 2), "unsupported_projection"), ((-1, 0, 1), None)],
    ids=("rounded-away-center-offset", "equally-large-exact-center"),
)
def test_ready_data_requires_an_accurately_centered_projection_not_just_distinct_floats(
    shifts, reason
):
    from fractions import Fraction

    from autoaxe.domain.weekly_fold import build_weekly_fold
    from autoaxe.domain.weekly_preprocessing import fit_weekly_preprocessing

    baseline = 10**100
    prices = tuple(baseline + offset for offset in shifts)
    raw = _pairs((*prices, 100), (-2, 0, 3, 4))[:9]
    # Independent exact center from the supplied integers. Both fixtures have
    # population variance 2/3 and identical one-unit differences; only the
    # first one's exact center is not representable as a 34-digit Decimal.
    exact_center = Fraction(sum(prices), 3)
    assert sum((Fraction(x) - exact_center) ** 2 for x in prices) / 3 == Fraction(2, 3)
    source_fold = build_weekly_fold(SERIES, "MONDAY_INTRADAY", ANCHORS[:3], raw, FIT, HOLD)
    scaler = fit_weekly_preprocessing(source_fold.train, FIT)
    assert Fraction(scaler.mean) == baseline
    assert (exact_center - Fraction(scaler.mean)) == (1 if reason else 0)
    with localcontext() as work:
        work.prec = 34
        xs = tuple(float((D(x) - scaler.mean) / scaler.scale) for x in prices)
    assert len(set(xs)) == 3  # The earlier float-collision guard alone cannot catch this.

    got = _run((*raw, V_FIX))
    assert (got.n_train, got.n_validation, got.reason) == (3, 1, reason)
    if reason:
        assert (got.preprocessing, got.train, got.validation) == (None, (), ())
    else:
        assert got.preprocessing == scaler
        assert tuple(w.x for w in got.train) == xs
        assert xs[0] == -xs[2] and xs[1] == 0.0


@pytest.mark.parametrize(
    "delta", [-1, 0, 1], ids=("one-unit-below", "exactly-at", "one-unit-above")
)
@pytest.mark.parametrize("sign", [-1, 1])
def test_normalized_center_guard_is_strict_and_symmetric_at_exact_tolerance(delta, sign):
    from fractions import Fraction

    origin = 10**100
    unit = 10**60
    spread = (2**48) * unit
    offset = sign * (unit + delta)
    # Two equally weighted prices have true mean origin+offset and population
    # SD spread exactly. S10's Decimal34 representation rounds the mean to
    # origin; the normalized error equals abs(offset)/spread without any float.
    prices = (origin - spread + offset, origin + spread + offset)
    raw = _pairs((*prices, 100, 100), (-1, 1, 0, 1))[:6]
    exceeds = Fraction(abs(offset), spread) > Fraction(1, 2**48)
    assert exceeds == (delta == 1)
    result = _run(raw)
    assert (result.n_train, result.n_validation) == (2, 0)
    if exceeds:
        assert (result.reason, result.preprocessing, result.train, result.validation) == (
            "unsupported_projection",
            None,
            (),
            (),
        )
    else:
        assert result.reason is None and len(result.train) == 2
        assert (Fraction(result.preprocessing.mean), Fraction(result.preprocessing.scale)) == (
            origin,
            spread,
        )

"""Independent numerical fixtures for a supplied point on the L2 logistic objective."""

import math
from dataclasses import FrozenInstanceError, fields, replace
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext

import pytest
from test_phase4_weekly_correlation import ANCHORS, FIT, HOLD, PLAN, SERIES, US, _fix, _pairs, _t
from test_phase4_weekly_logistic_inputs import PINS, TRAIN, V_FIX, H

from autoaxe.domain.weekly_logistic_objective import check_development_logistic_objective

D = Decimal
INDEPENDENT = _pairs((90, 90, 110, 110), (-1, 2, -1, 6))
XS = (-1, -1, 1, 1)
DIRECTIONAL = (0, 0, 1, 1)
BALANCED = (0, 1, 0, 1)


def _run(rows=TRAIN, b=0.0, w=0.0, **changes):
    args = dict(
        series_id=SERIES,
        target="MONDAY_INTRADAY",
        plan=PLAN,
        anchors=PINS,
        rows=rows,
        intercept=b,
        coefficient=w,
    )
    return check_development_logistic_objective(**(args | changes))


def _decimal_reference(xs, ys, b, w):
    # Independent high-precision direct definition (safe at these deliberately
    # bounded inputs); does not copy any binary64 softplus/residual branches.
    with localcontext(Context(prec=120, rounding=ROUND_HALF_EVEN)):
        b, w = D.from_float(float(b)), D.from_float(float(w))
        loss, db, dw = D(0), D(0), D(0)
        for xf, y in zip(xs, ys, strict=True):
            x = D.from_float(float(xf))
            z = b + w * x
            signed = 1 - 2 * y
            loss += (1 + (signed * z).exp()).ln()
            err = D(signed) / (1 + (-signed * z).exp())
            db += err
            dw += x * err
        penalty = w * w / 2
        return tuple(map(float, (loss, penalty, loss + penalty, db, dw + w)))


def _metrics(d):
    return d.data_loss, d.penalty, d.objective, d.grad_intercept, d.grad_coefficient


def test_zero_supplied_point_is_log_two_per_row_and_gradient_uses_a_sum_not_a_mean():
    r = _run()
    assert (r.series_id, r.target, r.window, r.holdout_start, r.n_train, r.reason) == (
        SERIES,
        "MONDAY_INTRADAY",
        PLAN.windows[0],
        HOLD,
        4,
        None,
    )
    d = r.diagnostics
    assert _metrics(d) == (4 * math.log(2), 0.0, 4 * math.log(2), 0.0, -2.0)
    assert d.residual_inf == 2.0 and d.within_tolerance is False
    # The same two outcomes and x values once (not twice) halve the data term and gradients.
    short = _run((*TRAIN[:3], *TRAIN[-3:]), anchors=(ANCHORS[0], ANCHORS[3]))
    assert _metrics(short.diagnostics) == (2 * math.log(2), 0.0, 2 * math.log(2), 0.0, -1.0)


def test_stationary_supplied_zero_does_not_imply_training_took_place():
    # Two different prices, with one positive and one nonpositive at each.
    r = _run(INDEPENDENT)
    assert r.reason is None
    assert _metrics(r.diagnostics) == (4 * math.log(2), 0.0, 4 * math.log(2), 0.0, 0.0)
    assert (r.diagnostics.residual_inf, r.diagnostics.within_tolerance) == (0.0, True)


@pytest.mark.parametrize(("b", "w"), [(0.75, -1.25), (-0.5, 2.0), (1.25, 0.0), (0.0, 1.25)])
def test_independent_decimal_definition_and_parameter_specific_derivatives(b, w):
    d = _run(TRAIN, b, w).diagnostics
    expected = _decimal_reference(XS, DIRECTIONAL, b, w)
    for actual, oracle in zip(_metrics(d), expected, strict=True):
        assert actual == pytest.approx(oracle, rel=3e-15, abs=2e-15)
    assert d.penalty == w * w / 2
    assert d.residual_inf == max(abs(d.grad_intercept), abs(d.grad_coefficient))


def test_penalty_is_not_repeated_or_divided_by_sample_count_and_never_applies_to_intercept():
    # Same z values/distribution twice. Data doubles, but β²/2 and its
    # derivative β are charged only once; intercept has no penalty.
    two = _run(
        (*TRAIN[:3], *TRAIN[-3:]), b=2.0, w=1.5, anchors=(ANCHORS[0], ANCHORS[3])
    ).diagnostics
    four = _run(TRAIN, b=2.0, w=1.5).diagnostics
    assert four.data_loss == pytest.approx(2 * two.data_loss, rel=1e-15)
    assert four.penalty == two.penalty == 1.125
    assert four.grad_intercept == pytest.approx(two.grad_intercept * 2, rel=1e-15)
    assert four.grad_coefficient - 1.5 == pytest.approx((two.grad_coefficient - 1.5) * 2, abs=5e-16)
    assert _run(TRAIN, b=3.0, w=0).diagnostics.penalty == 0.0


@pytest.mark.parametrize(("b", "sign"), [(1000.0, 1), (-1000.0, -1)])
def test_saturating_intercept_can_be_diagnosed_without_exp_overflow(b, sign):
    d = _run(INDEPENDENT, b=b, w=0.0).diagnostics
    assert _metrics(d) == (2000.0, 0.0, 2000.0, sign * 2.0, 0.0)
    assert d.residual_inf == 2.0 and not d.within_tolerance


def test_correct_high_margins_preserve_small_positive_losses_and_class_stable_residuals():
    d = _run(TRAIN, b=0.0, w=40.0).diagnostics
    tiny_loss = 4 * math.log1p(math.exp(-40.0))
    assert tiny_loss > 0
    assert d.data_loss == pytest.approx(tiny_loss, rel=2e-15, abs=0)
    assert d.grad_intercept == 0.0  # Equal/opposite nonzero class residuals.
    skew = _run(TRAIN, b=10.0, w=50.0).diagnostics
    exact = _decimal_reference(XS, DIRECTIONAL, 10.0, 50.0)
    assert skew.grad_intercept == pytest.approx(exact[3], rel=2e-15, abs=0)
    assert skew.data_loss == pytest.approx(exact[0], rel=2e-15, abs=0)
    wrong = _run(TRAIN, w=-1000.0).diagnostics
    assert _metrics(wrong) == (4000.0, 500000.0, 504000.0, 0.0, -1004.0)


@pytest.mark.parametrize(
    ("slope", "near"), [(4e-7, True), (-4e-7, True), (6e-7, False), (-6e-7, False)]
)
def test_stationarity_diagnostic_uses_both_sum_gradients_at_fixed_scale(slope, near):
    d = _run(INDEPENDENT, w=slope).diagnostics
    expected = _decimal_reference(XS, BALANCED, 0.0, slope)
    assert d.grad_intercept == 0.0
    assert d.grad_coefficient == pytest.approx(expected[-1], abs=6e-16)
    assert d.within_tolerance is near
    assert (d.residual_inf <= 1e-6) == near


@pytest.mark.parametrize("key", ["intercept", "coefficient"])
@pytest.mark.parametrize(
    "bad", [True, None, "1", D(1), float("nan"), float("inf"), float("-inf"), 2**53 + 1, 2**1024]
)
def test_malformed_or_inexactly_projected_coefficients_fail_even_if_empty(key, bad):
    with pytest.raises(ValueError):
        _run((), **{key: bad})


def test_exact_native_integers_outside_53_bit_range_are_accepted_when_representable():
    result = _run(INDEPENDENT, b=2**54, w=0)
    assert result.reason is None
    assert type(result.intercept) is type(result.coefficient) is float
    assert (result.intercept, result.coefficient) == (float(2**54), 0.0)


@pytest.mark.parametrize(("b", "w"), [(1e308, 0.0), (0.0, 1e200), (-1e308, 1e308)])
def test_nonfinite_computation_with_valid_coefficients_is_not_reported_as_stationary(b, w):
    r = _run(TRAIN, b, w)
    assert (r.n_train, r.diagnostics, r.reason) == (4, None, "unsupported_arithmetic")


@pytest.mark.parametrize(
    ("rows", "why", "n"),
    [
        ((), "insufficient_training_rows", 0),
        (_pairs((90, 90, 110, 110), (-1, 0, -2, 0)), "single_training_class", 4),
        (_pairs((100, 100, 100, 100), (-1, 0, 2, 3)), "constant_training_feature", 4),
    ],
)
def test_s49_reasons_propagate_without_fabricated_loss_or_gradient(rows, why, n):
    r = _run(rows, b=1, w=2)
    assert (r.n_train, r.reason, r.diagnostics) == (n, why, None)


def test_training_only_evaluation_ignores_conflicting_validation_and_heldout_truth():
    control = _run(TRAIN, b=-0.4, w=0.7)
    # Foreign basis/conflicting validation Friday would be rejected by S49
    # if included in a validation matrix. This operation diagnoses training only.
    extra = (
        replace(V_FIX, generation="wrong"),
        replace(V_FIX, price=D("1E+400")),
        _fix(_t("2026-03-30", "20:00"), 5, "validation-close-a"),
        _fix(_t("2026-03-30", "20:00"), 500, "validation-close-b"),
        _fix(HOLD, 1, "holdout-a"),
        _fix(HOLD, 999, "holdout-b"),
        replace(TRAIN[-1], available_at=FIT, revision=2, final=False),
    )
    assert _run((*extra, *TRAIN), b=-0.4, w=0.7, anchors=(*PINS, H)) == control
    known = replace(extra[-1], available_at=FIT - US)
    assert _run((*TRAIN, known), b=-0.4, w=0.7).n_train == 3


def test_results_contain_no_coefficients_other_than_the_supplied_pair_or_any_forecast(monkeypatch):
    import builtins

    original = builtins.__import__

    def no_effect(*args, **kwargs):
        pytest.fail("fitting dependency or external I/O in supplied-point diagnostics")

    def no_model(name, *args, **kwargs):
        if name.split(".")[0] == "sklearn":
            no_effect()
        return original(name, *args, **kwargs)

    with monkeypatch.context() as guard:
        guard.setattr(builtins, "__import__", no_model)
        for name in ("builtins.open", "socket.socket", "subprocess.Popen"):
            guard.setattr(name, no_effect)
        out = _run(b=-0.25, w=0.5)
    assert (out.intercept, out.coefficient) == (-0.25, 0.5)
    assert tuple(f.name for f in fields(out)) == (
        "series_id",
        "target",
        "window",
        "holdout_start",
        "n_train",
        "intercept",
        "coefficient",
        "diagnostics",
        "reason",
    )
    assert tuple(f.name for f in fields(out.diagnostics)) == (
        "data_loss",
        "penalty",
        "objective",
        "grad_intercept",
        "grad_coefficient",
        "residual_inf",
        "within_tolerance",
    )
    with pytest.raises(FrozenInstanceError):
        out.diagnostics.within_tolerance = True


@pytest.mark.parametrize("b", [-30.0, 30.0])
def test_opposite_confidently_wrong_classes_preserve_representable_intercept_gradient_tails(b):
    # The S49 fit normalizes these two features to (-1,+1) with labels (0,1).
    # At b=-30, w=-120, their logits are +90 and -150. Adding the two
    # residuals as already-rounded binary64 ±1 would lose the entire gradient.
    # Their integer parts cancel; subtract the small tails independently.
    with localcontext(Context(prec=115, rounding=ROUND_HALF_EVEN)):
        q90 = D(-90).exp()
        q150 = D(-150).exp()
        tail_difference = float(q90 / (1 + q90) - q150 / (1 + q150))
    expected = math.copysign(tail_difference, b)
    rows = (*TRAIN[:3], *TRAIN[-3:])
    result = _run(rows, b=b, w=-120.0, anchors=(ANCHORS[0], ANCHORS[3]))
    assert result.n_train == 2 and result.reason is None
    assert abs(expected) == pytest.approx(8.194012623990515e-40, rel=3e-15, abs=0)
    assert result.diagnostics.grad_intercept == pytest.approx(expected, rel=3e-15, abs=0)


@pytest.mark.parametrize("sign", [-1.0, 1.0])
@pytest.mark.parametrize(("magnitude", "inside"), [(5e-7, True), (5.0000000000001e-7, False)])
def test_tiny_balanced_margins_do_not_flip_the_sum_gradient_stationarity_decision(
    sign, magnitude, inside
):
    # One of each class at each x=-1,+1 gives db=0 exactly. The slope
    # derivative is w+2*tanh(w/2), not the sum of four rounded 0.5 residuals.
    w = sign * magnitude
    with localcontext(Context(prec=120, rounding=ROUND_HALF_EVEN)):
        slope = D.from_float(w)
        ew = slope.exp()
        exact = slope + 2 * (ew - 1) / (ew + 1)
        assert (abs(exact) <= D.from_float(1e-6)) is inside
    d = _run(INDEPENDENT, w=w).diagnostics
    assert d.grad_intercept == 0.0
    assert d.grad_coefficient == pytest.approx(float(exact), rel=4e-16, abs=0)
    assert d.residual_inf == abs(d.grad_coefficient)
    assert d.within_tolerance is inside

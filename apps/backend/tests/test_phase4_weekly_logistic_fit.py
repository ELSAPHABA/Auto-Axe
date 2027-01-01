"""S78: bounded train-only L2 logistic fit, independent profiled Decimal optimum."""

import builtins
from dataclasses import FrozenInstanceError, fields, replace
from datetime import timedelta
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Context, Decimal, Inexact, Rounded, localcontext
from math import isfinite, log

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
from test_phase4_weekly_logistic_inputs import PINS, TRAIN, V_FIX, H

from autoaxe.domain import weekly_logistic_fit as fitter
from autoaxe.domain import weekly_logistic_objective as objective
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_inputs import prepare_development_logistic_inputs
from autoaxe.domain.weekly_logistic_objective import check_development_logistic_objective

D = Decimal
MODEL_VERSION = "weekly-logistic-l2-c1-v1"


def _args(rows=TRAIN, **changes):
    return (
        dict(series_id=SERIES, target="MONDAY_INTRADAY", plan=PLAN, anchors=PINS, rows=rows)
        | changes
    )


def fit(rows=TRAIN, **changes):
    return fitter.fit_development_logistic(**_args(rows, **changes))


def _train(args):
    # This is a separate call to the existing S49 contract, using training-only
    # data. The numeric optimum below is evaluated directly on the binary64
    # projection to avoid silently substituting different mathematical inputs.
    cutoff = args["plan"].windows[0].fit_at
    inputs = prepare_development_logistic_inputs(
        **(
            args
            | {
                "anchors": tuple(a for a in args["anchors"] if a.cutoff < cutoff),
                "rows": tuple(
                    r
                    for r in args["rows"]
                    if r.series_id == args["series_id"]
                    and r.available_at < cutoff
                    and r.ingested_at < cutoff
                ),
            }
        )
    )
    assert inputs.reason is None and inputs.preprocessing is not None
    assert not inputs.validation and inputs.n_validation == 0
    return inputs


def _decimal_objective(xs, ys, b, w):
    data = gb = gw = D(0)
    for x, y in zip(xs, ys, strict=True):
        z = b + w * x
        p = D(1) / (1 + (-z).exp())
        data += (1 + ((1 - 2 * y) * z).exp()).ln()
        gb += p - y
        gw += x * (p - y)
    penalty = w * w / 2
    return data, penalty, data + penalty, gb, gw + w


def _profiled_optimum(xs, ys):
    """Independent nested monotone root solves; no Newton/Hessian/line search.

    The intercept derivative is strictly increasing at fixed slope. L2 makes
    the profiled slope derivative strictly increasing; |w| <= sum(|x|).
    Bisection on these two scalar equations is an independent convex oracle.
    """
    with localcontext(Context(prec=72, rounding=ROUND_HALF_EVEN)):
        xs = tuple(D.from_float(float(x)) for x in xs)
        ys = tuple(map(D, ys))
        assert min(ys) == 0 and max(ys) == 1
        n_pos = sum(ys)
        max_x = max(map(abs, xs))

        def intercept(w):
            wx = tuple(w * x for x in xs)
            radius = abs(w) * max_x + 36
            low, high = -radius, radius
            for _ in range(58):
                b = (low + high) / 2
                value = sum((1 / (1 + (-b - q).exp()) for q in wx), D(0)) - n_pos
                if value < 0:
                    low = b
                else:
                    high = b
            return (low + high) / 2

        span = sum(map(abs, xs), D(0)) + 1
        left, right = -span, span
        for _ in range(58):
            w = (left + right) / 2
            b = intercept(w)
            dw = _decimal_objective(xs, ys, b, w)[-1]
            if dw < 0:
                left = w
            else:
                right = w
        w = (left + right) / 2
        b = intercept(w)
        oracle = _decimal_objective(xs, ys, b, w)
        assert max(abs(oracle[-1]), abs(oracle[-2])) < D("1e-10")
        return b, w, oracle


def _assert_success(result, args, *, oracle=True):
    inputs = _train(args)
    assert result.reason is None
    assert result.model_version == MODEL_VERSION
    assert (
        result.series_id,
        result.target,
        result.window,
        result.holdout_start,
        result.n_train,
    ) == (
        inputs.series_id,
        inputs.target,
        inputs.window,
        inputs.holdout_start,
        inputs.n_train,
    )
    assert type(result.iterations) is int and 0 <= result.iterations <= 64
    assert result.preprocessing == inputs.preprocessing
    assert type(result.intercept) is type(result.coefficient) is float
    assert isfinite(result.intercept) and isfinite(result.coefficient)
    checked = check_development_logistic_objective(
        **args, intercept=result.intercept, coefficient=result.coefficient
    )
    assert checked.reason is None and result.diagnostics == checked.diagnostics
    diagnostics = result.diagnostics
    assert diagnostics.within_tolerance and diagnostics.residual_inf <= 1e-6
    assert diagnostics.residual_inf == max(
        abs(diagnostics.grad_intercept), abs(diagnostics.grad_coefficient)
    )
    xs = tuple(row.x for row in inputs.train)
    ys = tuple(row.y for row in inputs.train)
    with localcontext(Context(prec=100, rounding=ROUND_HALF_EVEN)):
        dx = tuple(D.from_float(x) for x in xs)
        dy = tuple(map(D, ys))
        b, w = D.from_float(result.intercept), D.from_float(result.coefficient)
        independent = _decimal_objective(dx, dy, b, w)
        for actual, expected in zip(
            (
                diagnostics.data_loss,
                diagnostics.penalty,
                diagnostics.objective,
                diagnostics.grad_intercept,
                diagnostics.grad_coefficient,
            ),
            independent,
            strict=True,
        ):
            assert actual == pytest.approx(float(expected), rel=3e-13, abs=2e-12)
        assert max(abs(independent[-1]), abs(independent[-2])) <= D("0.00000100000001")
        # A unique finite convex optimum is expected for both labels and a
        # nonconstant feature; test local displacement in orthogonal directions.
        assert all(
            _decimal_objective(dx, dy, b + db, w + dw)[2] > independent[2]
            for db, dw in ((D(".05"), D(0)), (D("-.05"), D(0)), (D(0), D(".05")), (D(0), D("-.05")))
        )
        if oracle:
            b_star, w_star, best = _profiled_optimum(xs, ys)
            assert abs(b - b_star) <= D("0.00001")
            assert abs(w - w_star) <= D("0.00001")
            assert abs(independent[2] - best[2]) <= D("0.000000001")
    return inputs


@pytest.mark.parametrize(
    "features,labels",
    [
        ((90, 90, 110, 110), (0, 0, 1, 1)),
        ((90, 90, 110, 110), (1, 1, 0, 0)),
        ((90, 90, 110, 110), (0, 1, 0, 1)),
        ((90, 90, 110, 110), (0, 0, 0, 1)),
        ((90, 90, 110, 110), (1, 1, 1, 0)),
        ((1, 2, 3, 4), (0, 1, 1, 0)),
        ((1, 10, 100, 2000), (1, 0, 0, 1)),
        (("1e100", "3e100", "5e100", "7e100"), (0, 0, 1, 1)),
        (("1e-100", "3e-100", "5e-100", "7e-100"), (0, 0, 1, 1)),
    ],
)
def test_fitted_coefficients_match_independent_profiled_convex_optimum(features, labels):
    source = _pairs(features, tuple(1 if y else 0 for y in labels))
    result = fit(source)
    prepared = _assert_success(result, _args(source))
    assert tuple(row.y for row in prepared.train) == labels
    # Deterministic under permutations (existing fold chronologically orders rows).
    assert fit(source[::-1], anchors=PINS[::-1]) == result
    if features == (90, 90, 110, 110):
        assert tuple(row.x for row in prepared.train) == (-1.0, -1.0, 1.0, 1.0)


def test_stationary_intercept_initialization_leaves_unpenalized_prevalence_log_odds():
    # Each x=-1,+1 sees one success and one failure. The known optimum has
    # b=w=0. A nonstationary starting point is not needed or emitted.
    independent = _pairs((90, 90, 110, 110), (0, 1, 0, 1))
    result = fit(independent)
    assert (result.intercept, result.coefficient, result.iterations) == (0.0, 0.0, 0)
    assert result.diagnostics.residual_inf == 0.0
    assert result.diagnostics.objective == result.diagnostics.data_loss == 4 * log(2)
    assert result.diagnostics.penalty == 0.0


def test_directional_two_row_exact_fixed_penalty_not_mean_loss_or_penalized_intercept():
    source = (*TRAIN[:3], *TRAIN[-3:])
    anchors = (ANCHORS[0], ANCHORS[-1])
    result = fit(source, anchors=anchors)
    _assert_success(result, _args(source, anchors=anchors))
    # Analytic intercept symmetry and slope stationarity w=2/(1+exp(w)).
    from math import exp

    assert abs(result.intercept) < 1e-9 and result.coefficient > 0
    assert abs(result.coefficient - 2 / (1 + exp(result.coefficient))) <= 1e-6
    double = fit(TRAIN)
    assert double.coefficient > result.coefficient  # twice likelihood; penalty unchanged
    assert double.diagnostics.penalty == double.coefficient**2 / 2  # not divided by n
    assert double.diagnostics.objective == pytest.approx(
        double.diagnostics.data_loss + double.diagnostics.penalty
    )


# Explicit sixteen nonholiday Friday/Monday pairs across 2026 DST transition.
# No selection or calendar function from the product is used to create them.
DATES = (
    ("2026-01-30", "2026-02-02"),
    ("2026-02-06", "2026-02-09"),
    ("2026-02-27", "2026-03-02"),
    ("2026-03-06", "2026-03-09"),
    ("2026-03-13", "2026-03-16"),
    ("2026-03-20", "2026-03-23"),
    ("2026-03-27", "2026-03-30"),
    ("2026-04-10", "2026-04-13"),
    ("2026-04-17", "2026-04-20"),
    ("2026-04-24", "2026-04-27"),
    ("2026-05-01", "2026-05-04"),
    ("2026-05-08", "2026-05-11"),
    ("2026-05-15", "2026-05-18"),
    ("2026-06-05", "2026-06-08"),
    ("2026-06-12", "2026-06-15"),
    ("2026-06-26", "2026-06-29"),
)
LONG_FIT, LONG_HOLD = _t("2026-07-10", "20:00"), _t("2026-07-24", "20:00")
LONG_PLAN = DevelopmentPlan(LONG_HOLD, (BaselineWindow(LONG_FIT, LONG_HOLD),))


def _long(features, labels):
    pins, raw = [], []
    for i, ((fr, mon), x, y) in enumerate(zip(DATES, features, labels, strict=True)):
        friday = _t(fr, "21:00" if fr < "2026-03-08" else "20:00")
        open_at = _t(mon, "14:30" if mon < "2026-03-08" else "13:30")
        close_at = _t(mon, "21:00" if mon < "2026-03-08" else "20:00")
        pins.append(WeeklyAnchor(friday.date(), friday))
        raw.extend(
            (
                _fix(friday, x, f"{i}-fri"),
                _fix(open_at, 100, f"{i}-open"),
                _fix(close_at, 101 if y else 100, f"{i}-close"),
            )
        )
    return tuple(raw), tuple(pins)


@pytest.mark.parametrize("reverse", [False, True], ids=("rare-positive", "rare-negative"))
@pytest.mark.parametrize("high_leverage", [False, True], ids=("spread", "isolated-extreme"))
def test_unbalanced_longer_training_cohort_stays_finite_and_matches_oracle(reverse, high_leverage):
    labels = tuple(int(reverse) for _ in range(15)) + (int(not reverse),)
    features = ("1",) * 15 + ("1e100",) if high_leverage else tuple(range(1, 17))
    rows, anchors = _long(features, labels)
    args = _args(rows, anchors=anchors, plan=LONG_PLAN)
    result = fit(rows, anchors=anchors, plan=LONG_PLAN)
    prepared = _assert_success(result, args)
    assert prepared.n_train == 16 and sum(r.y for r in prepared.train) == (15 if reverse else 1)
    if high_leverage:
        assert len({row.x for row in prepared.train}) == 2
        assert max(abs(row.x) for row in prepared.train) > 3.8
    assert result.intercept < 0 if not reverse else result.intercept > 0
    assert result.coefficient > 0 if not reverse else result.coefficient < 0


@pytest.mark.parametrize("target", ["MONDAY_GAP", "MONDAY_CLOSE", "MONDAY_INTRADAY"])
def test_target_specific_signed_label_cohorts_use_only_mature_outcome(target):
    # Friday [100,200,300,400]; gap signs [0,1,0,0]; close [0,1,0,1]; intraday [0,0,1,1].
    rows = _raw((100, 200, 300, 400), (100, 210, 270, 400), (95, 205, 290, 401))
    result = fit(rows, target=target)
    chosen = _assert_success(result, _args(rows, target=target), oracle=False)
    assert (
        tuple(row.y for row in chosen.train)
        == {
            "MONDAY_GAP": (0, 1, 0, 0),
            "MONDAY_CLOSE": (0, 1, 0, 1),
            "MONDAY_INTRADAY": (0, 0, 1, 1),
        }[target]
    )


def _assert_abstention(result, reason, count):
    assert (result.reason, result.n_train, result.model_version) == (reason, count, MODEL_VERSION)
    assert (
        result.intercept is result.coefficient is result.diagnostics is result.preprocessing is None
    )


@pytest.mark.parametrize(
    "rows,reason,n",
    [
        ((), "insufficient_training_rows", 0),
        (TRAIN[:3], "insufficient_training_rows", 1),
        (_pairs((90, 90, 110, 110), (0, 0, 0, 0)), "single_training_class", 4),
        (_pairs((90, 90, 110, 110), (1, 2, 3, 4)), "single_training_class", 4),
        (_pairs((100, 100, 100, 100), (-1, 0, 1, 2)), "constant_training_feature", 4),
        (
            _pairs((100, 200, 300, D("300." + "0" * 27 + "1")), (-1, 0, 1, 6)),
            "unsupported_projection",
            4,
        ),
        (
            _pairs((1, D("100." + "0" * 399 + "1"), 99, 200), (-1, 0, 1, 6)),
            "unsupported_projection",
            4,
        ),
        (
            _pairs((10**100, 10**100 + 1, 10**100 + 2, 100), (-1, 0, 1, 6))[:9],
            "unsupported_projection",
            3,
        ),
    ],
)
def test_s49_input_abstentions_propagate_without_any_provisional_model(rows, reason, n):
    result = fit(rows)
    _assert_abstention(result, reason, n)
    assert result.iterations == 0


def test_exactly_centered_huge_offset_is_not_mistaken_for_unsupported_projection():
    values = (10**100 - 1, 10**100, 10**100 + 1, 100)
    rows = _pairs(values, (-1, 0, 1, 2))[:9]
    result = fit(rows)
    inputs = _assert_success(result, _args(rows))
    xs = tuple(row.x for row in inputs.train)
    assert xs[0] == -xs[2] and xs[1] == 0.0
    assert result.n_train == 3


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
@pytest.mark.parametrize("lag,admitted", [(-US, 4), (timedelta(0), 3), (US, 3)])
def test_fit_maturity_strict_on_both_clocks_and_known_zero_is_training_class(clock, lag, admitted):
    changed = replace(TRAIN[-1], **{clock: FIT + lag})
    source = (*TRAIN[:-1], changed)
    result = fit(source)
    assert result.n_train == admitted
    _assert_success(result, _args(source), oracle=False)
    # Exact known/open GAP does not depend on the delayed Monday close.
    gap = fit(source, target="MONDAY_GAP")
    assert gap.n_train == 4
    if lag < timedelta(0):
        assert result == fit()
    else:
        assert result == fit(TRAIN[:-1])


def test_train_only_prefilter_ignores_conflicting_validation_and_holdout_features_and_labels(
    monkeypatch,
):
    control = fit()
    contamination = (
        replace(V_FIX, generation="wrong"),
        replace(V_FIX, price=D("1e400")),
        _fix(_t("2026-03-30", "13:30"), 8000, "validation-open"),
        _fix(_t("2026-03-30", "20:00"), 1, "validation-close-a"),
        _fix(_t("2026-03-30", "20:00"), 999, "validation-close-b"),
        _fix(HOLD, 1, "holdout-a"),
        _fix(HOLD, 999, "holdout-b"),
        replace(TRAIN[-1], available_at=FIT, revision=99, final=False),
        replace(TRAIN[0], ingested_at=FIT, revision=98, price=D("1e1025")),
    )
    anchors = (*PINS, H, H)
    # Spy on real S49 entry. A validation feature must not even reach it;
    # this checks the boundary, rather than only equality of outputs.
    original = objective.prepare_development_logistic_inputs
    calls = []

    def guarded(**kwargs):
        assert all(a.cutoff < FIT for a in kwargs["anchors"])
        assert all(
            r.series_id == SERIES and r.available_at < FIT and r.ingested_at < FIT
            for r in kwargs["rows"]
        )
        calls.append(1)
        return original(**kwargs)

    monkeypatch.setattr(objective, "prepare_development_logistic_inputs", guarded)
    assert fit((*contamination, *TRAIN), anchors=anchors) == control
    assert calls
    # A correction visible strictly before fit should affect training, not
    # be accidentally ignored by an overly broad freeze policy.
    known = replace(contamination[-2], available_at=FIT - US)
    altered = fit((*TRAIN, known))
    assert altered.n_train == 3 and altered != control


def test_after_anchor_feature_revision_cannot_rewrite_admitted_price_and_nonfinal_earlier_blocks():
    control = fit()
    later = replace(
        TRAIN[0], revision=2, ref="late-friday", price=D(999), ingested_at=ANCHORS[0].cutoff + US
    )
    assert fit((*TRAIN, later)) == control
    known = replace(later, ingested_at=ANCHORS[0].cutoff, final=False)
    altered = fit((*TRAIN, known))
    assert altered.n_train == 3 and altered != control
    _assert_success(altered, _args((*TRAIN, known)), oracle=False)


def test_no_convergence_exhausts_fixed_budget_without_releasing_candidate_or_scaler(monkeypatch):
    assert fitter.MAX_FIT_ITERATIONS == 64
    monkeypatch.setattr(fitter, "MAX_FIT_ITERATIONS", 0)
    result = fit()
    _assert_abstention(result, "not_converged", 4)
    assert result.iterations == 0
    # Stationary initial point remains admissible without any update budget.
    balanced = _pairs((90, 90, 110, 110), (0, 1, 0, 1))
    zero = fit(balanced)
    assert zero.reason is None and zero.iterations == 0


def test_unsupported_s50_arithmetic_withholds_finite_candidate_and_scaler(monkeypatch):
    assert fit().reason is None
    monkeypatch.setattr(fitter, "_diagnostics", lambda *args: None)
    abstained = fit()
    _assert_abstention(abstained, "unsupported_arithmetic", 4)
    assert abstained.iterations == 0


@pytest.mark.parametrize(
    "change",
    [
        {"target": "unsupported"},
        {"series_id": ""},
        {"plan": DevelopmentPlan(HOLD, ())},
        {"plan": DevelopmentPlan(HOLD, (BaselineWindow(FIT, HOLD), BaselineWindow(FIT, HOLD)))},
        {"anchors": (*ANCHORS, ANCHORS[0])},
    ],
)
def test_invalid_fit_scope_not_a_silent_abstention(change):
    with pytest.raises(ValueError):
        fit((), **change)


def test_train_cap_above_1024_fails_before_solver_even_with_otherwise_valid_prep(monkeypatch):
    template = _train(_args())
    inflated = replace(template, n_train=1025)
    monkeypatch.setattr(objective, "prepare_development_logistic_inputs", lambda **kwargs: inflated)
    with pytest.raises(ValueError):
        fit()


def test_no_validation_prediction_dependency_io_or_ambient_context_mutation(
    monkeypatch,
):
    expected = fit()
    original = builtins.__import__

    def forbidden(*args, **kwargs):
        pytest.fail("external model dependency or I/O reached synthetic fit")

    def no_model(name, *args, **kwargs):
        if name.split(".")[0] in {"sklearn", "scipy", "numpy", "joblib", "threadpoolctl"}:
            forbidden()
        return original(name, *args, **kwargs)

    for sticky in (False, True):
        with localcontext() as ctx, monkeypatch.context() as guard:
            ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax = 3, ROUND_DOWN, -9, 9
            ctx.traps[Inexact] = ctx.traps[Rounded] = True
            ctx.clear_flags()
            ctx.flags[Inexact] = sticky
            before = ctx.flags.copy(), ctx.traps.copy(), ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax
            guard.setattr(builtins, "__import__", no_model)
            for name in ("builtins.open", "socket.socket", "subprocess.Popen"):
                guard.setattr(name, forbidden)
            result = fit()
            assert result == expected
            assert (ctx.flags, ctx.traps, ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax) == before
    assert {field.name for field in fields(expected)} == {
        "series_id",
        "target",
        "window",
        "holdout_start",
        "n_train",
        "intercept",
        "coefficient",
        "diagnostics",
        "reason",
        "iterations",
        "preprocessing",
        "model_version",
    }
    with pytest.raises(FrozenInstanceError):
        expected.intercept = 99.0


@pytest.mark.parametrize("finite_trial", [False, True], ids=("unsupported", "no-descent"))
def test_all_32_backtracking_trials_exhaust_fail_closed_without_releasing_model(
    monkeypatch, finite_trial
):
    assert fitter.MAX_LINE_SEARCH_STEPS == 32
    actual = fitter._diagnostics
    calls = []
    initial = None

    def stall(train, b, w):
        nonlocal initial
        calls.append((b, w))
        if initial is None:
            initial = actual(train, b, w)
            assert initial is not None and not initial.within_tolerance
            return initial
        # Test only the fail-closed branch; valid finite trials do not improve,
        # while unsupported arithmetic never produces a diagnostic candidate.
        return initial if finite_trial else None

    monkeypatch.setattr(fitter, "_diagnostics", stall)
    result = fit()
    _assert_abstention(result, "not_converged" if finite_trial else "unsupported_arithmetic", 4)
    assert result.iterations == 0
    assert len(calls) == 1 + 32 and len(set(calls)) == len(calls)


def test_nonstationary_candidate_after_one_accepted_update_is_withheld(monkeypatch):
    monkeypatch.setattr(fitter, "MAX_FIT_ITERATIONS", 1)
    result = fit()
    _assert_abstention(result, "not_converged", 4)
    assert result.iterations == 1

"""S79: fixed synthetic S78 validation issuance, independent binary64 sigmoid oracle."""

import builtins
from dataclasses import FrozenInstanceError, fields, replace
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Context, Decimal, Inexact, Rounded, localcontext
from math import isfinite, ulp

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
from test_phase4_weekly_logistic_inputs import PINS, TRAIN, V_FIX, H, V

from autoaxe.domain import weekly_logistic_fit as fit_module
from autoaxe.domain import weekly_logistic_inputs as inputs_module
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_fit import fit_development_logistic
from autoaxe.domain.weekly_logistic_issue import issue_development_logistic

D = Decimal
REVERSE = _pairs((90, 90, 110, 110), (1, 1, 0, 0))
INDEPENDENT = _pairs((90, 90, 110, 110), (0, 1, 0, 1))


def _args(rows=(*TRAIN, V_FIX), **changes):
    return (
        dict(series_id=SERIES, target="MONDAY_INTRADAY", plan=PLAN, anchors=PINS, rows=rows)
        | changes
    )


def issue(rows=(*TRAIN, V_FIX), **changes):
    return issue_development_logistic(**_args(rows, **changes))


def _one(rows=(*TRAIN, V_FIX), **changes):
    report = issue(rows, **changes)
    assert report.n_validation == len(report.predictions) == 1
    return report, report.predictions[0]


def _oracle(fit, feature):
    # Reconstruct the frozen S10 transformation using a fresh Decimal34
    # context, then use the admitted binary64 x and arithmetic margin exactly.
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        scaled = (feature.price - fit.preprocessing.mean) / fit.preprocessing.scale
    x = float(scaled)
    if not isfinite(x) or (x == 0 and scaled != 0):
        return None, None, "unsupported_projection"
    z = fit.intercept + fit.coefficient * x
    if not isfinite(z):
        return x, None, "nonfinite_logit"
    if z >= 1000 or z <= -1000:
        # Well past the respective binary64 saturation thresholds.
        return x, None, "probability_saturated"
    # Direct Decimal logistic definition, not exp(-abs(z)) branches.
    with localcontext(Context(prec=140, rounding=ROUND_HALF_EVEN)):
        p = float(1 / (1 + (-D.from_float(z)).exp()))
    if not 0 < p < 1:
        return x, None, "probability_saturated"
    return x, p, None


def _assert_selected(report, row, feature):
    assert row.feature == feature and row.feature_ref == feature.ref
    x, p, reason = _oracle(report.fit, feature)
    assert row.x == x and row.reason == reason
    if p is None:
        assert row.probability is None
    else:
        assert type(row.probability) is float and 0 < row.probability < 1
        assert abs(row.probability - p) <= 2 * ulp(p)
    assert max(feature.available_at, feature.ingested_at) <= row.anchor.cutoff


def _missing(row, reason="feature_unavailable"):
    assert row.feature is row.feature_ref is row.x is row.probability is None
    assert row.reason == reason


@pytest.mark.parametrize("price", ["90", "100", "110", "150", "99.125", "123.456789123456789"])
def test_real_fit_immutable_training_scaler_and_independent_sigmoid_for_selected_validation(price):
    feature = replace(V_FIX, price=D(price))
    rows = (*TRAIN, feature)
    report, row = _one(rows)
    assert (
        report.fit
        == fit_development_logistic(**_args(rows))
        == fit_development_logistic(**_args(TRAIN))
    )
    assert (report.fit.preprocessing.mean, report.fit.preprocessing.scale) == (D(100), D(10))
    assert report.fit.preprocessing.train_refs == tuple(r.ref for r in TRAIN[::3])
    assert report.fit.model_version == "weekly-logistic-l2-c1-v1"
    assert row.anchor == V
    _assert_selected(report, row, feature)
    assert issue(rows[::-1], anchors=PINS[::-1]) == report


def test_fit_is_frozen_when_validation_friday_changes_and_center_is_not_unknown():
    base, first = _one()
    equal = replace(V_FIX, price=D(100), ref="center-at-fit")
    revised = replace(V_FIX, price=D(170), ref="raised-validation")
    middle, centered = _one((*TRAIN, equal))
    later, changed = _one((*TRAIN, revised))
    assert base.fit == middle.fit == later.fit
    assert centered.x == 0.0 and centered.probability == 0.5 and centered.reason is None
    assert changed.x == 7.0 and changed.probability > first.probability
    assert changed.feature_ref == "raised-validation"


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_each_validation_clock_is_inclusive_at_own_anchor_not_window_end(clock):
    feature = replace(V_FIX, **{clock: FIT + US})
    old, absent = _one((*TRAIN, feature))
    _missing(absent)
    delayed_anchor = replace(V, cutoff=FIT + US)
    report, row = _one((*TRAIN, feature), anchors=(*ANCHORS, delayed_anchor, H))
    assert row.anchor == delayed_anchor and report.fit == old.fit
    _assert_selected(report, row, feature)
    assert row.probability is not None


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_highest_known_revision_selected_and_future_correction_cannot_replace_frozen_friday(clock):
    control = issue()
    newer = replace(V_FIX, ref="newer", revision=7, price=D(170), **{clock: FIT + US})
    assert issue((*TRAIN, newer, V_FIX)) == control
    timely = replace(newer, **{clock: FIT})
    report, row = _one((*TRAIN, V_FIX, timely))
    assert report.fit == control.fit and row.feature.revision == 7
    _assert_selected(report, row, timely)
    assert row.probability > control.predictions[0].probability
    # Latest visible unfinalized evidence suppresses the older valid quote.
    withdrawn = replace(timely, final=False)
    _, absent = _one((*TRAIN, V_FIX, withdrawn))
    _missing(absent)


@pytest.mark.parametrize(
    "field,value", [("currency", "EUR"), ("adjustment", "raw"), ("generation", "other")]
)
def test_latest_visible_basis_mismatch_rejects_without_falling_back_to_older_designated_basis(
    field, value
):
    mismatch = replace(V_FIX, ref="newer-wrong-basis", revision=3, **{field: value})
    for rows in ((*TRAIN, V_FIX, mismatch), (*TRAIN, mismatch, V_FIX)):
        with pytest.raises(ValueError, match="basis"):
            issue(rows)
    delayed = replace(mismatch, available_at=FIT + US)
    assert issue((*TRAIN, V_FIX, delayed)) == issue()
    selected_good = replace(V_FIX, revision=4, ref="corrected-good")
    report, row = _one((*TRAIN, V_FIX, mismatch, selected_good))
    _assert_selected(report, row, selected_good)


def test_duplicate_visible_conflict_rejected_but_identical_duplicates_are_idempotent():
    conflict = replace(V_FIX, ref="other-ref", price=D(160))
    with pytest.raises(ValueError, match="conflicting"):
        issue((*TRAIN, V_FIX, conflict))
    assert issue((*TRAIN, V_FIX, V_FIX)) == issue()
    assert issue((*TRAIN, V_FIX, replace(conflict, ingested_at=FIT + US))) == issue()


@pytest.mark.parametrize("reason", ("absent", "foreign", "before", "after", "nonfinal"))
def test_no_nearby_or_foreign_substitute_for_exact_final_validation_friday(reason):
    variants = {
        "absent": (),
        "foreign": (replace(V_FIX, series_id="foreign"),),
        "before": (_fix(FIT - US, 150, "before"),),
        "after": (_fix(FIT + US, 150, "after"),),
        "nonfinal": (replace(V_FIX, final=False),),
    }
    report, row = _one((*TRAIN, *variants[reason]))
    assert report.fit == issue().fit and row.anchor == V
    _missing(row)


# Wider development window with deliberately closed and incomplete weeks,
# and explicit validation_end earlier than final holdout.
END = _t("2026-06-12", "20:00")
LONG_HOLD = _t("2026-06-26", "20:00")
LONG_PLAN = DevelopmentPlan(LONG_HOLD, (BaselineWindow(FIT, END),))
VALID_DATES = (
    "2026-03-27",
    "2026-04-03",
    "2026-04-10",
    "2026-04-17",
    "2026-04-24",
    "2026-05-22",
    "2026-05-29",
    "2026-06-05",
)
VALID_ANCHORS = tuple(
    WeeklyAnchor(_t(day, "20:00").date(), _t(day, "20:00")) for day in VALID_DATES
)
END_ANCHOR = WeeklyAnchor(END.date(), END)
HOLD_ANCHOR = WeeklyAnchor(LONG_HOLD.date(), LONG_HOLD)


def test_predeclared_validation_weeks_include_missing_and_calendar_exclusions_in_order():
    # Apr3 Good Friday, May22 exact target Monday is Memorial Day, May29
    # incomplete feature week. Apr17 independently has no candidate. None may
    # be silently removed from the predeclared list or substituted.
    prices = tuple(
        _fix(anchor.cutoff, 120 + i, f"validation-{i}")
        for i, anchor in enumerate(VALID_ANCHORS)
        if i != 3
    )
    poison = (
        _fix(END, 999, "end-one"),
        _fix(END, 4, "end-conflict"),
        _fix(LONG_HOLD, 1, "hold-one"),
        _fix(LONG_HOLD, 2, "hold-conflict"),
    )
    anchors = (*ANCHORS, *VALID_ANCHORS[::-1], END_ANCHOR, END_ANCHOR, HOLD_ANCHOR, HOLD_ANCHOR)
    report = issue((*TRAIN, *prices, *poison), plan=LONG_PLAN, anchors=anchors)
    assert report.fit == fit_development_logistic(**_args(TRAIN, plan=LONG_PLAN, anchors=ANCHORS))
    assert report.n_validation == 8
    assert tuple(row.anchor for row in report.predictions) == VALID_ANCHORS
    for i, row in enumerate(report.predictions):
        if i in (1, 3, 5, 6):
            _missing(row)
        else:
            feature = next(p for p in prices if p.event_at == row.anchor.cutoff)
            _assert_selected(report, row, feature)
    assert set(row.feature_ref for row in report.predictions if row.feature is not None) == {
        "validation-0",
        "validation-2",
        "validation-4",
        "validation-7",
    }


def test_validation_duplicate_inside_window_rejects_but_outside_boundary_duplicates_inert():
    with pytest.raises(ValueError, match="duplicate"):
        issue(anchors=(*PINS, V))
    same_day_different_cut = replace(V, cutoff=V.cutoff + US)
    with pytest.raises(ValueError, match="duplicate"):
        issue(anchors=(*PINS, same_day_different_cut))
    assert issue(anchors=(*PINS, H, H)) == issue()


def test_validation_monday_and_holdout_tapes_cannot_enter_selection_or_rewrite_training(
    monkeypatch,
):
    expected = issue()
    noise = (
        _fix(_t("2026-03-30", "13:30"), 10000, "validation-open"),
        _fix(_t("2026-03-30", "20:00"), 1, "validation-close-a"),
        _fix(_t("2026-03-30", "20:00"), 999, "validation-close-b"),
        _fix(HOLD, "1e400", "holdout-high"),
        _fix(HOLD, 1, "holdout-conflict"),
        replace(TRAIN[-1], available_at=FIT, revision=99, final=False),
        replace(TRAIN[0], ingested_at=FIT, revision=98, price=D("1e1025")),
    )
    seen = []
    actual = inputs_module.build_weekly_fold

    def guarded(series_id, target, anchors, rows, fit_at, validation_end):
        # This S49 validation helper may be called with an empty set by S78,
        # and a single actual Friday by S79. No validation Monday or holdout
        # tapes may be offered to the fold builder.
        assert all(a.cutoff == FIT for a in anchors)
        assert all(r.event_at == FIT and r.series_id == SERIES and r.ref == V_FIX.ref for r in rows)
        seen.append((anchors, rows))
        return actual(series_id, target, anchors, rows, fit_at, validation_end)

    monkeypatch.setattr(inputs_module, "build_weekly_fold", guarded)
    assert issue((*noise, V_FIX, *TRAIN), anchors=(*PINS, H, H)) == expected
    assert any(anchors for anchors, _ in seen)


@pytest.mark.parametrize("target", ("MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"))
def test_each_target_uses_its_actual_independent_s78_model_without_cross_target_pooling(target):
    train = _raw((100, 200, 300, 400), (100, 210, 270, 400), (95, 205, 290, 401))
    feature = replace(V_FIX, price=D(450))
    rows = (*train, feature)
    report, row = _one(rows, target=target)
    assert report.fit.target == target
    assert report.fit == fit_development_logistic(**_args(rows, target=target))
    _assert_selected(report, row, feature)
    if target != "MONDAY_INTRADAY":
        assert report.fit != issue(rows, target="MONDAY_INTRADAY").fit


@pytest.mark.parametrize(
    "price,source,reason",
    [
        ("450", TRAIN, None),  # positive tail stays one ULP below 1
        ("460", TRAIN, "probability_saturated"),
        ("7200", REVERSE, None),  # genuinely positive subnormal negative tail
        ("7300", REVERSE, "probability_saturated"),
        ("1.77e309", TRAIN, "nonfinite_logit"),
        ("1.77e309", REVERSE, "nonfinite_logit"),
        ("1e400", TRAIN, "unsupported_projection"),
        ("100." + "0" * 399 + "1", TRAIN, "unsupported_projection"),
    ],
)
def test_numeric_boundary_has_strictly_interior_probability_or_explicit_unclipped_abstention(
    price, source, reason
):
    feature = replace(V_FIX, price=D(price))
    report, row = _one((*source, feature))
    _assert_selected(report, row, feature)
    assert row.reason == reason
    if price == "7200":
        assert 0 < row.probability < 2.2250738585072014e-308
    if price == "450":
        assert 1 - 2**-52 <= row.probability < 1
    if reason == "nonfinite_logit":
        assert isfinite(row.x) and not isfinite(
            report.fit.intercept + report.fit.coefficient * row.x
        )
    if reason == "probability_saturated":
        assert row.probability is None and isfinite(row.x)


def test_zero_slope_does_not_create_saturated_probability_from_finite_extreme_feature():
    price = replace(V_FIX, price=D("1.77e309"))
    report, row = _one((*INDEPENDENT, price))
    assert report.fit.intercept == report.fit.coefficient == 0.0
    assert isfinite(row.x) and row.x > 1e308
    assert row.probability == 0.5 and row.reason is None
    _assert_selected(report, row, price)
    _, unsupported = _one((*INDEPENDENT, replace(price, price=D("1e400"))))
    assert unsupported.reason == "unsupported_projection" and unsupported.probability is None


def test_numeric_abstention_is_row_local_other_friday_keeps_own_probability():
    second = _fix(_t("2026-04-10", "20:00"), 150, "second-valid")
    second_anchor = WeeklyAnchor(second.event_at.date(), second.event_at)
    anchors = (*ANCHORS, V, second_anchor)
    extreme = replace(V_FIX, price=D("1e400"))
    report = issue((*TRAIN, extreme, second), plan=LONG_PLAN, anchors=anchors)
    assert report.n_validation == 2
    first, other = report.predictions
    assert first.reason == "unsupported_projection" and first.feature == extreme
    _assert_selected(report, other, second)
    assert other.reason is None and other.probability is not None
    only = issue((*TRAIN, second), plan=LONG_PLAN, anchors=anchors)
    assert report.fit == only.fit and other == only.predictions[-1]
    _missing(only.predictions[0])


@pytest.mark.parametrize(
    "source,reason,n",
    [
        ((), "insufficient_training_rows", 0),
        (TRAIN[:3], "insufficient_training_rows", 1),
        (_pairs((90, 90, 110, 110), (0, 0, 0, 0)), "single_training_class", 4),
        (_pairs((100, 100, 100, 100), (0, 1, 0, 1)), "constant_training_feature", 4),
        (
            _pairs((100, 200, 300, D("300." + "0" * 27 + "1")), (0, 0, 1, 1)),
            "unsupported_projection",
            4,
        ),
    ],
)
def test_fit_abstentions_do_not_read_conflicting_validation_feature_payloads(source, reason, n):
    poison = (replace(V_FIX, generation="wrong"), replace(V_FIX, price=D("1e400")))
    report, row = _one((*source, *poison))
    assert report.fit.reason == reason and report.fit.n_train == n
    assert report.fit.intercept is report.fit.coefficient is report.fit.preprocessing is None
    _missing(row, "fit_abstained")
    assert report == issue(source)


@pytest.mark.parametrize("failure", ["not_converged", "unsupported_arithmetic"])
def test_fit_solver_fail_closed_result_never_issues_a_fallback_probability(monkeypatch, failure):
    if failure == "not_converged":
        monkeypatch.setattr(fit_module, "MAX_FIT_ITERATIONS", 0)
    else:
        monkeypatch.setattr(fit_module, "_diagnostics", lambda *args: None)
    report, row = _one()
    assert report.fit.reason == failure and report.fit.diagnostics is None
    _missing(row, "fit_abstained")


def test_not_a_second_fit_or_tuning_pass_for_multiple_validation_rows(monkeypatch):
    from autoaxe.domain import weekly_logistic_issue as module

    actual = module.fit_development_logistic
    calls = []

    def tracked(**kwargs):
        calls.append(kwargs)
        return actual(**kwargs)

    monkeypatch.setattr(module, "fit_development_logistic", tracked)
    second = _fix(_t("2026-04-10", "20:00"), 175, "second")
    second_anchor = WeeklyAnchor(second.event_at.date(), second.event_at)
    report = issue((*TRAIN, V_FIX, second), plan=LONG_PLAN, anchors=(*ANCHORS, V, second_anchor))
    assert len(calls) == 1 and report.n_validation == 2
    assert all(row.reason is None for row in report.predictions)


def test_exact_raw_caps_preflight_and_no_use_of_ignored_holdout_duplicates_or_foreign_rows():
    control = issue()
    anchors = (*PINS, *((H,) * (1024 - len(PINS))))
    rows = (*TRAIN, V_FIX)
    off_scope = replace(V_FIX, series_id="unused-foreign")
    padded = (*rows, *((off_scope,) * (8192 - len(rows))))
    assert issue(padded, anchors=anchors) == control
    with pytest.raises(ValueError):
        issue(padded, anchors=(*anchors, H))
    with pytest.raises(ValueError):
        issue((*padded, off_scope), anchors=anchors)
    with pytest.raises(ValueError):
        issue(list(rows))
    with pytest.raises(ValueError):
        issue(rows, anchors=list(PINS))


@pytest.mark.parametrize(
    "change",
    [
        {"target": "unknown-target"},
        {"series_id": ""},
        {"plan": DevelopmentPlan(HOLD, ())},
        {"plan": DevelopmentPlan(HOLD, (BaselineWindow(FIT, HOLD), BaselineWindow(FIT, HOLD)))},
        {"anchors": (*ANCHORS, ANCHORS[0], V)},
    ],
)
def test_invalid_scope_is_not_a_prediction_or_fit_abstention(change):
    with pytest.raises(ValueError):
        issue((), **change)


def test_result_immutable_label_free_only_and_no_dependency_external_io_or_global_context_change(
    monkeypatch,
):
    expected = issue()
    original = builtins.__import__

    def forbidden(*args, **kwargs):
        pytest.fail("external model dependency or I/O reached synthetic issuance")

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
            saved = ctx.flags.copy(), ctx.traps.copy(), ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax
            guard.setattr(builtins, "__import__", no_model)
            for name in ("builtins.open", "socket.socket", "subprocess.Popen"):
                guard.setattr(name, forbidden)
            actual = issue()
            assert actual == expected
            assert (ctx.flags, ctx.traps, ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax) == saved
    assert {f.name for f in fields(expected)} == {"fit", "n_validation", "predictions"}
    row = expected.predictions[0]
    assert {f.name for f in fields(row)} == {"anchor", "feature", "x", "probability", "reason"}
    with pytest.raises(FrozenInstanceError):
        row.probability = 0.5


def test_positive_complement_preserves_last_interior_binary64_instead_of_premature_one():
    from math import exp

    mark = replace(V_FIX, price=D("455"))
    report, row = _one((*TRAIN, mark))
    margin = report.fit.intercept + report.fit.coefficient * row.x
    # This margin makes 1+exp(-z) round to 1. A naive reciprocal would lose
    # a genuine one-ULP complement; the fixed tail calculation must not.
    assert 1 / (1 + exp(-margin)) == 1.0
    assert row.probability == 1 - 2**-53 and row.reason is None
    _assert_selected(report, row, mark)


def test_negative_tail_preserves_smallest_positive_subnormal_when_admitted():
    mark = replace(V_FIX, price=D("7244"))
    report, row = _one((*REVERSE, mark))
    assert row.reason is None and row.probability == float.fromhex("0x0.0000000000001p-1022")
    _assert_selected(report, row, mark)


def test_no_predeclared_validation_rows_still_returns_actual_train_fit_and_empty_predictions():
    report = issue(TRAIN, anchors=ANCHORS)
    assert report.fit == fit_development_logistic(**_args(TRAIN, anchors=ANCHORS))
    assert report.n_validation == 0 and report.predictions == ()


def test_successful_fit_rejects_malformed_preclose_anchor_but_abstained_fit_never_selects(
    monkeypatch,
):
    from autoaxe.domain import weekly_logistic_issue as module

    at = _t("2026-04-10", "20:00") - US
    bad_anchor = WeeklyAnchor(at.date(), at)
    anchors = (*ANCHORS, bad_anchor)
    with pytest.raises(ValueError, match="Friday close not yet reached"):
        issue(TRAIN, plan=LONG_PLAN, anchors=anchors)

    def forbidden(*args, **kwargs):
        pytest.fail("abstained fit invoked validation feature selection")

    monkeypatch.setattr(module, "_validation_features", forbidden)
    report = issue((), plan=LONG_PLAN, anchors=anchors)
    assert report.n_validation == 1 and report.fit.reason == "insufficient_training_rows"
    _missing(report.predictions[0], "fit_abstained")


def test_issue_raw_bound_or_invalid_member_type_rejected_before_fitting(monkeypatch):
    from autoaxe.domain import weekly_logistic_issue as module

    def forbidden(*args, **kwargs):
        pytest.fail("invalid raw inputs reached S78 fit")

    monkeypatch.setattr(module, "fit_development_logistic", forbidden)
    for anchors, rows in (
        ((H,) * 1025, ()),
        ((), (V_FIX,) * 8193),
        ((object(),), ()),
        ((), (object(),)),
    ):
        with pytest.raises(ValueError):
            issue(rows, anchors=anchors)


@pytest.mark.parametrize(
    "target_margin,expected",
    [(-745.13, float.fromhex("0x0.0000000000001p-1022")), (-745.134, None)],
)
def test_actual_fit_near_half_minimum_subnormal_boundary_is_not_platform_libm_dependent(
    target_margin, expected
):
    trained = fit_development_logistic(**_args(REVERSE))
    desired_x = (target_margin - trained.intercept) / trained.coefficient
    with localcontext(Context(prec=100, rounding=ROUND_HALF_EVEN)):
        price = trained.preprocessing.mean + D.from_float(desired_x) * trained.preprocessing.scale
    mark = replace(V_FIX, price=price)
    report, row = _one((*REVERSE, mark))
    assert abs((report.fit.intercept + report.fit.coefficient * row.x) - target_margin) < 1e-12
    assert row.probability == expected
    assert row.reason == (None if expected is not None else "probability_saturated")
    _assert_selected(report, row, mark)
    with localcontext() as ctx:
        ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax = 3, ROUND_DOWN, -9, 9
        ctx.traps[Inexact] = ctx.traps[Rounded] = True
        ctx.clear_flags()
        ctx.flags[Inexact] = True
        saved = ctx.flags.copy(), ctx.traps.copy()
        assert issue((*REVERSE, mark)) == report
        assert (ctx.flags, ctx.traps) == saved


def test_adjacent_binary64_margins_straddling_exact_half_minimum_probability():
    from math import nextafter

    from autoaxe.domain import weekly_logistic_issue as module

    with localcontext(Context(prec=400, rounding=ROUND_HALF_EVEN)):
        half_min = D(2) ** -1075
        edge = (half_min / (1 - half_min)).ln()
        midpoint = float(edge)
        candidates = (
            nextafter(midpoint, -float("inf")),
            midpoint,
            nextafter(midpoint, float("inf")),
        )
        known = []
        for margin in candidates:
            expected = float(D(1) / (1 + (-D.from_float(margin)).exp()))
            known.append(expected)
            row = module._prediction(V, V_FIX, 0.0, margin, 0.0)
            if expected == 0.0:
                assert row.reason == "probability_saturated" and row.probability is None
            else:
                assert row.reason is None and row.probability == expected
        assert known[0] == 0.0 and known[-1] == float.fromhex("0x0.0000000000001p-1022")

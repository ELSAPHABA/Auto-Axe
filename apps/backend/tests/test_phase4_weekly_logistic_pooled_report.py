"""S81: pooled synthetic walk-forward report from actual separate S80 fits."""

import builtins
from dataclasses import FrozenInstanceError, fields, replace
from datetime import timedelta, timezone
from decimal import ROUND_DOWN, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction

import pytest
from test_phase4_weekly_correlation import ANCHORS, FIT, SERIES, US, _fix, _t
from test_phase4_weekly_logistic_comparison import (
    CLOSE,
    CLOSE2,
    FEATURE2,
    OPEN,
    OPEN2,
    VAL2,
    _check_metrics,
    _counts,
)
from test_phase4_weekly_logistic_inputs import TRAIN, V_FIX, V
from test_phase4_weekly_logistic_issue import REVERSE

from autoaxe.domain import weekly_logistic_pooled_report as pooled
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_comparison import score_development_logistic_comparison

D, F = Decimal, Fraction
BASIS = (SERIES, "USD", "split", "v1")
APR17 = _t("2026-04-17", "20:00")
APR24 = _t("2026-04-24", "20:00")
MAY1 = _t("2026-05-01", "20:00")
HOLD = _t("2026-05-08", "20:00")
CUT = _t("2026-04-21", "20:00")
VAL3 = WeeklyAnchor(APR17.date(), APR17)
VAL4 = WeeklyAnchor(APR24.date(), APR24)
FEATURE3 = _fix(APR17, 130, "third-feature")
FEATURE4 = _fix(APR24, 110, "fourth-future-feature")
OPEN3 = _fix(_t("2026-04-20", "13:30"), 100, "third-open")
CLOSE3 = _fix(_t("2026-04-20", "20:00"), 101, "third-close")
WA = BaselineWindow(FIT, VAL2.cutoff)
WB = BaselineWindow(VAL2.cutoff, APR24)
PLAN = DevelopmentPlan(HOLD, (WA, WB))
PINS = (*ANCHORS, V, VAL2, VAL3)
# The first validation result is explicitly present in issuance evidence. It
# can train the next fit only once both original clocks are strictly before it.
TAPE = (*TRAIN, V_FIX, OPEN, CLOSE, FEATURE2, FEATURE3)
OUTCOMES = (OPEN, CLOSE, OPEN2, CLOSE2, OPEN3, CLOSE3)


def _args(issue_rows=TAPE, **changes):
    return (
        dict(
            series_id=SERIES,
            target="MONDAY_INTRADAY",
            plan=PLAN,
            anchors=PINS,
            issue_rows=issue_rows,
            outcome_rows=OUTCOMES,
            score_at=CUT,
        )
        | changes
    )


def report(issue_rows=TAPE, **changes):
    return pooled.score_pooled_development_logistic_comparison(**_args(issue_rows, **changes))


def _standalone(args):
    return tuple(
        score_development_logistic_comparison(
            **(args | {"plan": DevelopmentPlan(args["plan"].holdout_start, (window,))})
        )
        for window in args["plan"].windows
    )


def _assert_pooled(result, args):
    assert result.fold_scores == _standalone(args)
    assert (result.series_id, result.target, result.holdout_start, result.score_at) == (
        args["series_id"],
        args["target"],
        args["plan"].holdout_start,
        args["score_at"],
    )
    assert _counts(result) == tuple(
        sum(x) for x in zip(*(_counts(fold) for fold in result.fold_scores), strict=True)
    )
    scored = tuple(
        row for fold in result.fold_scores for row in fold.rows if row.status == "SCORED"
    )
    assert result.scored_count == len(scored)
    _check_metrics(
        result.baseline, [(row.baseline_probability_exact, row.label.up) for row in scored]
    )
    _check_metrics(
        result.logistic, [(row.logistic_probability_exact, row.label.up) for row in scored]
    )
    return scored


def test_actual_walk_forward_refits_each_window_and_pools_one_plus_two_rows_not_fold_averages():
    result = report()
    scored = _assert_pooled(result, _args())
    assert result.basis == BASIS and result.fold_bases == (BASIS, BASIS)
    first, second = result.fold_scores
    assert (first.n_train, first.up_count, first.baseline_probability_exact) == (4, 2, F(1, 2))
    assert (second.n_train, second.up_count, second.baseline_probability_exact) == (5, 3, F(3, 5))
    assert first.fit.preprocessing.train_refs == tuple(row.ref for row in TRAIN[::3])
    assert second.fit.preprocessing.train_refs == (*first.fit.preprocessing.train_refs, V_FIX.ref)
    assert first.fit.coefficient != second.fit.coefficient
    assert (first.scored_count, second.scored_count) == (1, 2)
    assert _counts(result) == (3, 0, 0, 0, 0, 3, 0, 3)
    assert tuple(row.anchor for row in scored) == (V, VAL2, VAL3)
    assert tuple(row.label.up for row in scored) == (True, False, True)
    assert first.baseline.brier_exact == F(1, 4)
    assert second.baseline.brier_exact == F(13, 50)
    assert result.baseline.brier_exact == F(77, 300)
    assert result.baseline.accuracy_exact == F(1, 3)  # p=.5 non-up at first window
    assert (
        result.baseline.brier_exact
        != (first.baseline.brier_exact + second.baseline.brier_exact) / 2
    )
    assert (
        result.baseline.accuracy_exact
        != (first.baseline.accuracy_exact + second.baseline.accuracy_exact) / 2
    )
    assert (
        result.logistic.brier_exact != (F(first.logistic.brier) + 2 * F(second.logistic.brier)) / 3
    )
    assert report(TAPE[::-1], anchors=PINS[::-1], outcome_rows=OUTCOMES[::-1]) == result


def test_prior_validation_outcome_trains_later_only_if_mature_in_issuance_tape():
    baseline = report()
    # Score correction changes the first matched target but never the second
    # fit, even though that Friday is admissible as later training.
    reversed_score = replace(CLOSE, price=D(119), ref="score-only-correction")
    scores = report(outcome_rows=tuple(reversed_score if row == CLOSE else row for row in OUTCOMES))
    assert scores.fold_scores[0].rows[0].label.up is False
    assert scores.fold_scores[0].fit == baseline.fold_scores[0].fit
    assert scores.fold_scores[1] == baseline.fold_scores[1]
    # Withhold original earlier target from issuance; supplying the score-only
    # outcome cannot silently expand later training.
    no_label = tuple(row for row in TAPE if row != CLOSE)
    partial = report(no_label)
    assert partial.fold_scores[0] == baseline.fold_scores[0]
    assert partial.fold_scores[1].n_train == 4 and partial.fold_scores[1].up_count == 2
    for clock in ("available_at", "ingested_at"):
        exact_cut = replace(CLOSE, **{clock: WB.fit_at})
        delayed = report(tuple(exact_cut if row == CLOSE else row for row in TAPE))
        assert delayed == partial
        known = replace(CLOSE, **{clock: WB.fit_at - US})
        assert report(tuple(known if row == CLOSE else row for row in TAPE)) == baseline
    _assert_pooled(partial, _args(no_label))


def test_later_known_training_revision_can_change_only_later_fit_not_first():
    baseline = report()
    correction = replace(
        TRAIN[2],
        price=D(101),
        ref="late-mature-training",
        revision=2,
        available_at=WA.fit_at + US,
        ingested_at=WA.fit_at + US,
    )
    changed = report((*TAPE, correction))
    assert changed.fold_scores[0] == baseline.fold_scores[0]
    assert changed.fold_scores[1].n_train == baseline.fold_scores[1].n_train == 5
    assert changed.fold_scores[1].up_count == 4
    assert changed.fold_scores[1].fit != baseline.fold_scores[1].fit
    _assert_pooled(changed, _args((*TAPE, correction)))


def test_all_statuses_across_folds_only_shared_scored_denominator_and_future_payload_hidden():
    good_friday_cut = _t("2026-04-03", "20:00")
    closed = WeeklyAnchor(good_friday_cut.date(), good_friday_cut)
    plan = DevelopmentPlan(HOLD, (WA, BaselineWindow(WB.fit_at, MAY1)))
    pins = (*ANCHORS, V, closed, VAL2, VAL3, VAL4)
    bad = replace(FEATURE2, price=D("1e400"))
    future_bad = replace(FEATURE4, generation="future-other")
    # Conflict at dropped/abstained/future anchors is never an outcome read.
    holiday = _fix(_t("2026-04-06", "20:00"), 100, "closed-week-outcome")
    raw = (*TRAIN, V_FIX, OPEN, CLOSE, bad, FEATURE3, future_bad, replace(future_bad, price=D(999)))
    outcomes = (
        OPEN,
        CLOSE,
        CLOSE2,
        replace(CLOSE2, ref="unpaired-conflict"),
        holiday,
        replace(holiday, ref="closed-conflict"),
    )
    args = _args(raw, plan=plan, anchors=pins, outcome_rows=outcomes, score_at=CLOSE3.event_at)
    result = pooled.score_pooled_development_logistic_comparison(**args)
    scored = _assert_pooled(result, args)
    assert _counts(result) == (5, 1, 1, 0, 1, 2, 1, 1)
    statuses = tuple(row.status for fold in result.fold_scores for row in fold.rows)
    assert statuses == ("SCORED", "FEATURE_DROPPED", "ABSTAINED", "UNRESOLVED", "NOT_YET_ISSUED")
    assert len(scored) == 1
    future = result.fold_scores[-1].rows[-1]
    assert (
        future.feature
        is future.feature_ref
        is future.reason
        is future.logistic_probability_exact
        is future.baseline_probability_exact
        is future.label
        is None
    )
    # Alter future evidence eligibility, basis, availability; none is disclosed at early common cut.
    simple = tuple(row for row in raw if row.event_at != VAL4.cutoff)
    assert (
        report(simple, plan=plan, anchors=pins, outcome_rows=outcomes, score_at=CLOSE3.event_at)
        == result
    )
    # Once the suspect Friday falls inside the cut, S79's real guard applies.
    with pytest.raises(ValueError, match="basis"):
        report(
            (*simple, future_bad),
            plan=plan,
            anchors=pins,
            outcome_rows=outcomes,
            score_at=VAL4.cutoff,
        )


def test_zero_scored_pool_preserves_unresolved_counts_and_none_all_metrics():
    result = report(outcome_rows=())
    _assert_pooled(result, _args(outcome_rows=()))
    assert _counts(result) == (3, 0, 0, 0, 0, 3, 3, 0)
    assert all(fold.scored_count == 0 for fold in result.fold_scores)
    _check_metrics(result.baseline, [])
    _check_metrics(result.logistic, [])


def test_minimum_native_subnormal_losses_across_folds_stay_positive_and_exactly_pooled():
    first = replace(V_FIX, price=D("7244"))
    second = replace(FEATURE2, price=D("7235"))
    raw = (*REVERSE, first, second)  # no earlier outcome in issuance → same train basis and count
    outcomes = (OPEN, replace(CLOSE, price=OPEN.price), OPEN2, replace(CLOSE2, price=OPEN2.price))
    args = _args(raw, anchors=(*ANCHORS, V, VAL2), outcome_rows=outcomes, score_at=CLOSE2.event_at)
    result = pooled.score_pooled_development_logistic_comparison(**args)
    scored = _assert_pooled(result, args)
    probs = tuple(row.logistic_probability_exact for row in scored)
    assert probs == (F(1, 2**1074), F(2, 2**1074))
    assert all(row.label.up is False for row in scored)
    assert result.logistic.brier_exact == (probs[0] ** 2 + probs[1] ** 2) / 2
    assert result.logistic.brier > 0 and result.logistic.log_loss.adjusted() == -324
    assert result.logistic.log_loss > 0 and result.logistic.accuracy_exact == 1
    assert result.fold_scores[0].fit.intercept == result.fold_scores[1].fit.intercept
    assert result.fold_scores[0].fit.coefficient == result.fold_scores[1].fit.coefficient


@pytest.mark.parametrize(
    "field,value", [("currency", "EUR"), ("adjustment", "raw"), ("generation", "v2")]
)
def test_cross_window_mature_basis_conflict_detected_even_when_first_fit_withheld(
    monkeypatch, field, value
):
    start = ANCHORS[2].cutoff  # First two mature labels are both non-up.
    plan = DevelopmentPlan(HOLD, (BaselineWindow(start, FIT), BaselineWindow(FIT, APR24)))
    # Withdraw old target labels only AFTER first fit. Its raw training is
    # v1; second fit uses only the later mature raw basis, necessarily v2.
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
    later = tuple(replace(row, **{field: value}) for row in TRAIN[6:])
    later = (
        *later[:3],
        replace(later[3], price=D(120)),
        later[4],
        replace(later[-1], price=D(100)),
    )  # ensure distinct features and both classes
    validation = tuple(replace(row, **{field: value}) for row in (V_FIX, FEATURE2, FEATURE3))
    raw = (*TRAIN[:6], *withdrawn, *later, *validation)
    args = _args(raw, target="MONDAY_INTRADAY", plan=plan, outcome_rows=())
    first, second = _standalone(args)
    assert first.fit.reason == "single_training_class" and first.n_train == 2
    assert second.fit.reason is None and second.n_train == 2
    assert first.fit.preprocessing is None
    assert second.fit.preprocessing.basis != BASIS

    def forbidden(*args, **kwargs):
        pytest.fail("cross-window known training basis mismatch reached S80 scoring")

    monkeypatch.setattr(pooled, "score_development_logistic_comparison", forbidden)
    with pytest.raises(ValueError, match="pooled logistic price bases differ"):
        pooled.score_pooled_development_logistic_comparison(**args)


def test_empty_raw_training_basis_is_unknown_and_compatible_with_later_known_basis():
    # The first window has no training anchor or selected validation feature.
    earliest = _t("2026-02-20", "20:00")
    first_end = ANCHORS[0].cutoff
    plan = DevelopmentPlan(HOLD, (BaselineWindow(earliest, first_end), WA, WB))
    args = _args(plan=plan)
    result = pooled.score_pooled_development_logistic_comparison(**args)
    _assert_pooled(result, args)
    assert result.basis == BASIS and result.fold_bases == (None, BASIS, BASIS)
    first = result.fold_scores[0]
    assert (
        first.n_train == 0
        and first.validation_count == 0
        and first.fit.reason == "insufficient_training_rows"
    )
    assert result.scored_count == 3


def test_all_empty_mature_cohorts_keep_basis_unknown_and_no_fabricated_metrics():
    args = _args((), outcome_rows=(OPEN, CLOSE))
    result = pooled.score_pooled_development_logistic_comparison(**args)
    _assert_pooled(result, args)
    assert result.basis is None and result.fold_bases == (None, None)
    assert _counts(result) == (3, 0, 0, 3, 3, 0, 0, 0)
    assert all(row.reason == "fit_abstained" for fold in result.fold_scores for row in fold.rows)


def test_known_withheld_fold_basis_kept_without_extra_validation_payload_selection():
    first_fit = ANCHORS[2].cutoff
    plan = DevelopmentPlan(HOLD, (BaselineWindow(first_fit, FIT), WA, WB))
    # First fit sees single class. Visible, conflicting invalid validation
    # rows are not selected by that withheld fit. Their event must not alter
    # the later fit either: use an otherwise absent Friday anchor in an
    # excluded feature week instead, preserving later training evidence.
    # The first fold's Mar13 validation feature stays valid in the tape to
    # mature for the next fit; basis is raw training, not success/scaler only.
    existing = report(plan=plan)
    assert existing.fold_scores[0].fit.reason == "single_training_class"
    assert existing.fold_bases == (BASIS, BASIS, BASIS)
    assert existing.basis == BASIS
    # No validation selector should be called merely to infer a basis for
    # withheld rows; an alternative plan with an absent feature and no later
    # training use can therefore ignore conflicting withheld payload.
    one = DevelopmentPlan(HOLD, (BaselineWindow(first_fit, ANCHORS[3].cutoff),))
    conflicting = (replace(TRAIN[6], generation="wrong"), replace(TRAIN[6], price=D(999)))
    args = _args((*TRAIN[:6], *conflicting), plan=one, anchors=(*ANCHORS[:3],), outcome_rows=())
    r = pooled.score_pooled_development_logistic_comparison(**args)
    assert r.fold_bases == (BASIS,) and r.fold_scores[0].fit.reason == "single_training_class"
    assert (
        r.fold_scores[0].rows[0].status == "ABSTAINED" and r.fold_scores[0].rows[0].feature is None
    )
    _assert_pooled(r, args)


@pytest.mark.parametrize(
    "kind",
    [
        "empty",
        "overlap",
        "reversed",
        "repeated",
        "list",
        "fit-at-cut",
        "holdout-cut",
        "naive-cut",
        "too-many",
    ],
)
def test_bad_window_scope_rejects_before_any_s80_fold(kind, monkeypatch):
    windows = {
        "empty": (),
        "overlap": (WA, BaselineWindow(WA.fit_at + US, APR24)),
        "reversed": (WB, WA),
        "repeated": (WA, WA),
        "list": [WA, WB],
        "too-many": tuple(BaselineWindow(FIT + i * US, FIT + (i + 1) * US) for i in range(17)),
    }.get(kind, (WA, WB))
    plan = DevelopmentPlan(HOLD, windows)
    cut = {"fit-at-cut": WB.fit_at, "holdout-cut": HOLD, "naive-cut": CUT.replace(tzinfo=None)}.get(
        kind, CUT
    )

    def forbidden(*args, **kwargs):
        pytest.fail("bad pooled scope reached S80 scoring")

    monkeypatch.setattr(pooled, "score_development_logistic_comparison", forbidden)
    with pytest.raises(ValueError):
        report(plan=plan, score_at=cut)


@pytest.mark.parametrize("second_future", [False, True])
def test_duplicate_civil_validation_week_across_disjoint_windows_is_rejected_even_if_future(
    second_future, monkeypatch
):
    split = VAL2.cutoff + US
    later = replace(VAL2, cutoff=split)
    plan = DevelopmentPlan(HOLD, (BaselineWindow(FIT, split), BaselineWindow(split, APR24)))
    pins = (*ANCHORS, VAL2, later)
    # Every fit must be strictly before scoring. The duplicate may in fact
    # have a cutoff after the common cut by delaying the second Friday within
    # its local date while still fitting at the disjoint boundary.
    if second_future:
        later = replace(later, cutoff=split + 2 * US)
        pins = (*ANCHORS, VAL2, later)
        cut = split + US
    else:
        cut = CUT

    def forbidden(*args, **kwargs):
        pytest.fail("duplicate pooled validation day reached S80 scoring")

    monkeypatch.setattr(pooled, "score_development_logistic_comparison", forbidden)
    with pytest.raises(ValueError, match="duplicate"):
        report(plan=plan, anchors=pins, score_at=cut)


def test_exact_caps_16_windows_1024_anchors_8192_each_tape_and_no_extra_row_read(monkeypatch):
    windows = tuple(BaselineWindow(FIT + i * US, FIT + (i + 1) * US) for i in range(16))
    plan = DevelopmentPlan(HOLD, windows)
    held = WeeklyAnchor(HOLD.date(), HOLD)
    anchors = (*ANCHORS, V, *((held,) * (1024 - 5)))
    base = (*TRAIN, V_FIX)
    unused = replace(V_FIX, series_id="unused-foreign")
    raw = (*base, *((unused,) * (8192 - len(base))))
    outcomes = (OPEN, CLOSE, *((unused,) * (8192 - 2)))
    result = report(raw, plan=plan, anchors=anchors, outcome_rows=outcomes)
    assert len(result.fold_scores) == len(result.fold_bases) == 16
    assert result.scored_count == result.validation_count == 1 and result.basis == BASIS

    def forbidden(*args, **kwargs):
        pytest.fail("raw cap/type violation reached S80 scoring")

    monkeypatch.setattr(pooled, "score_development_logistic_comparison", forbidden)
    for change in (
        {"anchors": (*anchors, held)},
        {"issue_rows": (*raw, unused)},
        {"outcome_rows": (*outcomes, unused)},
        {"anchors": list(PINS)},
        {"issue_rows": list(base)},
        {"outcome_rows": list(OUTCOMES)},
        {"anchors": (object(),)},
        {"issue_rows": (object(),)},
        {"outcome_rows": (object(),)},
    ):
        with pytest.raises(ValueError):
            pooled.score_pooled_development_logistic_comparison(**(_args() | change))


def test_s80_called_once_each_window_with_same_raw_tapes_and_no_context_mutation(
    monkeypatch,
):
    expected = report()
    raw_calls = []
    actual_s80 = pooled.score_development_logistic_comparison
    original_import = builtins.__import__

    def tracked(**kwargs):
        assert (
            kwargs["anchors"] == PINS
            and kwargs["issue_rows"] == TAPE
            and kwargs["outcome_rows"] == OUTCOMES
        )
        assert len(kwargs["plan"].windows) == 1 and kwargs["score_at"] == CUT
        raw_calls.append(kwargs["plan"].windows[0])
        return actual_s80(**kwargs)

    def forbidden(*args, **kwargs):
        pytest.fail("external model dependency or I/O reached synthetic pooled score")

    def no_model(name, *args, **kwargs):
        if name.split(".")[0] in {"sklearn", "scipy", "numpy", "joblib", "threadpoolctl"}:
            forbidden()
        return original_import(name, *args, **kwargs)

    with localcontext() as ctx, monkeypatch.context() as guard:
        ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax = 3, ROUND_DOWN, -9, 9
        ctx.traps[Inexact] = ctx.traps[Rounded] = True
        ctx.clear_flags()
        ctx.flags[Inexact] = True
        saved = ctx.flags.copy(), ctx.traps.copy()
        guard.setattr(builtins, "__import__", no_model)
        for name in ("builtins.open", "socket.socket", "subprocess.Popen"):
            guard.setattr(name, forbidden)
        guard.setattr(pooled, "score_development_logistic_comparison", tracked)
        assert report(score_at=CUT.astimezone(timezone(timedelta(hours=9)))) == expected
        assert (ctx.flags, ctx.traps) == saved
    assert raw_calls == [WA, WB]
    assert {field.name for field in fields(expected)} == {
        "series_id",
        "target",
        "basis",
        "holdout_start",
        "score_at",
        "fold_bases",
        "fold_scores",
        "validation_count",
        "not_yet_issued_count",
        "feature_dropped_count",
        "baseline_abstained_count",
        "logistic_abstained_count",
        "paired_count",
        "unresolved_count",
        "scored_count",
        "baseline",
        "logistic",
    }
    with pytest.raises(FrozenInstanceError):
        expected.scored_count = 99


def test_later_empty_raw_cohort_is_unknown_basis_but_does_not_erase_earlier_known_score():
    withdrawn = tuple(
        replace(
            TRAIN[i],
            revision=2,
            ref="withdrawn-" + TRAIN[i].ref,
            available_at=FIT + US,
            ingested_at=FIT + US,
            final=False,
        )
        for i in (2, 5, 8, 11)
    )
    raw = (*TRAIN, *withdrawn, V_FIX, FEATURE2, FEATURE3)
    args = _args(raw)
    result = pooled.score_pooled_development_logistic_comparison(**args)
    scored = _assert_pooled(result, args)
    assert result.fold_bases == (BASIS, None) and result.basis == BASIS
    assert result.fold_scores[0].n_train == 4 and result.fold_scores[1].n_train == 0
    assert _counts(result) == (3, 0, 0, 2, 2, 1, 0, 1)
    assert len(scored) == 1 and scored[0].anchor == V


@pytest.mark.parametrize("target", ("MONDAY_GAP", "MONDAY_CLOSE", "MONDAY_INTRADAY"))
def test_each_pooled_target_matches_its_own_mature_training_and_score_slots(target):
    result = report(target=target)
    scored = _assert_pooled(result, _args(target=target))
    assert len(scored) == 3 and all(row.label.target_id == target for row in scored)
    expected = {
        "MONDAY_GAP": (False, True, False),
        "MONDAY_CLOSE": (True, True, False),
        "MONDAY_INTRADAY": (True, False, True),
    }[target]
    assert tuple(row.label.up for row in scored) == expected


@pytest.mark.parametrize("target", ("MONDAY_GAP", "MONDAY_CLOSE"))
def test_unrepresentable_earlier_target_remains_paired_pending_and_later_score_counts(target):
    tiny = replace(V_FIX, price=D("1e-1000000"))
    raw = (*TRAIN, tiny, FEATURE2)  # no earlier label in issuance → no unsupported train input
    args = _args(
        raw,
        target=target,
        anchors=(*ANCHORS, V, VAL2),
        outcome_rows=(OPEN, CLOSE, OPEN2, CLOSE2),
        score_at=CLOSE2.event_at,
    )
    result = pooled.score_pooled_development_logistic_comparison(**args)
    scored = _assert_pooled(result, args)
    assert _counts(result) == (2, 0, 0, 0, 0, 2, 1, 1)
    first = result.fold_scores[0].rows[0]
    assert (
        first.reason == "target_unsupported_arithmetic"
        and first.feature == tiny
        and first.label is None
    )
    assert len(scored) == 1 and scored[0].anchor == VAL2

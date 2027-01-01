"""S80: paired synthetic logistic/prevalence score on separately knowable outcomes."""

import builtins
from dataclasses import FrozenInstanceError, fields, replace
from datetime import timedelta, timezone
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Context, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction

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
    _t,
)
from test_phase4_weekly_logistic_inputs import PINS, TRAIN, V_FIX, H, V
from test_phase4_weekly_logistic_issue import INDEPENDENT, LONG_PLAN, REVERSE

from autoaxe.domain import weekly_logistic_comparison as comparison
from autoaxe.domain import weekly_logistic_fit as fit_module
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_issue import issue_development_logistic

D, F = Decimal, Fraction
OPEN = _fix(_t("2026-03-30", "13:30"), 120, "val-open")
CLOSE = _fix(_t("2026-03-30", "20:00"), 180, "val-close")
SCORE_AT = HOLD - US
APR10 = _t("2026-04-10", "20:00")
VAL2 = WeeklyAnchor(APR10.date(), APR10)
FEATURE2 = _fix(APR10, 80, "second-feature")
OPEN2 = _fix(_t("2026-04-13", "13:30"), 100, "second-open")
CLOSE2 = _fix(_t("2026-04-13", "20:00"), 99, "second-close")
TRAIN3 = _pairs((90, 100, 110, 120), (0, 0, 1, 1))[:9]


def _args(issue_rows=(*TRAIN, V_FIX), **changes):
    return (
        dict(
            series_id=SERIES,
            target="MONDAY_INTRADAY",
            plan=PLAN,
            anchors=PINS,
            issue_rows=issue_rows,
            outcome_rows=(OPEN, CLOSE),
            score_at=SCORE_AT,
        )
        | changes
    )


def score(issue_rows=(*TRAIN, V_FIX), **changes):
    return comparison.score_development_logistic_comparison(**_args(issue_rows, **changes))


def _issuance(args):
    cut = args["score_at"]
    return issue_development_logistic(
        series_id=args["series_id"],
        target=args["target"],
        plan=args["plan"],
        anchors=tuple(a for a in args["anchors"] if a.cutoff <= cut),
        rows=tuple(r for r in args["issue_rows"] if r.available_at <= cut and r.ingested_at <= cut),
    )


def _display(frac):
    return Context(prec=34, rounding=ROUND_HALF_EVEN).divide(D(frac.numerator), D(frac.denominator))


def _oracle_metrics(pairs):
    if not pairs:
        return (None,) * 5
    n = len(pairs)
    brier = sum(((p - y) ** 2 for p, y in pairs), F(0)) / n
    accuracy = F(sum((p > F(1, 2)) == bool(y) for p, y in pairs), n)
    # Direct exact-ratio complement and high-precision natural log; unlike
    # log(float(1-p)) even p=5e-324 and y=0 must remain positive.
    with localcontext(Context(prec=1200, rounding=ROUND_HALF_EVEN)):
        losses = []
        for p, y in pairs:
            q = p if y else 1 - p
            losses.append(-(D(q.numerator) / D(q.denominator)).ln())
        log_loss = Context(prec=34, rounding=ROUND_HALF_EVEN).plus(sum(losses, D(0)) / n)
    return brier, accuracy, _display(brier), _display(accuracy), log_loss


def _check_metrics(metrics, pairs):
    actual = (
        metrics.brier_exact,
        metrics.accuracy_exact,
        metrics.brier,
        metrics.accuracy,
        metrics.log_loss,
    )
    assert actual == _oracle_metrics(pairs)
    if pairs:
        assert type(metrics.brier_exact) is type(metrics.accuracy_exact) is F
        assert type(metrics.brier) is type(metrics.accuracy) is type(metrics.log_loss) is D


def _counts(report):
    return (
        report.validation_count,
        report.not_yet_issued_count,
        report.feature_dropped_count,
        report.baseline_abstained_count,
        report.logistic_abstained_count,
        report.paired_count,
        report.unresolved_count,
        report.scored_count,
    )


def _one(issue_rows=(*TRAIN, V_FIX), **changes):
    report = score(issue_rows, **changes)
    assert report.validation_count == len(report.rows) == 1
    return report, report.rows[0]


def _empty(report):
    assert report.scored_count == 0
    _check_metrics(report.baseline, [])
    _check_metrics(report.logistic, [])


def _hidden(row, status, reason=None):
    assert row.status == status and row.reason == reason
    assert (
        row.feature
        is row.feature_ref
        is row.baseline_probability_exact
        is row.logistic_probability_exact
        is row.label
        is None
    )


def test_actual_s79_frozen_probabilities_exact_prevalence_and_shared_two_outcome_metrics():
    raw = (*TRAIN3, V_FIX, FEATURE2)
    args = _args(
        raw,
        anchors=(*ANCHORS, V, VAL2),
        plan=LONG_PLAN,
        outcome_rows=(CLOSE2, OPEN, CLOSE, OPEN2),
        score_at=CLOSE2.event_at,
    )
    report = comparison.score_development_logistic_comparison(**args)
    issued = _issuance(args)
    assert report.fit == issued.fit and report.fit.n_train == report.n_train == 3
    assert (report.up_count, report.baseline_probability_exact, report.baseline_reason) == (
        1,
        F(1, 3),
        None,
    )
    assert (
        report.series_id,
        report.target,
        report.window,
        report.holdout_start,
        report.score_at,
    ) == (SERIES, "MONDAY_INTRADAY", LONG_PLAN.windows[0], LONG_PLAN.holdout_start, CLOSE2.event_at)
    assert _counts(report) == (2, 0, 0, 0, 0, 2, 0, 2)
    truth = (True, False)
    for row, pred, y, a, b in zip(
        report.rows, issued.predictions, truth, (OPEN, OPEN2), (CLOSE, CLOSE2), strict=True
    ):
        assert row.status == "SCORED" and row.reason is None and row.anchor == pred.anchor
        assert row.feature == pred.feature and row.feature_ref == pred.feature_ref
        assert row.baseline_probability_exact == F(1, 3)
        assert row.logistic_probability_exact == F.from_float(pred.probability)
        assert row.label.up == y and row.label.refs == (a.ref, b.ref)
        assert row.label.target_id == report.target and row.label.known_at == b.event_at
    _check_metrics(report.baseline, [(F(1, 3), y) for y in truth])
    _check_metrics(
        report.logistic,
        [(F.from_float(p.probability), y) for p, y in zip(issued.predictions, truth, strict=True)],
    )
    assert report.baseline.brier_exact == F(5, 18) and report.baseline.accuracy_exact == F(1, 2)
    assert (
        report.logistic.brier_exact
        != sum(
            (F(str(p.probability)) - int(y)) ** 2
            for p, y in zip(issued.predictions, truth, strict=True)
        )
        / 2
    )
    # Outcome insertion or tape permutations cannot change the model or row identity.
    assert (
        comparison.score_development_logistic_comparison(
            **(
                args
                | {
                    "issue_rows": raw[::-1],
                    "anchors": args["anchors"][::-1],
                    "outcome_rows": args["outcome_rows"][::-1],
                }
            )
        )
        == report
    )


@pytest.mark.parametrize("up", (False, True), ids=("known-flat-nonup", "known-positive"))
def test_exact_half_predicts_non_up_for_both_models_and_known_zero_is_not_missing(up):
    close = replace(CLOSE, price=D(121 if up else 120))
    report, row = _one((*INDEPENDENT, V_FIX), outcome_rows=(OPEN, close))
    assert row.label.up is up and row.status == "SCORED"
    assert row.baseline_probability_exact == row.logistic_probability_exact == F(1, 2)
    _check_metrics(report.baseline, [(F(1, 2), up)])
    _check_metrics(report.logistic, [(F(1, 2), up)])
    assert report.logistic.accuracy_exact == F(int(not up))
    if not up:
        assert row.label.return_pct == 0


@pytest.mark.parametrize(
    "up", (False, True), ids=("correct-negative-tiny-tail", "wrong-positive-tiny-tail")
)
def test_minimum_native_subnormal_probability_has_nonzero_exact_brier_and_finite_unclipped_logloss(
    up,
):
    mark = replace(V_FIX, price=D("7244"))
    close = replace(CLOSE, price=D(121 if up else 120))
    report, row = _one((*REVERSE, mark), outcome_rows=(OPEN, close))
    p = F.from_float(float.fromhex("0x0.0000000000001p-1022"))
    assert p == F(1, 2**1074)
    assert row.status == "SCORED" and row.logistic_probability_exact == p
    _check_metrics(report.logistic, [(p, up)])
    _check_metrics(report.baseline, [(F(1, 2), up)])
    assert report.logistic.brier_exact > 0 and report.logistic.log_loss.is_finite()
    if not up:
        assert report.logistic.brier > 0 and report.logistic.brier.adjusted() == -647
        assert report.logistic.log_loss > 0 and report.logistic.log_loss.adjusted() == -324
    else:
        assert report.logistic.brier_exact < 1 and report.logistic.brier == 1
        assert D(744) < report.logistic.log_loss < D(745)


@pytest.mark.parametrize("up", (False, True))
def test_last_native_interior_positive_probability_keeps_its_complement_without_clipping(up):
    feature = replace(V_FIX, price=D("455"))
    close = replace(CLOSE, price=D(121 if up else 120))
    report, row = _one((*TRAIN, feature), outcome_rows=(OPEN, close))
    p = 1 - F(1, 2**53)
    assert row.logistic_probability_exact == p and row.label.up is up
    _check_metrics(report.logistic, [(p, up)])
    assert report.logistic.log_loss > 0


@pytest.mark.parametrize(
    "target,expected,refs",
    [
        ("MONDAY_GAP", "-20", (V_FIX.ref, OPEN.ref)),
        ("MONDAY_CLOSE", "20", (V_FIX.ref, CLOSE.ref)),
        ("MONDAY_INTRADAY", "50", (OPEN.ref, CLOSE.ref)),
    ],
)
def test_label_target_specific_basis_and_independent_frozen_feature_not_scoring_friday(
    target, expected, refs
):
    # A malformed/conflicting Friday in score tape never participates in the
    # frozen feature/target selection; only exact needed Monday slots are read.
    poison = (replace(V_FIX, price=D(1)), replace(V_FIX, price=D(999), ref="other-friday"))
    report, row = _one(target=target, outcome_rows=(*poison, OPEN, CLOSE))
    assert row.feature == V_FIX and row.label.target_id == target
    assert row.label.return_pct == D(expected) and row.label.refs == refs
    assert row.label.up == (D(expected) > 0)
    assert report == score(target=target)
    _check_metrics(report.baseline, [(row.baseline_probability_exact, row.label.up)])
    _check_metrics(report.logistic, [(row.logistic_probability_exact, row.label.up)])


@pytest.mark.parametrize(
    "target,used,ignored",
    [
        ("MONDAY_GAP", OPEN, CLOSE),
        ("MONDAY_CLOSE", CLOSE, OPEN),
    ],
)
def test_unneeded_monday_component_conflict_never_blocks_target_specific_scoring(
    target, used, ignored
):
    expected = score(target=target, outcome_rows=(used,))
    conflicting = replace(ignored, ref="conflicting-unused-monday", price=D(999))
    assert score(target=target, outcome_rows=(used, ignored, conflicting)) == expected
    assert expected.scored_count == 1


@pytest.mark.parametrize("clock", ("available_at", "ingested_at"))
@pytest.mark.parametrize(
    "target,fix,other",
    [
        ("MONDAY_GAP", OPEN, ()),
        ("MONDAY_CLOSE", CLOSE, ()),
        ("MONDAY_INTRADAY", CLOSE, (OPEN,)),
    ],
)
def test_target_available_and_ingested_clocks_are_inclusive_at_score_cut_only(
    clock, target, fix, other
):
    corrected = replace(fix, **{clock: fix.event_at + US})
    late = fix.event_at + US
    pending, row = _one(outcome_rows=(*other, corrected), target=target, score_at=late - US)
    assert _counts(pending) == (1, 0, 0, 0, 0, 1, 1, 0)
    assert (
        row.status == "UNRESOLVED"
        and row.reason == "target_unavailable_at_score"
        and row.label is None
    )
    assert (
        row.feature == V_FIX
        and row.baseline_probability_exact is not None
        and row.logistic_probability_exact is not None
    )
    _empty(pending)
    known, scored = _one(outcome_rows=(*other, corrected), target=target, score_at=late)
    assert _counts(known) == (1, 0, 0, 0, 0, 1, 0, 1)
    assert scored.label.known_at == late
    assert (
        scored.feature == row.feature
        and scored.logistic_probability_exact == row.logistic_probability_exact
    )
    assert known.fit == pending.fit


@pytest.mark.parametrize("clock", ("available_at", "ingested_at"))
def test_higher_target_revision_beats_older_only_when_known_and_never_changes_frozen_forecast(
    clock,
):
    cut = CLOSE.event_at + 2 * US
    revised = replace(CLOSE, price=D(90), ref="later-nonup", revision=3, **{clock: cut})
    original, first = _one(outcome_rows=(OPEN, CLOSE, revised), score_at=cut - US)
    later, second = _one(outcome_rows=(OPEN, CLOSE, revised), score_at=cut)
    assert first.label.up and not second.label.up
    assert first.label.refs != second.label.refs and second.label.known_at == cut
    assert first.logistic_probability_exact == second.logistic_probability_exact
    assert first.baseline_probability_exact == second.baseline_probability_exact
    assert original.fit == later.fit and original.logistic.brier_exact != later.logistic.brier_exact


@pytest.mark.parametrize(
    "target,slot",
    [("MONDAY_GAP", 0), ("MONDAY_CLOSE", 1), ("MONDAY_INTRADAY", 0), ("MONDAY_INTRADAY", 1)],
)
@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("final", False, "target_unavailable_at_score"),
        ("currency", "EUR", "target_basis_mismatch"),
        ("adjustment", "raw", "target_basis_mismatch"),
        ("generation", "other", "target_basis_mismatch"),
    ],
)
def test_latest_visible_target_ineligible_revision_blocks_old_valid_without_fallback(
    target, slot, field, value, reason
):
    original = (OPEN, CLOSE)
    wrong = replace(original[slot], ref="newer-ineligible", revision=3, **{field: value})
    report, row = _one(target=target, outcome_rows=(*original, wrong))
    assert row.status == "UNRESOLVED" and row.reason == reason and row.label is None
    assert report.paired_count == report.unresolved_count == 1
    _empty(report)
    late = replace(wrong, available_at=SCORE_AT + US)
    assert score(target=target, outcome_rows=(*original, late)) == score(target=target)


def test_matching_monday_fixes_with_wrong_frozen_friday_basis_are_unresolved():
    rows = (replace(OPEN, generation="other"), replace(CLOSE, generation="other"))
    report, row = _one(outcome_rows=rows)
    assert row.status == "UNRESOLVED" and row.reason == "target_basis_mismatch"
    _empty(report)


def test_visible_target_conflict_rejected_but_future_duplicate_is_inert():
    cut = CLOSE.event_at
    conflict = replace(CLOSE, price=D(4), ref="conflicting-target")
    with pytest.raises(ValueError, match="conflict"):
        score(outcome_rows=(OPEN, CLOSE, conflict), score_at=cut)
    assert score(outcome_rows=(OPEN, CLOSE, CLOSE), score_at=cut) == score(score_at=cut)
    assert score(
        outcome_rows=(OPEN, CLOSE, replace(conflict, available_at=cut + US)), score_at=cut
    ) == score(score_at=cut)
    with pytest.raises(ValueError, match="conflict"):
        score(
            outcome_rows=(OPEN, CLOSE, replace(conflict, available_at=cut + US)), score_at=cut + US
        )


def test_missing_nearby_or_foreign_monday_fix_is_not_an_outcome():
    alternatives = (
        OPEN,
        replace(CLOSE, series_id="foreign"),
        _fix(CLOSE.event_at - US, 200, "before-close"),
        _fix(CLOSE.event_at + US, 200, "after-close"),
    )
    report, row = _one(outcome_rows=alternatives)
    assert row.label is None and row.reason == "target_unavailable_at_score"
    _empty(report)


def test_real_s79_fit_and_issuance_once_only_visible_anchors_prevent_future_conflicts_from_leaking(
    monkeypatch,
):
    anchors = (*ANCHORS, V, VAL2)
    raw = (*TRAIN, V_FIX, FEATURE2)
    cut = VAL2.cutoff - US
    clean = score(raw, plan=LONG_PLAN, anchors=anchors, outcome_rows=(OPEN, CLOSE), score_at=cut)
    assert _counts(clean) == (2, 1, 0, 0, 0, 1, 0, 1)
    _hidden(clean.rows[1], "NOT_YET_ISSUED")
    bad = (replace(FEATURE2, generation="wrong"), replace(FEATURE2, price=D("1e400")))
    calls = []
    actual = comparison.issue_development_logistic

    def guarded(**kwargs):
        assert all(a.cutoff <= cut for a in kwargs["anchors"])
        assert all(r.available_at <= cut and r.ingested_at <= cut for r in kwargs["rows"])
        calls.append(kwargs)
        return actual(**kwargs)

    monkeypatch.setattr(comparison, "issue_development_logistic", guarded)
    assert (
        score(
            (*TRAIN, V_FIX, *bad),
            plan=LONG_PLAN,
            anchors=anchors,
            outcome_rows=(OPEN, CLOSE, OPEN2, CLOSE2, replace(CLOSE2, ref="future-conflict")),
            score_at=cut,
        )
        == clean
    )
    assert len(calls) == 1


def test_anchor_inclusive_at_exact_score_cut_not_yet_issued_before_even_if_friday_already_known():
    delayed = replace(VAL2, cutoff=VAL2.cutoff + US)
    anchors = (*ANCHORS, V, delayed)
    rows = (*TRAIN, V_FIX, FEATURE2)
    prior = score(rows, plan=LONG_PLAN, anchors=anchors, score_at=VAL2.cutoff)
    _hidden(prior.rows[1], "NOT_YET_ISSUED")
    exact = score(rows, plan=LONG_PLAN, anchors=anchors, score_at=delayed.cutoff)
    row = exact.rows[1]
    assert row.anchor == delayed and row.status == "UNRESOLVED" and row.feature == FEATURE2
    assert row.logistic_probability_exact is not None and exact.paired_count == 2
    assert prior.rows[0] == exact.rows[0]


def test_mixed_statuses_shared_denominator_and_no_unpaired_or_future_outcome_reads():
    # Mar27 scored; Apr3 (closed) dropped; Apr10 projected overflow;
    # Apr17 valid but missing Monday target; Apr24 future at score cut.
    days = ("2026-03-27", "2026-04-03", "2026-04-10", "2026-04-17", "2026-04-24")
    anchors = tuple(WeeklyAnchor(_t(day, "20:00").date(), _t(day, "20:00")) for day in days)
    prices = tuple(
        _fix(a.cutoff, v, f"feature-{i}")
        for i, (a, v) in enumerate(zip(anchors, (150, 160, "1e400", 80, 100), strict=True))
    )
    unavailable_poison = (CLOSE2, replace(CLOSE2, price=D(4), ref="ignored-overflow-conflict"))
    holiday_poison = (
        _fix(_t("2026-04-06", "20:00"), 5, "holiday-close-a"),
        _fix(_t("2026-04-06", "20:00"), 8, "holiday-close-b"),
    )
    report = score(
        (*TRAIN, *prices),
        plan=LONG_PLAN,
        anchors=(*ANCHORS, *anchors[::-1]),
        score_at=_t("2026-04-20", "20:00"),
        outcome_rows=(OPEN, CLOSE, *unavailable_poison, *holiday_poison),
    )
    assert [r.anchor for r in report.rows] == list(anchors)
    assert [r.status for r in report.rows] == [
        "SCORED",
        "FEATURE_DROPPED",
        "ABSTAINED",
        "UNRESOLVED",
        "NOT_YET_ISSUED",
    ]
    assert _counts(report) == (5, 1, 1, 0, 1, 2, 1, 1)
    _hidden(report.rows[1], "FEATURE_DROPPED", "feature_unavailable")
    abstain = report.rows[2]
    assert abstain.reason == "unsupported_projection" and abstain.feature == prices[2]
    assert (
        abstain.baseline_probability_exact == F(1, 2)
        and abstain.logistic_probability_exact is abstain.label is None
    )
    assert report.rows[3].reason == "target_unavailable_at_score"
    _hidden(report.rows[4], "NOT_YET_ISSUED")
    only = report.rows[0]
    _check_metrics(report.baseline, [(only.baseline_probability_exact, only.label.up)])
    _check_metrics(report.logistic, [(only.logistic_probability_exact, only.label.up)])


@pytest.mark.parametrize(
    "rows,n,up,base,base_reason,fit_reason",
    [
        ((), 0, 0, None, "no_training_rows", "insufficient_training_rows"),
        (TRAIN[:3], 1, 0, None, "single_training_class", "insufficient_training_rows"),
        (
            _pairs((90, 90, 110, 110), (0, 0, 0, 0)),
            4,
            0,
            None,
            "single_training_class",
            "single_training_class",
        ),
        (
            _pairs((90, 90, 110, 110), (1, 1, 1, 1)),
            4,
            4,
            None,
            "single_training_class",
            "single_training_class",
        ),
        (
            _pairs((100, 100, 100, 100), (0, 0, 0, 1)),
            4,
            1,
            F(1, 4),
            None,
            "constant_training_feature",
        ),
        (
            _pairs((100, 200, 300, D("300." + "0" * 27 + "1")), (0, 0, 1, 1)),
            4,
            2,
            F(1, 2),
            None,
            "unsupported_projection",
        ),
    ],
)
def test_raw_admitted_prevalence_counts_preserved_even_when_fit_withheld_and_no_model_scores(
    rows, n, up, base, base_reason, fit_reason
):
    # Successful baseline prevalence is a descriptive training statistic; it
    # cannot attach a probability to an unselected feature or score alone.
    report, row = _one(
        (*rows, replace(V_FIX, price=D(4)), replace(V_FIX, price=D(5))),
        outcome_rows=(OPEN, CLOSE, replace(CLOSE, ref="unused-conflict")),
    )
    assert (
        report.n_train,
        report.up_count,
        report.baseline_probability_exact,
        report.baseline_reason,
    ) == (n, up, base, base_reason)
    assert report.fit.reason == fit_reason and report.fit.n_train == n
    _hidden(row, "ABSTAINED", "fit_abstained")
    assert _counts(report) == (1, 0, 0, 1, 1, 0, 0, 0)
    _empty(report)


@pytest.mark.parametrize("reason", ("not_converged", "unsupported_arithmetic"))
def test_solver_abstention_keeps_only_exact_training_prevalence_and_no_baseline_only_score(
    monkeypatch, reason
):
    if reason == "not_converged":
        monkeypatch.setattr(fit_module, "MAX_FIT_ITERATIONS", 0)
    else:
        monkeypatch.setattr(fit_module, "_diagnostics", lambda *args: None)
    report, row = _one()
    assert report.fit.reason == reason
    assert report.baseline_probability_exact == F(1, 2) and report.up_count == 2
    _hidden(row, "ABSTAINED", "fit_abstained")
    assert _counts(report) == (1, 0, 0, 1, 1, 0, 0, 0)
    _empty(report)


def test_no_pair_scores_when_logistic_saturates_even_with_target_conflict_and_baseline_available():
    feature = replace(V_FIX, price=D("460"))
    report, row = _one(
        (*TRAIN, feature),
        outcome_rows=(OPEN, CLOSE, replace(CLOSE, price=D(1), ref="unused-conflict")),
    )
    assert row.status == "ABSTAINED" and row.reason == "probability_saturated"
    assert row.feature == feature and row.baseline_probability_exact == F(1, 2)
    assert row.logistic_probability_exact is row.label is None
    assert _counts(report) == (1, 0, 0, 0, 1, 0, 0, 0)
    _empty(report)


def test_empty_validation_set_and_all_future_or_unresolved_never_become_known_zero():
    empty = score(TRAIN, anchors=ANCHORS)
    assert _counts(empty) == (0,) * 8 and empty.rows == ()
    _empty(empty)
    all_future = score(
        (*TRAIN, FEATURE2), anchors=(*ANCHORS, VAL2), plan=LONG_PLAN, score_at=FIT + US
    )
    assert _counts(all_future) == (1, 1, 0, 0, 0, 0, 0, 0)
    _hidden(all_future.rows[0], "NOT_YET_ISSUED")
    _empty(all_future)
    pending = score(outcome_rows=(), score_at=FIT + US)
    assert _counts(pending) == (1, 0, 0, 0, 0, 1, 1, 0)
    _empty(pending)


def test_strict_fit_boundary_for_training_label_maturity_and_prevalence_synchronously():
    delayed = replace(TRAIN[-1], available_at=FIT)
    withheld = score((*TRAIN[:-1], delayed, V_FIX))
    assert (withheld.n_train, withheld.up_count, withheld.baseline_probability_exact) == (
        3,
        1,
        F(1, 3),
    )
    ready = score((*TRAIN[:-1], replace(delayed, available_at=FIT - US), V_FIX))
    assert (ready.n_train, ready.up_count, ready.baseline_probability_exact) == (4, 2, F(1, 2))
    assert ready.fit != withheld.fit
    assert withheld == score((*TRAIN[:-1], V_FIX))
    # Scoring tape cannot supply the missing training label.
    assert withheld == score((*TRAIN[:-1], V_FIX), outcome_rows=(OPEN, CLOSE, delayed))


@pytest.mark.parametrize("cut", [FIT - US, FIT, HOLD, HOLD + US, SCORE_AT.replace(tzinfo=None)])
def test_scoring_cut_strictly_follows_fit_and_precedes_holdout_aware(cut):
    with pytest.raises(ValueError):
        score(score_at=cut)


@pytest.mark.parametrize(
    "changes",
    [
        {"target": "unsupported"},
        {"series_id": ""},
        {"plan": DevelopmentPlan(HOLD, ())},
        {"anchors": (*ANCHORS, ANCHORS[0], V)},
        {"anchors": (*PINS, V)},
    ],
)
def test_invalid_scope_fails_instead_of_inventing_scores(changes):
    with pytest.raises(ValueError):
        score(**changes)


def test_raw_tape_bounds_exact_inclusive_and_invalid_members_before_issuance(monkeypatch):
    normal = score()
    anchors = (*PINS, *((H,) * (1024 - len(PINS))))
    raw = (*TRAIN, V_FIX)
    unused = replace(V_FIX, series_id="unused-other")
    issuance = (*raw, *((unused,) * (8192 - len(raw))))
    outcomes = (OPEN, CLOSE, *((unused,) * (8192 - 2)))
    assert score(issuance, anchors=anchors, outcome_rows=outcomes) == normal

    def forbidden(*args, **kwargs):
        pytest.fail("invalid bounded inputs reached S79 issuance")

    monkeypatch.setattr(comparison, "issue_development_logistic", forbidden)
    for changed in (
        {"anchors": (*anchors, H)},
        {"issue_rows": (*issuance, unused)},
        {"outcome_rows": (*outcomes, unused)},
        {"anchors": list(PINS)},
        {"issue_rows": list(raw)},
        {"outcome_rows": list(outcomes[:2])},
        {"anchors": (object(),)},
        {"issue_rows": (object(),)},
        {"outcome_rows": (object(),)},
    ):
        with pytest.raises(ValueError):
            comparison.score_development_logistic_comparison(**(_args() | changed))


def test_same_instants_in_different_timezone_and_hostile_decimal_context_no_external_io(
    monkeypatch,
):
    mark = replace(V_FIX, price=D("7244"))
    rows = (*REVERSE, mark)
    close = replace(CLOSE, price=OPEN.price)
    expected = score(rows, outcome_rows=(OPEN, close))
    original = builtins.__import__

    def forbidden(*args, **kwargs):
        pytest.fail("external model dependency or I/O reached synthetic score")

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
            assert (
                score(
                    rows,
                    outcome_rows=(close, OPEN),
                    score_at=SCORE_AT.astimezone(timezone(timedelta(hours=5, minutes=45))),
                )
                == expected
            )
            assert (ctx.flags, ctx.traps, ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax) == saved
    assert {f.name for f in fields(expected.rows[0])} == {
        "anchor",
        "status",
        "reason",
        "feature",
        "baseline_probability_exact",
        "logistic_probability_exact",
        "label",
    }
    with pytest.raises(FrozenInstanceError):
        expected.rows[0].label = None


def test_later_known_issuance_friday_corrections_cannot_rewrite_frozen_feature_or_gap_label():
    baseline = score(target="MONDAY_GAP")
    later = replace(
        V_FIX,
        price=D(50),
        ref="after-anchor-correction",
        revision=8,
        available_at=FIT + US,
        ingested_at=FIT + US,
    )
    conflict = replace(later, price=D(70), ref="after-anchor-conflict")
    assert score((*TRAIN, V_FIX, later, conflict), target="MONDAY_GAP") == baseline
    timely = replace(later, available_at=FIT, ingested_at=FIT)
    changed = score((*TRAIN, V_FIX, timely), target="MONDAY_GAP")
    assert changed.fit == baseline.fit
    assert changed.rows[0].feature == timely and changed.rows[0].label.up
    assert not baseline.rows[0].label.up
    assert changed.rows[0].logistic_probability_exact != baseline.rows[0].logistic_probability_exact


def test_two_correct_subnormal_tails_are_both_counted_and_log_losses_averaged_before_reporting():
    first = replace(V_FIX, price=D("7244"))
    second = replace(FEATURE2, price=D("7235"))
    flat1 = replace(CLOSE, price=OPEN.price)
    flat2 = replace(CLOSE2, price=OPEN2.price)
    report = score(
        (*REVERSE, first, second),
        anchors=(*ANCHORS, V, VAL2),
        plan=LONG_PLAN,
        score_at=CLOSE2.event_at,
        outcome_rows=(OPEN, flat1, OPEN2, flat2),
    )
    assert report.scored_count == report.paired_count == 2
    probs = tuple(row.logistic_probability_exact for row in report.rows)
    assert probs == (F(1, 2**1074), F(2, 2**1074))
    assert all(row.label.up is False for row in report.rows)
    _check_metrics(report.logistic, [(p, 0) for p in probs])
    assert report.logistic.brier_exact == (probs[0] ** 2 + probs[1] ** 2) / 2
    assert report.logistic.log_loss > 0 and report.logistic.log_loss.adjusted() == -324


@pytest.mark.parametrize("invalid", (0.0, 1.0, -0.01, float("nan"), float("inf"), True, D(".5")))
def test_internal_noninterior_or_nonnative_prediction_fault_rejected_instead_of_clipping(
    monkeypatch, invalid
):
    actual = comparison.issue_development_logistic

    def bad(**kwargs):
        issued = actual(**kwargs)
        corrupted = replace(issued.predictions[0], probability=invalid)
        return replace(issued, predictions=(corrupted,))

    monkeypatch.setattr(comparison, "issue_development_logistic", bad)
    with pytest.raises(ValueError, match="invalid matched logistic probability"):
        score()


@pytest.mark.parametrize("fault", ("cohort-count", "cohort-refs", "missing-feature"))
def test_internal_issuance_provenance_mismatch_rejected_before_target_scoring(monkeypatch, fault):
    actual = comparison.issue_development_logistic

    def bad(**kwargs):
        issued = actual(**kwargs)
        if fault == "cohort-count":
            return replace(issued, fit=replace(issued.fit, n_train=issued.fit.n_train + 1))
        if fault == "cohort-refs":
            scaler = replace(issued.fit.preprocessing, train_refs=("not-the-same-training",))
            return replace(issued, fit=replace(issued.fit, preprocessing=scaler))
        return replace(issued, predictions=(replace(issued.predictions[0], feature=None),))

    monkeypatch.setattr(comparison, "issue_development_logistic", bad)
    with pytest.raises(ValueError):
        score()


@pytest.mark.parametrize(
    "target,first_fix,second_fix", [("MONDAY_GAP", OPEN, OPEN2), ("MONDAY_CLOSE", CLOSE, CLOSE2)]
)
def test_latest_target_arithmetic_overflow_is_row_local_without_fallback_or_fake_score(
    target, first_fix, second_fix
):
    tiny_friday = replace(V_FIX, price=D("1e-1000000"), ref="tiny-friday")
    args = _args(
        (*TRAIN, tiny_friday, FEATURE2),
        target=target,
        anchors=(*ANCHORS, V, VAL2),
        plan=LONG_PLAN,
        score_at=CLOSE2.event_at,
    )
    old = replace(first_fix, price=D("0.001"), ref="finite-older-target")
    new = replace(
        old,
        price=D("0.01"),
        ref="overflow-newest-target",
        revision=2,
        available_at=old.event_at + US,
        ingested_at=old.event_at + US,
    )
    finite = comparison.score_development_logistic_comparison(
        **(args | {"outcome_rows": (old, second_fix)})
    )
    assert finite.scored_count == finite.paired_count == 2
    assert finite.rows[0].label.return_pct == D("1e999999")
    unresolved = comparison.score_development_logistic_comparison(
        **(args | {"outcome_rows": (old, new, second_fix)})
    )
    assert _counts(unresolved) == (2, 0, 0, 0, 0, 2, 1, 1)
    first = unresolved.rows[0]
    assert first.status == "UNRESOLVED" and first.reason == "target_unsupported_arithmetic"
    assert first.label is None and first.feature == tiny_friday
    assert first.baseline_probability_exact == finite.rows[0].baseline_probability_exact
    assert first.logistic_probability_exact == finite.rows[0].logistic_probability_exact
    assert 0 < first.logistic_probability_exact < 1 and unresolved.fit == finite.fit
    sibling = unresolved.rows[1]
    assert sibling == finite.rows[1] and sibling.label is not None
    _check_metrics(unresolved.logistic, [(sibling.logistic_probability_exact, sibling.label.up)])
    _check_metrics(unresolved.baseline, [(sibling.baseline_probability_exact, sibling.label.up)])
    # Future revision is not visible yet; same-revision conflict still fails.
    future = replace(new, available_at=CLOSE2.event_at + US)
    assert (
        comparison.score_development_logistic_comparison(
            **(args | {"outcome_rows": (old, future, second_fix)})
        )
        == finite
    )
    with pytest.raises(ValueError, match="conflict"):
        comparison.score_development_logistic_comparison(
            **(args | {"outcome_rows": (old, new, replace(new, ref="conflict"), second_fix)})
        )
    wrong_basis = replace(new, generation="other")
    mismatch = comparison.score_development_logistic_comparison(
        **(args | {"outcome_rows": (old, wrong_basis, second_fix)})
    )
    assert mismatch.rows[0].reason == "target_basis_mismatch"


@pytest.mark.parametrize("target,fix", [("MONDAY_GAP", OPEN), ("MONDAY_CLOSE", CLOSE)])
def test_single_paired_arithmetic_overflow_is_unknown_not_known_zero_or_sign_only(target, fix):
    tiny = replace(V_FIX, price=D("1e-1000000"))
    normal = replace(fix, price=D("100"))
    report, row = _one((*TRAIN, tiny), target=target, outcome_rows=(normal,))
    assert _counts(report) == (1, 0, 0, 0, 0, 1, 1, 0)
    assert row.reason == "target_unsupported_arithmetic" and row.label is None
    assert (
        row.feature == tiny
        and 0 < row.baseline_probability_exact < 1
        and 0 < row.logistic_probability_exact < 1
    )
    _empty(report)


def test_overflow_guard_does_not_swallow_invalid_selected_outcome_numeric_range():
    # A tiny Friday can be projected by S79, but this unadmitted score tape
    # price is structurally outside S59's fixed selected-price bounds.
    tiny_open = replace(OPEN, price=D("1e-1000000"))
    with pytest.raises(ValueError, match="invalid decimal range"):
        score(outcome_rows=(tiny_open, CLOSE))

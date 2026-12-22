"""Matched scoring of two frozen daily-vector predictors on synthetic fixtures only."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import timedelta, timezone
from decimal import ROUND_UP, Decimal, Inexact, localcontext
from fractions import Fraction

import pytest
from test_phase4_weekly_correlation import US
from test_phase4_weekly_daily_knn import _price_path, _render, _tape
from test_phase4_weekly_daily_scaler import _numeric_tape
from test_phase4_weekly_research import SERIES

from autoaxe.domain.weekly_daily_comparison import (
    issue_weekly_daily_comparison,
    score_weekly_daily_comparison,
)
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

D = Decimal
F = Fraction
XY = ((0, 0), (0, 1), (20, 0), (40, 1), (8, 3), (20, 0))
RAW, ANCHORS, PLAN = _tape(
    [_price_path((x, y, 0, 0, 0)) for x, y in XY], 4, (False, True, False, True, True, False)
)
# Six close fixes and the following Monday OPEN, CLOSE for each disjoint week.
# Forecast issuance does not need and in most tests does not receive validation labels.
FEATURE_TAPE = tuple(row for i, row in enumerate(RAW) if i // 8 < 4 or i % 8 < 6)
VAL1, VAL2 = ANCHORS[4:]
O1, C1, O2, C2 = RAW[38], RAW[39], RAW[46], RAW[47]
END = PLAN.windows[0].validation_end
FULL_CUT = PLAN.holdout_start - US


def _issue(rows=FEATURE_TAPE, anchors=ANCHORS, plan=PLAN, target="MONDAY_GAP"):
    return issue_weekly_daily_comparison(
        series_id=SERIES, target=target, plan=plan, anchors=anchors, rows=rows
    )


def _score(issue, rows=(), cut=FULL_CUT):
    return score_weekly_daily_comparison(issue=issue, score_at=cut, rows=rows)


def _counts(r):
    return (
        r.validation_count,
        r.not_yet_issued_count,
        r.feature_dropped_count,
        r.baseline_abstained_count,
        r.knn_abstained_count,
        r.paired_count,
        r.unresolved_count,
        r.scored_count,
    )


def _metrics(m, loss, accuracy):
    assert (m.brier_exact, m.accuracy_exact, m.brier, m.accuracy) == (
        loss,
        accuracy,
        _render(loss) if loss is not None else None,
        _render(accuracy) if accuracy is not None else None,
    )
    if loss is not None:
        assert type(m.brier_exact) is F and type(m.accuracy_exact) is F
        assert type(m.brier) is D and type(m.accuracy) is D


def test_matched_prevalence_and_exact_scores_without_training_or_friday_tape():
    issue = _issue()
    assert issue == _issue(RAW[::-1], ANCHORS[::-1])
    assert (issue.train_count, issue.up_count, issue.baseline_probability_exact) == (4, 2, F(1, 2))
    assert [p.probability_exact for p in issue.knn.predictions] == [F(2, 3), F(1, 3)]
    r = _score(issue, (O2, O1))
    assert _counts(r) == (2, 0, 0, 0, 0, 2, 0, 2)
    assert [row.anchor for row in r.rows] == [VAL1, VAL2]
    for item, origin, at, prob, ret in zip(
        r.rows, (RAW[37], RAW[45]), (O1, O2), (F(2, 3), F(1, 3)), ("100", "0"), strict=True
    ):
        assert (
            item.status,
            item.reason,
            item.baseline_probability_exact,
            item.knn_probability_exact,
        ) == ("SCORED", None, F(1, 2), prob)
        assert (
            item.label.target_id,
            item.label.refs,
            item.label.return_pct,
            item.label.known_at,
        ) == ("MONDAY_GAP", (origin.ref, at.ref), D(ret), at.event_at)
    _metrics(r.baseline, F(1, 4), F(1, 2))  # p == 1/2 means non-up.
    _metrics(r.knn, F(1, 9), F(1))
    assert tuple(f.name for f in fields(r.rows[0])) == (
        "anchor",
        "status",
        "reason",
        "baseline_probability_exact",
        "knn_probability_exact",
        "label",
    )
    with pytest.raises(FrozenInstanceError):
        r.rows[0].label = None
    with pytest.raises(FrozenInstanceError):
        issue.train_count = 10


def test_truth_changes_neither_forecast_and_brier_never_uses_display_rates():
    issued = _issue()
    before = _score(issued, (O1, O2))
    # Make the first actual gap flat and the second positive, without touching
    # the features or S58 vote. Both exact losses must now be 4/9.
    flip1 = replace(O1, price=RAW[37].price, ref="new-gap-1")
    flip2 = replace(O2, price=D(2) * RAW[45].price, ref="new-gap-2")
    after = _score(issued, (flip1, flip2))
    for a, b in zip(before.rows, after.rows, strict=True):
        assert (a.baseline_probability_exact, a.knn_probability_exact) == (
            b.baseline_probability_exact,
            b.knn_probability_exact,
        )
        assert a.label.up != b.label.up and a.label.refs != b.label.refs
    _metrics(after.baseline, F(1, 4), F(1, 2))
    _metrics(after.knn, F(4, 9), F(0))
    wrong = (
        sum(
            (F(p.probability) - int(row.label.up)) ** 2
            for p, row in zip(issued.knn.predictions, after.rows, strict=True)
        )
        / 2
    )
    assert _render(wrong) != after.knn.brier
    assert issued == _issue((*FEATURE_TAPE, flip2, flip1))


def test_missing_feature_or_label_in_training_cannot_inflate_baseline_support():
    # This row's gap is positive. A one-dimensional Friday-only baseline would
    # still use it even though Wednesday is missing; the daily baseline must not.
    for omitted in (RAW[11], RAW[14]):
        issue = _issue(tuple(r for r in FEATURE_TAPE if r is not omitted))
        assert (issue.train_count, issue.up_count, issue.baseline_probability_exact) == (
            3,
            1,
            F(1, 3),
        )
        assert len(issue.knn.scaling.fold.train) == 3
        assert [(d.anchor, d.reason) for d in issue.knn.scaling.fold.dropped] == [
            (
                ANCHORS[1],
                "incomplete_features" if omitted is RAW[11] else "label_unavailable_at_fit",
            )
        ]
        r = _score(issue, (O1, O2))
        assert _counts(r) == (2, 0, 0, 0, 0, 2, 0, 2)
        assert all(s.baseline_probability_exact == F(1, 3) for s in r.rows)
        _metrics(r.baseline, F(5, 18), F(1, 2))


def test_unissued_future_drop_is_hidden_until_its_cutoff_and_not_a_model_abstention():
    # Omit Wednesday from second query. Put mutually conflicting target receipts
    # on that Monday; even after it is due no outcome should ever be examined.
    without_wed = tuple(x for x in FEATURE_TAPE if x is not RAW[8 * 5 + 3])
    issue = _issue(without_wed)
    assert len(issue.knn.predictions) == 1 and issue.knn.predictions[0].anchor == VAL1
    truth = (O1, O2, replace(O2, ref="conflicting-unused"))
    early = _score(issue, truth, VAL2.cutoff - US)
    # Neither the future eligibility nor its reason can leak into this entire report.
    assert early == _score(_issue(), (O1, O2), VAL2.cutoff - US)
    assert _counts(early) == (2, 1, 0, 0, 0, 1, 0, 1)
    future = early.rows[1]
    assert (
        future.status,
        future.reason,
        future.baseline_probability_exact,
        future.knn_probability_exact,
        future.label,
    ) == ("NOT_YET_ISSUED", None, None, None, None)
    for cut in (VAL2.cutoff, FULL_CUT):
        r = _score(issue, truth, cut)
        assert _counts(r) == (2, 0, 1, 0, 0, 1, 0, 1)
        assert r.rows[0] == early.rows[0]
        dropped = r.rows[1]
        assert (
            dropped.status,
            dropped.reason,
            dropped.baseline_probability_exact,
            dropped.knn_probability_exact,
            dropped.label,
        ) == ("FEATURE_DROPPED", "incomplete_features", None, None, None)
        _metrics(r.knn, F(1, 9), F(1))


def test_later_complete_forecast_changes_from_unissued_to_paired_without_previewing_its_truth():
    issued = _issue()
    early = _score(issued, (O1, O2), VAL2.cutoff - US)
    assert _counts(early) == (2, 1, 0, 0, 0, 1, 0, 1)
    assert early.rows[1].knn_probability_exact is None and early.rows[1].label is None
    at = _score(issued, (O1, O2), VAL2.cutoff)
    assert _counts(at) == (2, 0, 0, 0, 0, 2, 1, 1)
    later = at.rows[1]
    assert (later.status, later.reason, later.knn_probability_exact, later.label) == (
        "UNRESOLVED",
        "target_unavailable_at_score",
        F(1, 3),
        None,
    )
    _metrics(at.knn, F(1, 9), F(1))


@pytest.mark.parametrize("n", [0, 1, 2])
def test_unpaired_abstentions_never_resolve_even_a_conflicting_mutual_monday(n):
    issued = _issue(anchors=(*ANCHORS[:n], VAL1, VAL2))
    score = _score(issued, (O1, replace(O1, ref="poison-a"), O2, replace(O2, ref="poison-b")))
    assert _counts(score) == (2, 0, 0, 2 if n == 0 else 0, 2, 0, 0, 0)
    expected_base = (None, F(0), F(1, 2))[n]
    assert issued.baseline_probability_exact == expected_base
    for row in score.rows:
        assert (
            row.status,
            row.reason,
            row.baseline_probability_exact,
            row.knn_probability_exact,
            row.label,
        ) == (
            "ABSTAINED",
            "no_training_rows" if n == 0 else "insufficient_training_rows",
            expected_base,
            None,
            None,
        )
    _metrics(score.baseline, None, None)
    _metrics(score.knn, None, None)


@pytest.mark.parametrize("which", ["available_at", "ingested_at"])
def test_both_receipt_clocks_inclusive_and_known_zero_is_not_a_missing_row(which):
    issue = _issue()
    t = O2.event_at + timedelta(hours=2)
    flat = replace(O2, **{which: t})
    prior = _score(issue, (flat,), t - US)
    assert _counts(prior) == (2, 0, 0, 0, 0, 2, 2, 0)
    assert all(x.label is None and x.reason == "target_unavailable_at_score" for x in prior.rows)
    _metrics(prior.baseline, None, None)
    _metrics(prior.knn, None, None)
    exact = _score(issue, (flat,), t)
    assert _counts(exact) == (2, 0, 0, 0, 0, 2, 1, 1)
    assert exact.rows[1].label.return_pct == 0 and exact.rows[1].label.up is False
    assert exact.rows[1].label.known_at == t
    _metrics(exact.baseline, F(1, 4), F(1))
    _metrics(exact.knn, F(1, 9), F(1))
    assert _score(issue, (flat,), t + US).rows == exact.rows


def test_as_of_scores_use_latest_visible_revision_and_reject_conflicting_selected_version():
    issue = _issue()
    t = O1.event_at + timedelta(hours=1)
    higher = replace(O1, revision=2, final=False, ref="withdrawn", ingested_at=t)
    assert _score(issue, (higher, O1), t - US).rows[0].label.refs == (RAW[37].ref, O1.ref)
    withdrawn = _score(issue, (O1, higher), t)
    assert (withdrawn.rows[0].status, withdrawn.rows[0].reason, withdrawn.rows[0].label) == (
        "UNRESOLVED",
        "target_unavailable_at_score",
        None,
    )
    new = replace(higher, final=True, price=RAW[37].price, ref="corrected")
    chosen = _score(issue, (new, O1), t)
    assert chosen.rows[0].label.refs == (RAW[37].ref, new.ref)
    assert chosen.rows[0].label.known_at == t and chosen.rows[0].label.up is False
    with pytest.raises(ValueError):
        _score(issue, (new, replace(new, ref="different"), O1), t)
    # Exact other series never substitutes for the pinned series.
    assert _score(issue, (replace(O1, series_id="other"),), t).rows[0].label is None


@pytest.mark.parametrize(
    "target,needed,unneeded",
    [
        ("MONDAY_CLOSE", (C1,), (O1,)),
        ("MONDAY_GAP", (O1,), (C1,)),
        ("MONDAY_INTRADAY", (O1, C1), ()),
    ],
)
def test_only_selected_outcome_legs_affect_score_and_frozen_friday_is_not_reselected(
    target, needed, unneeded
):
    issue = _issue(target=target)
    origin = RAW[37]
    # No raw Friday or training price is needed for scoring. Even a same-version
    # conflicting Friday cannot rewrite the origin that accompanied the forecast.
    extra = [
        origin,
        replace(origin, price=D("773"), ref="changed-at-original-cut"),
        RAW[0],
        replace(RAW[0], ref="irrelevant-training-conflict"),
    ]
    for unused in unneeded:
        extra.extend((unused, replace(unused, ref="irrelevant-other-leg")))
    r = _score(issue, (*extra, *needed))
    assert r == _score(issue, needed)
    lab = r.rows[0].label
    implied = {
        "MONDAY_CLOSE": (origin.ref, C1.ref),
        "MONDAY_GAP": (origin.ref, O1.ref),
        "MONDAY_INTRADAY": (O1.ref, C1.ref),
    }
    assert lab.target_id == target and lab.refs == implied[target]
    assert lab.known_at == max(z.event_at for z in needed)
    assert issue.knn.predictions[0].feature_fixes[-1] == origin


@pytest.mark.parametrize(
    "field,bad", [("currency", "EUR"), ("generation", "v2"), ("adjustment", "raw")]
)
@pytest.mark.parametrize("target", ["MONDAY_GAP", "MONDAY_CLOSE", "MONDAY_INTRADAY"])
def test_incoherent_basis_never_enters_denominator_even_if_both_monday_legs_match(
    field, bad, target
):
    issue = _issue(target=target)
    wrong = (replace(O1, **{field: bad}), replace(C1, **{field: bad}))
    r = _score(issue, wrong)
    assert _counts(r) == (2, 0, 0, 0, 0, 2, 2, 0)
    assert (r.rows[0].status, r.rows[0].reason, r.rows[0].label) == (
        "UNRESOLVED",
        "target_basis_mismatch",
        None,
    )
    assert r.rows[1].reason == "target_unavailable_at_score"
    if target == "MONDAY_INTRADAY":
        missing = _score(issue, (wrong[0],))
        assert missing.rows[0].reason == "target_unavailable_at_score"


def test_local_scaling_abstention_cannot_change_other_queries_or_either_denominator():
    tape, anchors, plan = _numeric_tape(41)
    issue = _issue(tape, anchors, plan)
    first, second = issue.knn.predictions
    assert first.reason == "validation_numeric_limit" and second.reason is None
    opens = [bounds(a.friday + timedelta(days=3), XNYS_VERSION)[0] for a in anchors[-2:]]
    bad, good = [next(q for q in tape if q.event_at == at) for at in opens]
    scored = _score(
        issue, (bad, replace(bad, ref="ignored-conflict"), good), plan.holdout_start - US
    )
    assert _counts(scored) == (2, 0, 0, 0, 1, 1, 0, 1)
    a, b = scored.rows
    assert (a.status, a.reason, a.baseline_probability_exact, a.knn_probability_exact, a.label) == (
        "ABSTAINED",
        "validation_numeric_limit",
        F(0),
        None,
        None,
    )
    assert b.status == "SCORED" and b.label.up is False
    _metrics(scored.baseline, F(0), F(1))
    _metrics(scored.knn, F(0), F(1))


def test_score_gate_utc_offset_aliases_and_masked_future_rows():
    issue = _issue()
    w = PLAN.windows[0]
    for cut in (
        w.fit_at - US,
        w.fit_at,
        PLAN.holdout_start,
        PLAN.holdout_start + US,
        END.replace(tzinfo=None),
    ):
        with pytest.raises(ValueError):
            _score(issue, (), cut)
    assert _score(issue, (O1, O2), END) == _score(
        issue, (O1, O2), END.astimezone(timezone(timedelta(hours=9)))
    )
    assert _score(issue, (O1, O2), w.fit_at + US).scored_count == 0
    # Bring fit slightly earlier than the first validation close: all queries are unissued.
    early_plan = replace(PLAN, windows=(replace(w, fit_at=w.fit_at - timedelta(hours=2)),))
    no = _score(_issue(plan=early_plan), (O1, O2), w.fit_at - US)
    assert _counts(no) == (2, 2, 0, 0, 0, 0, 0, 0)
    assert all(row.status == "NOT_YET_ISSUED" and row.label is None for row in no.rows)
    _metrics(no.baseline, None, None)
    _metrics(no.knn, None, None)


def test_exact_comparison_preserves_decimal_precision_and_sticky_flags():
    issue = _issue()
    expected = _score(issue, (O2, O1))
    for flag in (False, True):
        with localcontext() as c:
            c.prec = 2
            c.rounding = ROUND_UP
            c.clear_flags()
            c.traps[Inexact] = True
            c.flags[Inexact] = flag
            before = (c.prec, c.rounding, dict(c.flags), dict(c.traps))
            delivered = _score(issue, (O1, O2))
            assert (c.prec, c.rounding, dict(c.flags), dict(c.traps)) == before
        assert delivered == expected


def test_knn_fit_numeric_limit_keeps_a_valid_baseline_without_scoring_it_on_its_own():
    tape, anchors, plan = _numeric_tape(42)
    issue = _issue(tape, anchors, plan)
    assert (issue.train_count, issue.up_count, issue.baseline_probability_exact) == (42, 0, F(0))
    assert issue.knn.reason == "training_numeric_limit"
    scored = _score(issue, (), plan.holdout_start - US)
    assert _counts(scored) == (2, 0, 0, 0, 2, 0, 0, 0)
    assert all(
        (r.status, r.reason, r.baseline_probability_exact, r.knn_probability_exact, r.label)
        == ("ABSTAINED", "training_numeric_limit", F(0), None, None)
        for r in scored.rows
    )
    _metrics(scored.baseline, None, None)
    _metrics(scored.knn, None, None)


def test_late_open_does_not_delay_close_target_and_intraday_keeps_last_of_both_receipts():
    arrival = C1.event_at + timedelta(minutes=7)
    late_open = replace(O1, ingested_at=arrival, ref="open-arrived-after-close")
    data = (C1, late_open)
    for target in ("MONDAY_GAP", "MONDAY_CLOSE", "MONDAY_INTRADAY"):
        issue = _issue(target=target)
        early = _score(issue, data, arrival - US)
        reached = _score(issue, data, arrival)
        if target == "MONDAY_CLOSE":
            assert early.rows[0].label == reached.rows[0].label
            assert early.rows[0].label.known_at == C1.event_at
        else:
            assert early.rows[0].reason == "target_unavailable_at_score"
            assert reached.rows[0].label.known_at == arrival
        assert reached.rows[0].status == "SCORED"
        assert reached.rows[1].status == "NOT_YET_ISSUED"


@pytest.mark.parametrize(
    "kind",
    [
        "baseline-count",
        "prevalence",
        "other-target",
        "different-source",
        "duplicate-neighbor",
        "label-ref",
        "receipt-time",
        "vote",
        "rank",
    ],
)
def test_inconsistent_frozen_join_is_rejected_instead_of_silently_switching_forecasts(kind):
    # These are inconsistent copies of a trusted in-process receipt, not an
    # authentication claim. No raw forecast data is available to repair them.
    issue = _issue()
    k = issue.knn
    p, other = k.predictions
    a, b, c = p.neighbors
    if kind == "baseline-count":
        broken = replace(issue, up_count=3)
    elif kind == "prevalence":
        broken = replace(issue, baseline_probability_exact=F(2, 3))
    else:
        if kind == "other-target":
            p = replace(p, target="MONDAY_INTRADAY")
        elif kind == "different-source":
            p = replace(p, feature_fixes=other.feature_fixes)
        elif kind == "duplicate-neighbor":
            p = replace(p, neighbors=(a, b, b))
        elif kind == "label-ref":
            p = replace(
                p, neighbors=(replace(a, label_refs=("other-friday", "other-monday")), b, c)
            )
        elif kind == "receipt-time":
            p = replace(p, neighbors=(replace(a, known_at=a.known_at + US), b, c))
        elif kind == "vote":
            p = replace(p, probability_exact=F(0), probability=D(0))
        else:
            p = replace(p, neighbors=(c, b, a))
        broken = replace(issue, knn=replace(k, predictions=(p, other)))
    with pytest.raises(ValueError):
        _score(broken, (O1, O2))


def test_empty_development_cohort_and_bounded_scoring_tape_remain_distinct_from_zero_score():
    issue = _issue(rows=(), anchors=())
    assert (issue.train_count, issue.up_count, issue.baseline_probability_exact) == (0, 0, None)
    result = _score(issue, (O2,) * 8192, END)
    assert (
        result.series_id,
        result.target,
        result.window,
        result.holdout_start,
        result.score_at,
    ) == (SERIES, "MONDAY_GAP", PLAN.windows[0], PLAN.holdout_start, END)
    assert _counts(result) == (0, 0, 0, 0, 0, 0, 0, 0) and result.rows == ()
    _metrics(result.baseline, None, None)
    _metrics(result.knn, None, None)
    with pytest.raises(ValueError):
        _score(issue, (O2,) * 8193, END)
    with pytest.raises(ValueError):
        _score(issue, (object(),), END)

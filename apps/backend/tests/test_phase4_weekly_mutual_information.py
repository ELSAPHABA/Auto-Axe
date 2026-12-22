"""Empirical bits describe a predeclared 2x2 synthetic table, not a trading signal."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, ROUND_UP, Context, Decimal, Inexact, Rounded, localcontext
from functools import cache

import pytest
from test_phase4_weekly_conditional_frequency import DEFAULT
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
from autoaxe.domain.weekly_mutual_information import summarize_development_mutual_information
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

D = Decimal


def _report(rows, **changes):
    args = dict(
        series_id=SERIES,
        target="MONDAY_INTRADAY",
        plan=PLAN,
        anchors=ANCHORS,
        rows=rows,
        threshold=DEFAULT,
    )
    return summarize_development_mutual_information(**(args | changes))


def _cells(r):
    t = r.table
    return (
        t.below_nonpositive,
        t.below_positive,
        t.at_or_above_nonpositive,
        t.at_or_above_positive,
    )


def _margins(r):
    t = r.table
    return t.below_total, t.at_or_above_total, t.nonpositive_total, t.positive_total


@cache
def _sessions():
    # Calendar selects legitimate fixture timestamps only. Contingency tables
    # and independent numerical expectations are chosen before rows are made.
    day = date(2024, 2, 2)
    stamps = []
    while len(stamps) < 64:
        week = [bounds(day - timedelta(days=k), XNYS_VERSION) for k in range(5)]
        monday = bounds(day + timedelta(days=3), XNYS_VERSION)
        if all(week) and monday is not None:
            stamps.append((week[0][1], monday[0], monday[1]))
        day += timedelta(weeks=1)
    return tuple(stamps)


def _args_for_table(a, b, c, d):
    entries = (
        ((False, False),) * a + ((False, True),) * b + ((True, False),) * c + ((True, True),) * d
    )
    anchors, rows = [], []
    for i, ((high, positive), (fri, op, close)) in enumerate(
        zip(entries, _sessions(), strict=False)
    ):
        anchors.append(WeeklyAnchor(fri.date(), fri))
        # Equal-to-threshold Friday values are ALL in the upper row. Mix zero
        # and genuinely negative observed returns in the nonpositive column.
        change = 7 if positive else -(i % 2)
        rows.extend(
            (
                _fix(fri, 200 if high else 150, f"f-{i}"),
                _fix(op, 100, f"o-{i}"),
                _fix(close, 100 + change, f"c-{i}"),
            )
        )
    assert len(anchors) == len(entries)
    plan = DevelopmentPlan(HOLD, (BaselineWindow(FIT, HOLD),))
    return dict(
        rows=tuple(rows),
        anchors=tuple(anchors),
        plan=plan,
        threshold=replace(DEFAULT, declared_at=_t("2024-01-01", "00:00")),
    )


def _high_precision_entropy_identity(cells):
    # Independent H(row)+H(col)-H(joint), not the usual sum of cell-wise
    # likelihood ratios. All test cases lie far from Decimal34 rounding ties.
    a, b, c, d = cells
    n = sum(cells)

    def entropy(counts):
        total = D(0)
        for k in counts:
            if k:
                p = D(k) / n
                total -= p * p.ln() / D(2).ln()
        return total

    with localcontext(Context(prec=145, rounding=ROUND_HALF_EVEN)):
        value = entropy((a + b, c + d)) + entropy((a + c, b + d)) - entropy(cells)
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        return +value


def test_empty_is_undefined_but_one_known_mature_pair_has_exact_zero_bits():
    empty = _report(())
    assert empty.n == 0 and empty.bits is None
    assert _cells(empty) == _margins(empty) == (0, 0, 0, 0)
    single = _report(_pairs(intraday=(0, 1, 1, 1))[:3])
    assert (single.n, _cells(single), _margins(single), single.bits) == (
        1,
        (1, 0, 0, 0),
        (1, 0, 1, 0),
        D(0),
    )


@pytest.mark.parametrize(
    ("cells", "want"),
    [
        ((2, 0, 0, 2), 1),
        ((0, 2, 2, 0), 1),
        ((1, 1, 1, 1), 0),
        ((1, 2, 2, 4), 0),
        ((0, 0, 3, 4), 0),
        ((2, 0, 3, 0), 0),
        ((0, 0, 0, 4), 0),
    ],
    ids=(
        "balanced-pure",
        "balanced-anti",
        "independent",
        "nonuniform-independent",
        "constant-row",
        "constant-column",
        "both-constant",
    ),
)
def test_exact_independence_or_one_bit_dependence_and_marginals(cells, want):
    a, b, c, d = cells
    r = _report(**_args_for_table(*cells))
    assert (r.n, _cells(r), _margins(r)) == (sum(cells), cells, (a + b, c + d, a + c, b + d))
    assert type(r.bits) is D
    assert r.bits == D(want)
    if want == 0:
        assert not r.bits.is_signed()


@pytest.mark.parametrize("cells", [(1, 0, 0, 2), (1, 2, 3, 1), (0, 2, 1, 4), (9, 10, 10, 11)])
def test_report_matches_high_precision_entropy_for_skew_zero_cell_or_near_independence(cells):
    r = _report(**_args_for_table(*cells))
    expected = _high_precision_entropy_identity(cells)
    assert r.bits == expected and D(0) < r.bits < D(1)
    if cells == (9, 10, 10, 11):
        # a*d-b*c=-1, so this is weak dependence, not exact independence.
        assert r.bits < D("0.00001")
    if cells == (1, 0, 0, 2):
        # Perfect ordering of skewed Bernoulli classes is not normalized to 1 bit.
        assert r.bits == D("0.9182958340544895147870722772811498")


def test_swapping_either_axis_preserves_bits_not_cell_identity_and_is_not_directional():
    inputs = [(1, 2, 3, 1), (3, 1, 1, 2), (2, 1, 1, 3)]
    outputs = [_report(**_args_for_table(*counts)) for counts in inputs]
    assert [_cells(r) for r in outputs] == inputs
    assert len({r.bits for r in outputs}) == 1
    args = _args_for_table(*inputs[0])
    assert (
        _report(**(args | {"rows": args["rows"][::-1], "anchors": args["anchors"][::-1]}))
        == outputs[0]
    )


def test_close_exactly_on_threshold_and_zero_outcome_have_different_axis_conventions():
    raw = _pairs((100, 200, 200, 300), (4, 0, -1, 2))
    r = _report(raw)
    assert (r.series_id, r.target, r.window, r.holdout_start, r.threshold) == (
        SERIES,
        "MONDAY_INTRADAY",
        PLAN.windows[0],
        HOLD,
        DEFAULT,
    )
    assert (_cells(r), _margins(r)) == ((0, 1, 2, 1), (1, 3, 2, 2))
    raised = _report(raw, threshold=replace(DEFAULT, value=D("200." + "0" * 40 + "1")))
    assert (_cells(raised), _margins(raised)) == ((2, 1, 0, 1), (3, 1, 2, 2))


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_exact_fit_clock_removes_unknown_truth_from_table_and_does_not_count_it_as_nonpositive(
    clock,
):
    raw = list(_pairs((100, 200, 200, 300), (4, 0, -1, 2)))
    raw[-1] = replace(raw[-1], **{clock: FIT})
    late = _report(tuple(raw))
    assert (late.n, _cells(late)) == (3, (0, 1, 2, 0))
    assert _report(tuple(raw), target="MONDAY_GAP").n == 4
    raw[-1] = replace(raw[-1], **{clock: FIT - US})
    exact = _report(tuple(raw))
    assert (exact.n, _cells(exact)) == (4, (0, 1, 2, 1))
    withdrawn = replace(raw[-1], revision=2, final=False)
    assert _report((*raw, withdrawn)) == late


def test_other_target_can_reverse_direction_without_changing_marginal_support_size():
    raw = _raw((100, 200, 300, 400), (100, 210, 270, 400), (95, 205, 290, 401))
    policy = replace(DEFAULT, value=D(300))
    assert _cells(_report(raw, target="MONDAY_GAP", threshold=policy)) == (1, 1, 2, 0)
    assert _cells(_report(raw, target="MONDAY_CLOSE", threshold=policy)) == (1, 1, 1, 1)
    assert _cells(_report(raw, target="MONDAY_INTRADAY", threshold=policy)) == (2, 0, 0, 2)


def test_validation_holdout_and_incompatible_source_cannot_change_the_threshold_or_counts():
    raw = _pairs((100, 200, 200, 300), (4, 0, -1, 2))
    val, hold = WeeklyAnchor(FIT.date(), FIT), WeeklyAnchor(HOLD.date(), HOLD)
    junk = (
        _fix(FIT, 1, "v1"),
        _fix(FIT, 999, "v2"),
        _fix(HOLD, 1, "h1"),
        _fix(HOLD, 999, "h2"),
        replace(raw[-1], series_id="compatible", ref="other", price=D(1)),
        replace(raw[0], revision=3, ingested_at=HOLD, price=D("1E+10")),
    )
    assert _report((*raw, *junk), anchors=(*ANCHORS, val, val, hold, hold)) == _report(raw)


def test_predeclaration_uses_actual_earliest_admitted_close_not_a_later_anchor_cutoff():
    raw = _pairs()
    first = ANCHORS[0]
    anchors = (replace(first, cutoff=first.cutoff + timedelta(seconds=2)), *ANCHORS[1:])
    for when in (first.cutoff, first.cutoff + US):
        with pytest.raises(ValueError):
            _report(raw, anchors=anchors, threshold=replace(DEFAULT, declared_at=when))
    assert (
        _report(
            raw[:2] + raw[3:],
            anchors=anchors,
            threshold=replace(DEFAULT, declared_at=first.cutoff + US),
        ).n
        == 3
    )
    with pytest.raises(ValueError):
        _report((), threshold=replace(DEFAULT, declared_at=FIT))


def test_unequal_mature_price_bases_reject_and_unadmitted_rows_do_not_pollute_comparison():
    raw = list(_pairs())
    raw[-3] = replace(raw[-3], currency="EUR")
    with pytest.raises(ValueError):
        _report(tuple(raw))
    assert _report(tuple(raw[:-1])).n == 3
    with pytest.raises(ValueError):
        _report(tuple(raw[:-1]), threshold=replace(DEFAULT, adjustment="different"))


def test_frozen_descriptor_has_no_prediction_or_io_and_keeps_decimal_state(monkeypatch):
    def no_effect(*args, **kwargs):
        pytest.fail("synthetic contingency table attempted external I/O")

    args = _args_for_table(9, 10, 10, 11)
    with localcontext() as ctx, monkeypatch.context() as guard:
        ctx.prec, ctx.rounding = 2, ROUND_UP
        ctx.traps[Inexact] = ctx.traps[Rounded] = True
        ctx.flags[Inexact] = True
        old_flags, old_traps = dict(ctx.flags), dict(ctx.traps)
        for target in ("builtins.open", "socket.socket", "subprocess.Popen"):
            guard.setattr(target, no_effect)
        r = _report(**args)
        assert (dict(ctx.flags), dict(ctx.traps), ctx.prec, ctx.rounding) == (
            old_flags,
            old_traps,
            2,
            ROUND_UP,
        )
    assert r.bits == _high_precision_entropy_identity((9, 10, 10, 11))
    assert tuple(f.name for f in fields(r)) == (
        "series_id",
        "target",
        "window",
        "holdout_start",
        "threshold",
        "n",
        "table",
        "bits",
    )
    assert tuple(f.name for f in fields(r.table)) == (
        "below_nonpositive",
        "below_positive",
        "at_or_above_nonpositive",
        "at_or_above_positive",
        "below_total",
        "at_or_above_total",
        "nonpositive_total",
        "positive_total",
    )
    with pytest.raises(FrozenInstanceError):
        r.bits = D(0)
    with pytest.raises(FrozenInstanceError):
        r.table.positive_total = 0

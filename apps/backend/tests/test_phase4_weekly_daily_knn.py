"""Functional evidence for fixed k=3 over five Friday-known daily returns, synthetic only."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, ROUND_UP, Context, Decimal, Inexact, localcontext
from fractions import Fraction
from random import Random
from statistics import pvariance

import pytest
from test_phase4_weekly_correlation import US
from test_phase4_weekly_daily_feature_fold import (
    ANCHORS,
    CLOSE,
    END,
    OPEN,
    ROWS,
    T1,
    T2,
    V1,
    V2,
    _april_evidence,
    _strip,
    _swap,
)
from test_phase4_weekly_daily_scaler import THREE, _numeric_tape, _scale, _width
from test_phase4_weekly_research import SERIES, fix

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_daily_knn import predict_weekly_daily_knn
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

D = Decimal
F = Fraction


def _knn(rows=ROWS, anchors=ANCHORS, plan=THREE, target="MONDAY_GAP"):
    return predict_weekly_daily_knn(
        series_id=SERIES, target=target, plan=plan, anchors=anchors, rows=rows
    )


def _price_path(returns):
    values = [1]
    for x in returns:
        values.append(values[-1] * (1 + x))
    return tuple(values)


def _tape(prices, n_train, up=None):
    # Nonoverlapping full feature weeks separated by at least two weeks.
    # Calendar only supplies genuine session instants; expected vectors are
    # determined independently by prices. Lexical references go BACKWARD in time.
    up = [False] * len(prices) if up is None else up
    anchors, data = [], []
    friday = date(2024, 2, 2)
    for i, path in enumerate(prices):
        assert len(path) == 6
        while True:
            days = [bounds(friday - timedelta(days=k), XNYS_VERSION) for k in range(4, -1, -1)]
            mon = bounds(friday + timedelta(days=3), XNYS_VERSION)
            if all(days) and mon:
                break
            friday += timedelta(days=7)
        prior = next(
            b for k in range(7, 12) if (b := bounds(friday - timedelta(days=k), XNYS_VERSION))
        )
        prefix = f"row-{len(prices) - i:03}"
        times = [prior[1], *(s[1] for s in days)]
        for j, (at, price) in enumerate(zip(times, path, strict=True)):
            data.append(fix(f"{prefix}-src-{j}", at, str(price)))
        # Flat gap is non-up; no validation outcome should be used even when
        # these public synthetic releases fall within the development window.
        data.append(fix(f"{prefix}-open", mon[0], str(path[-1] * (2 if up[i] else 1))))
        data.append(fix(f"{prefix}-close", mon[1], str(path[-1])))
        anchors.append(WeeklyAnchor(friday, times[-1]))
        friday += timedelta(days=14)
    fit, end = anchors[n_train].cutoff, anchors[-1].cutoff + timedelta(days=7)
    return (
        tuple(data),
        tuple(anchors),
        DevelopmentPlan(end + timedelta(days=14), (BaselineWindow(fit, end),)),
    )


def _render(x):
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        return D(x.numerator) / D(x.denominator)


@pytest.mark.parametrize("column", range(5))
def test_each_of_five_days_can_decide_the_identity_and_vote_of_neighbors(column):
    xs = (0, 1, 3, 6, 4)
    prices = [_price_path(tuple(x if j == column else 0 for j in range(5))) for x in xs]
    rows, anchors, plan = _tape(prices, 4, (False, False, True, True, False))
    r = _knn(rows, anchors, plan)
    assert (r.reason, r.k, r.version) == (None, 3, "weekly-daily-knn-k3-v1")
    assert r.scaling.fit.columns[column].variance_exact == F(21, 4)
    (p,) = r.predictions
    assert [n.anchor for n in p.neighbors] == [anchors[j] for j in (2, 3, 1)]
    assert [n.distance_squared for n in p.neighbors] == [F(v, 21) for v in (4, 16, 36)]
    assert [n.up for n in p.neighbors] == [True, True, False]
    assert (p.probability_exact, p.probability, p.reason) == (F(2, 3), _render(F(2, 3)), None)


def test_population_weights_change_top_three_membership_not_just_displayed_distances():
    xy = ((0, 0), (0, 1), (20, 0), (40, 1), (8, 3))
    prices = [_price_path((x, y, 0, 0, 0)) for x, y in xy]
    rows, anchors, plan = _tape(prices, 4, (False, True, False, True, False))
    r = _knn(rows, anchors, plan)
    assert [c.variance_exact for c in r.scaling.fit.columns] == [275, F(1, 4), 0, 0, 0]
    (p,) = r.predictions
    assert [n.anchor for n in p.neighbors] == [anchors[j] for j in (1, 3, 0)]
    assert [n.distance_squared for n in p.neighbors] == [F(v, 275) for v in (4464, 5424, 9964)]
    assert p.probability_exact == F(2, 3)
    # Unscaled distances would return rows 1,0,2, a vote of 1/3, not 2/3.
    assert [(8 - x) ** 2 + (3 - y) ** 2 for x, y in xy[:-1]] == [73, 68, 153, 1028]


def test_decimal34_coordinate_collision_is_not_a_tie_at_the_neighbor_boundary():
    h = 10**70
    xs = (0, 0, h, h - 1, 0)
    paths = [_price_path((x, 0, 0, 0, 0)) for x in xs]
    rows, a, plan = _tape(paths, 4, (False, False, False, True, False))
    r = _knn(rows, a, plan)
    assert r.scaling.train[2].z == r.scaling.train[3].z
    var = pvariance([F(x) for x in xs[:4]])
    farther, nearer = F(h * h, var), F((h - 1) ** 2, var)
    assert nearer < farther and _render(nearer) == _render(farther)
    (p,) = r.predictions
    assert [(n.anchor, n.distance_squared) for n in p.neighbors] == [
        (a[0], 0),
        (a[1], 0),
        (a[3], nearer),
    ]
    assert (p.probability_exact, p.probability) == (F(1, 3), _render(F(1, 3)))


def test_real_distance_tie_is_chronological_even_with_reversed_lexical_ids_and_input_order():
    paths = [(1,) * 6] * 4 + [_price_path((1, 1, 1, 1, 1))]
    rows, a, plan = _tape(paths, 4, (False, False, False, True, False))
    r = _knn(rows, a, plan)
    assert r == _knn(rows[::-1], a[::-1], plan)
    assert all((c.variance_exact, c.scale) == (F(0), D(1)) for c in r.scaling.fit.columns)
    (p,) = r.predictions
    assert p.probability_exact == p.probability == 0 and p.reason is None
    assert [n.anchor for n in p.neighbors] == list(a[:3])
    assert all(n.distance_squared == 5 for n in p.neighbors)
    assert all(type(n.distance_squared) is F for n in p.neighbors)
    assert p.neighbors[0].feature_refs > p.neighbors[1].feature_refs


@pytest.mark.parametrize(
    "target,votes", [("MONDAY_CLOSE", 1), ("MONDAY_GAP", 1), ("MONDAY_INTRADAY", 2)]
)
def test_forecast_evidence_is_feature_only_but_neighbors_bind_mature_requested_target(
    target, votes
):
    r = _knn(target=target)
    assert r.scaling == _scale(ROWS, ANCHORS, THREE, target)
    (p,) = r.predictions
    assert (p.series_id, p.target, p.anchor, p.feature_fixes, p.fit_at, p.validation_end) == (
        SERIES,
        target,
        V2,
        CLOSE[15:21],
        V2.cutoff,
        END.cutoff,
    )
    assert (p.probability_exact, p.probability) == (F(votes, 3), _render(F(votes, 3)))
    assert type(p.probability_exact) is F and type(p.probability) is D
    assert {n.anchor for n in p.neighbors} == {T1, T2, V1}
    original = {row.anchor: row for row in r.scaling.fold.train}
    for n in p.neighbors:
        t = original[n.anchor]
        assert n.feature_refs == tuple(x.ref for x in t.feature_fixes) and len(n.feature_refs) == 6
        assert (n.label_refs, n.up, n.known_at) == (t.label.refs, t.label.up, t.label.known_at)
        assert n.known_at < p.fit_at and type(n.up) is bool
    assert tuple(f.name for f in fields(p)) == (
        "series_id",
        "target",
        "anchor",
        "feature_fixes",
        "fit_at",
        "validation_end",
        "probability_exact",
        "probability",
        "neighbors",
        "reason",
    )
    assert tuple(f.name for f in fields(p.neighbors[0])) == (
        "anchor",
        "feature_refs",
        "label_refs",
        "known_at",
        "up",
        "distance_squared",
    )
    with pytest.raises(FrozenInstanceError):
        p.neighbors = ()
    with pytest.raises(FrozenInstanceError):
        p.neighbors[0].up = True


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
@pytest.mark.parametrize("shift", [-1, 0, 1])
def test_third_label_never_admits_at_fit_equality_or_a_microsecond_after(clock, shift):
    third = OPEN[2]
    data = _swap(ROWS, third, replace(third, **{clock: V2.cutoff + shift * US}))
    r = _knn(data)
    (p,) = r.predictions
    if shift < 0:
        assert r.reason is None and p.probability_exact == F(1, 3)
        assert next(n for n in p.neighbors if n.anchor == V1).known_at == V2.cutoff - US
    else:
        assert r.reason == p.reason == "insufficient_training_rows"
        assert (p.neighbors, p.probability_exact, p.probability) == ((), None, None)
        assert [(d.anchor, d.reason) for d in r.scaling.fold.dropped] == [
            (V1, "label_unavailable_at_fit")
        ]


@pytest.mark.parametrize("n", range(4))
def test_k_is_fixed_and_an_abstention_keeps_the_complete_query_identity(n):
    aa = (*(T1, T2, V1)[:n], V2)
    r = _knn(anchors=aa)
    assert r.k == 3 and len(r.scaling.fold.train) == n
    (p,) = r.predictions
    assert p.anchor == V2 and p.feature_fixes == CLOSE[15:21]
    if n == 3:
        assert r.reason is p.reason is None and len(p.neighbors) == 3
    else:
        assert r.reason == p.reason == "insufficient_training_rows"
        assert (p.neighbors, p.probability_exact, p.probability) == ((), None, None)
    if n == 0:
        assert r.scaling.reason == "no_training_rows"


def test_no_scoring_validation_truth_holdout_or_incomplete_query_is_ever_used_for_votes():
    r = _knn()
    # A conflicting pair of raw validation Monday outcomes occurs before
    # validation_end yet is NOT consumed. A fully populated held-out window is irrelevant.
    next_close = fix("unseen-val-close", V2.cutoff + timedelta(days=3), "111")
    extra = _april_evidence()
    poison = (
        *ROWS,
        next_close,
        replace(next_close, price=D("2")),
        replace(OPEN[3], ref="conflict"),
        *extra,
        replace(extra[-1], ref="held-out-conflict"),
    )
    assert _knn(poison, ANCHORS[::-1]) == r
    assert r == _knn(ROWS, (T1, T2, V1, V2))
    missing = _knn(_strip(ROWS, CLOSE[18]))
    assert missing.reason is None and missing.predictions == ()
    assert [(d.anchor, d.reason) for d in missing.scaling.fold.dropped] == [
        (V2, "incomplete_features")
    ]
    assert _knn(anchors=(T1, T2, V1)).predictions == ()


def test_changed_validation_prices_can_change_local_neighbors_but_not_training_fit():
    xy = ((0, 0), (0, 1), (20, 0), (40, 1), (8, 3))

    def builder(xy_):
        return _tape(
            [_price_path((x, y, 0, 0, 0)) for x, y in xy_], 4, (False, True, False, True, False)
        )

    a = _knn(*builder(xy))
    b = _knn(*builder((*xy[:4], (20, 0))))
    assert a.scaling.fit == b.scaling.fit and a.scaling.train == b.scaling.train
    assert a.scaling.fold.train == b.scaling.fold.train
    assert a.predictions[0].probability_exact != b.predictions[0].probability_exact


def test_predictions_preserve_caller_decimal_settings_and_both_clean_and_sticky_flags():
    expected = _knn()
    for sticky in (False, True):
        with localcontext() as ctx:
            ctx.clear_flags()
            ctx.prec, ctx.rounding = 2, ROUND_UP
            ctx.traps[Inexact] = True
            ctx.flags[Inexact] = sticky
            state = (ctx.prec, ctx.rounding, dict(ctx.traps), dict(ctx.flags))
            got = _knn(ROWS[::-1], ANCHORS[::-1])
            assert (ctx.prec, ctx.rounding, dict(ctx.traps), dict(ctx.flags)) == state
        assert got == expected


@pytest.mark.parametrize("n", [41, 42])
def test_s57_training_and_validation_numeric_limits_are_preserved_not_silently_bypassed(n):
    tape, anchors, plan = _numeric_tape(n)
    r = _knn(tape, anchors, plan)
    p, q = r.predictions
    assert (p.anchor, q.anchor) == anchors[-2:]
    if n == 42:
        assert r.reason == r.scaling.reason == p.reason == q.reason == "training_numeric_limit"
        assert r.scaling.fit is None
    else:
        assert r.scaling.reason is r.reason is None
        assert p.reason == "validation_numeric_limit"
        assert q.reason is None and len(q.neighbors) == 3
        assert q.neighbors[0].distance_squared == 0 and q.neighbors[0].anchor == anchors[0]
    for forecast in (p, q):
        if forecast.reason:
            assert (forecast.neighbors, forecast.probability, forecast.probability_exact) == (
                (),
                None,
                None,
            )


def test_one_unrankable_candidate_abstains_the_row_even_with_an_exact_zero_distance_neighbor():
    # A has volatile Monday only; B has volatile Tuesday and Wednesday.
    # The two independent fitted divisors are each admissible. Adding terms
    # across A and B can exceed the real guard even though their individual
    # distances from the all-one vector are all representable.
    a = [(10**120 + i, 1, 1, 1, 1, 1) for i in range(1, 22)]
    b = [(1, 1, 10**119 + 101 + 2 * j, 1, 1, 1) for j in range(21)]
    rows, anchors, plan = _tape([*a, *b, a[0], (1,) * 6], 42)
    r = _knn(rows, anchors, plan)
    assert r.reason is r.scaling.reason is None
    assert all(s.reason is None and s.z is not None for s in r.scaling.validation)
    raw = [tuple(F(y, x) - 1 for x, y in zip(path, path[1:], strict=False)) for path in (*a, *b)]
    by_col = [pvariance(xs) for xs in zip(*raw, strict=True)]
    terms = [(x - y) ** 2 / (v or 1) for x, y, v in zip(raw[0], raw[21], by_col, strict=True)]
    assert [_width(t) for t in terms] == [16659, 785, 16542, 1, 1]
    assert _width(sum(terms)) == 33982 > 32768
    assert r.scaling.fold.validation[0].x == r.scaling.fold.train[0].x
    no, yes = r.predictions
    assert (no.reason, no.neighbors, no.probability_exact, no.probability) == (
        "distance_numeric_limit",
        (),
        None,
        None,
    )
    assert yes.reason is None and len(yes.neighbors) == 3 and yes.probability_exact == 0
    # Keeping the second query alone gives exactly the same valid forecast.
    assert _knn(rows, (*anchors[:42], anchors[-1]), plan).predictions == (yes,)


def test_three_exact_matches_never_shortcut_an_oversized_other_candidate():
    # Three zero distances would completely determine the top-3. The contract
    # nevertheless requires *every* candidate to be measurable for this query.
    rng = Random(487331)
    common = rng.randrange(10**117, 10**118)
    ds = [common] * 3 + [rng.randrange(10**117, 10**118) for _ in range(22)]
    for n in (24, 25):
        values = ds[:n]
        paths = [(d, d + 1, d, d, d, d) for d in (*values, common)]
        rows, anchors, plan = _tape(paths, n)
        r = _knn(rows, anchors, plan)
        assert r.reason is r.scaling.reason is r.scaling.validation[0].reason is None
        assert r.scaling.validation[0].z is not None
        # Hand-derive both varying daily returns directly from synthetic prices.
        raw = [(F(1, d), F(-1, d + 1)) for d in values]
        va, vb = (pvariance(column) for column in zip(*raw, strict=True))
        a, b = raw[0]
        scores = [(x - a) ** 2 / va + (y - b) ** 2 / vb for x, y in raw]
        assert scores.count(F(0)) == 3
        (out,) = r.predictions
        if n == 24:
            assert max(map(_width, scores)) <= 32768
            assert out.reason is None and out.probability_exact == 0
            assert [(t.anchor, t.distance_squared) for t in out.neighbors] == [
                (anchor, F(0)) for anchor in anchors[:3]
            ]
        else:
            assert max(map(_width, scores)) > 32768
            assert (out.reason, out.neighbors, out.probability_exact, out.probability) == (
                "distance_numeric_limit",
                (),
                None,
                None,
            )

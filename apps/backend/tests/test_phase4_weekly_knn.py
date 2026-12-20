"""Synthetic development-only k=3 comparator and exact one-dimensional ranking."""

from dataclasses import replace
from datetime import timedelta
from decimal import ROUND_UP, Decimal, localcontext

import pytest
from test_phase4_weekly_fold import (
    A_ROWS,
    ANCHORS,
    B_ROWS,
    C_ROWS,
    D_ROWS,
    E_ROWS,
    MICRO,
    A,
    B,
    C,
    D,
    E,
    week,
)
from test_phase4_weekly_research import SERIES

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_knn import fit_development_knn

H, H_ROWS = week((4, 10))
PLAN = DevelopmentPlan(H.cutoff, (BaselineWindow(E.cutoff, H.cutoff),))
A_TRAIN = (replace(A_ROWS[0], price=Decimal("93")), A_ROWS[1], A_ROWS[2])
B_TRAIN = (
    replace(B_ROWS[0], price=Decimal("107")),
    B_ROWS[1],
    replace(B_ROWS[2], price=Decimal("100")),
)
C_TRAIN = (replace(C_ROWS[0], price=Decimal("99")), *C_ROWS[1:])
D_TRAIN = (
    replace(D_ROWS[0], price=Decimal("101")),
    D_ROWS[1],
    replace(D_ROWS[2], price=Decimal("101")),
)
TRAIN = (*A_TRAIN, *B_TRAIN, *C_TRAIN, *D_TRAIN)
ONE_THIRD = Decimal("0.3333333333333333333333333333333333")
TWO_THIRDS = Decimal("0.6666666666666666666666666666666667")


def fit(rows=E_ROWS, anchors=ANCHORS):
    return fit_development_knn(SERIES, "MONDAY_CLOSE", PLAN, anchors, (*TRAIN, *rows))[0]


def test_train_only_scaler_and_stable_exact_neighbors():
    fold = fit()
    assert fold.train_count == 4 and fold.abstention is None
    assert fold.validation_anchors == (E,)
    assert fold.preprocessing is not None
    assert fold.preprocessing.fit_at == E.cutoff
    assert fold.preprocessing.train_refs == tuple(
        row[0].ref for row in (A_TRAIN, B_TRAIN, C_TRAIN, D_TRAIN)
    )
    assert (fold.preprocessing.mean, fold.preprocessing.stddev, fold.preprocessing.scale) == (
        Decimal(100),
        Decimal(5),
        Decimal(5),
    )
    (prediction,) = fold.predictions
    assert (prediction.series_id, prediction.target, prediction.anchor) == (
        SERIES,
        "MONDAY_CLOSE",
        E,
    )
    assert prediction.feature == E_ROWS[0] and not hasattr(prediction, "label")
    assert (prediction.fit_at, prediction.validation_end) == (E.cutoff, H.cutoff)
    assert prediction.neighbor_refs == (C_TRAIN[0].ref, D_TRAIN[0].ref, A_TRAIN[0].ref)
    assert prediction.probability == TWO_THIRDS
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.rounding = ROUND_UP
        replay = fit_development_knn(
            SERIES, "MONDAY_CLOSE", PLAN, ANCHORS[::-1], (*TRAIN, *E_ROWS)[::-1]
        )
    assert replay == (fold,)

    nearer_b = replace(E_ROWS[0], price=Decimal("106"))
    moved = fit((nearer_b,))
    assert moved.preprocessing == fold.preprocessing
    assert moved.predictions[0].neighbor_refs == (B_TRAIN[0].ref, D_TRAIN[0].ref, C_TRAIN[0].ref)
    assert moved.predictions[0].probability == ONE_THIRD


def test_positive_difference_below_transform_precision_is_not_a_tie():
    precise = replace(E_ROWS[0], price=Decimal("100." + "0" * 38 + "1"))
    fold = fit((precise,))
    assert fold.predictions[0].neighbor_refs == (D_TRAIN[0].ref, C_TRAIN[0].ref, B_TRAIN[0].ref)
    assert fold.predictions[0].probability == ONE_THIRD


def test_validation_truth_and_final_holdout_are_not_fit_inputs():
    old = fit()
    contradictory_holdout = replace(H_ROWS[0], price=Decimal("900"), ref="holdout-conflict")
    changed_validation = replace(E_ROWS[2], price=Decimal("1"))
    assert old == fit(
        (*E_ROWS[:2], changed_validation, *H_ROWS, contradictory_holdout),
        (*ANCHORS, H, H),
    )
    assert old == fit(E_ROWS[:1])


@pytest.mark.parametrize(("delay", "train_count"), [(-MICRO, 3), (timedelta(), 2), (MICRO, 2)])
def test_strict_maturity_before_k_minimum(delay, train_count):
    plan = DevelopmentPlan(E.cutoff, (BaselineWindow(D.cutoff, E.cutoff),))
    delayed = replace(C_TRAIN[2], ingested_at=D.cutoff + delay)
    rows = (*A_TRAIN, *B_TRAIN, *C_TRAIN[:2], delayed, *D_TRAIN)
    (fold,) = fit_development_knn(SERIES, "MONDAY_CLOSE", plan, (A, B, C, D, E), rows)
    assert fold.train_count == train_count and fold.validation_anchors == (D,)
    if train_count == 3:
        assert fold.abstention is None and fold.predictions[0].probability == TWO_THIRDS
    else:
        assert fold.abstention == "insufficient_training_rows"
        assert fold.preprocessing is None and fold.predictions == ()


def test_reject_overlap_and_incompatible_validation_basis():
    window = PLAN.windows[0]
    with pytest.raises(ValueError, match="ordered and disjoint"):
        fit_development_knn(
            SERIES, "MONDAY_CLOSE", DevelopmentPlan(H.cutoff, (window, window)), (), ()
        )
    with pytest.raises(ValueError, match="validation price basis differs"):
        fit((replace(E_ROWS[0], generation="other-adjustment-generation"),))

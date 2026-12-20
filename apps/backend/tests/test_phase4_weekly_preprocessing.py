"""Synthetic training-only scaler boundaries; no training, provider or order work."""

from dataclasses import FrozenInstanceError, replace
from datetime import timedelta, timezone
from decimal import ROUND_UP, Decimal, localcontext

import pytest
from test_phase4_weekly_fold import A_ROWS, B_ROWS, C_ROWS, E_ROWS, MICRO, A, B, C, E
from test_phase4_weekly_research import SERIES

from autoaxe.domain.weekly_fold import ValidationWeek, build_weekly_fold
from autoaxe.domain.weekly_preprocessing import (
    PREPROCESSING_VERSION,
    fit_weekly_preprocessing,
    transform_weekly_validation,
)

END = E.cutoff + timedelta(days=1)
BASE = (*A_ROWS, replace(B_ROWS[0], price=Decimal("104")), *B_ROWS[1:])


def fold(rows=E_ROWS, train=BASE, anchors=(A, B, E)):
    return build_weekly_fold(SERIES, "MONDAY_CLOSE", anchors, (*train, *rows), E.cutoff, END)


def test_extreme_validation_feature_changes_transform_not_population_fit():
    original = fold()
    extreme = fold((replace(E_ROWS[0], price=Decimal("10000")), *E_ROWS[1:]))
    fitted = fit_weekly_preprocessing(original.train, E.cutoff)
    assert fitted == fit_weekly_preprocessing(extreme.train, E.cutoff)
    assert fitted.version == PREPROCESSING_VERSION
    assert fitted.train_refs == (A_ROWS[0].ref, B_ROWS[0].ref)
    assert (fitted.mean, fitted.stddev, fitted.scale) == (Decimal(102), Decimal(2), Decimal(2))
    assert transform_weekly_validation(fitted, original.validation)[0].scaled_close == Decimal(-1)
    assert transform_weekly_validation(fitted, extreme.validation)[0].scaled_close == Decimal(4949)
    with pytest.raises(FrozenInstanceError):
        fitted.mean = Decimal(999)


def test_held_out_label_mutation_never_enters_scaling():
    original = fold()
    changed = fold(
        (*E_ROWS[:2], replace(E_ROWS[2], price=Decimal("30"), ref="other-held-out-label"))
    )
    fitted = fit_weekly_preprocessing(original.train, E.cutoff)
    assert original == changed
    assert fitted == fit_weekly_preprocessing(changed.train, E.cutoff)
    assert transform_weekly_validation(fitted, original.validation) == transform_weekly_validation(
        fitted, changed.validation
    )


def test_constant_unit_scale_and_empty_fit_do_not_impute():
    sample = fold(train=(*A_ROWS, *B_ROWS))
    constant = fit_weekly_preprocessing(sample.train, E.cutoff)
    assert (constant.mean, constant.stddev, constant.scale, constant.abstention) == (
        Decimal(100),
        Decimal(0),
        Decimal(1),
        None,
    )
    assert transform_weekly_validation(constant, sample.validation)[0].scaled_close == Decimal(0)
    changed = replace(sample.validation[0], feature=replace(E_ROWS[0], price=Decimal(101)))
    assert transform_weekly_validation(constant, (changed,))[0].scaled_close == Decimal(1)

    precise_price = Decimal("123456789012345678901234567890123456789")
    precise_train = tuple(
        replace(week, feature=replace(week.feature, price=precise_price)) for week in sample.train
    )
    precise = fit_weekly_preprocessing(precise_train, E.cutoff)
    assert (precise.mean, precise.stddev, precise.scale) == (precise_price, Decimal(0), Decimal(1))
    equal = replace(sample.validation[0], feature=replace(E_ROWS[0], price=precise_price))
    assert transform_weekly_validation(precise, (equal,))[0].scaled_close == Decimal(0)

    empty = fit_weekly_preprocessing((), E.cutoff)
    assert (empty.train_refs, empty.mean, empty.stddev, empty.scale, empty.abstention) == (
        (),
        None,
        None,
        None,
        "no_training_rows",
    )
    assert transform_weekly_validation(empty, sample.validation)[0].scaled_close is None


def test_fixed_arithmetic_is_independent_of_ambient_decimal_and_clock_offset():
    sample = fold(train=(*BASE, *C_ROWS), anchors=(A, B, C, E))
    normal = fit_weekly_preprocessing(sample.train, E.cutoff)
    compare = transform_weekly_validation(normal, sample.validation)
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.rounding = ROUND_UP
        offset = timezone(timedelta(hours=-4))
        alternate = fit_weekly_preprocessing(sample.train[::-1], E.cutoff.astimezone(offset))
        assert alternate == normal
        assert transform_weekly_validation(alternate, sample.validation) == compare
    assert normal.stddev is not None and normal.stddev > 0


def test_scope_and_temporal_guard_reject_invalid_reuse():
    sample = fold()
    fitted = fit_weekly_preprocessing(sample.train, E.cutoff)
    first, second = sample.train
    with pytest.raises(ValueError, match="known before fitting"):
        late_label = replace(first, label=replace(first.label, known_at=E.cutoff))
        fit_weekly_preprocessing((late_label,), E.cutoff)
    with pytest.raises(ValueError, match="duplicate training week"):
        fit_weekly_preprocessing((first, first), E.cutoff)
    with pytest.raises(ValueError, match="mixed training price basis"):
        wrong = replace(second, feature=replace(second.feature, generation="other-generation"))
        fit_weekly_preprocessing((first, wrong), E.cutoff)
    with pytest.raises(ValueError, match="timezone-aware"):
        fit_weekly_preprocessing(sample.train, E.cutoff.replace(tzinfo=None))
    with pytest.raises(ValueError, match="must not precede fitting"):
        transform_weekly_validation(fitted, (ValidationWeek(first.anchor, first.feature),))
    with pytest.raises(ValueError, match="requires a frozen Friday feature"):
        late = replace(E_ROWS[0], ingested_at=E.cutoff + MICRO)
        transform_weekly_validation(fitted, (ValidationWeek(E, late),))
    with pytest.raises(ValueError, match="price basis differs"):
        wrong_basis = replace(E_ROWS[0], currency="other-currency")
        transform_weekly_validation(fitted, (ValidationWeek(E, wrong_basis),))
    with pytest.raises(ValueError, match="unsupported weekly preprocessing version"):
        transform_weekly_validation(replace(fitted, version="wrong"), sample.validation)


@pytest.mark.parametrize(
    "invalid_fields",
    [
        {"mean": Decimal("NaN")},
        {"mean": None},
        {"stddev": Decimal("Infinity")},
        {"stddev": Decimal("-1")},
        {"scale": Decimal(0)},
        {"scale": Decimal("-2")},
        {"scale": Decimal("3")},
        {"scale": None},
        {"basis": None},
        {"train_refs": ()},
        {"abstention": "no_training_rows"},
    ],
)
def test_invalid_fit_snapshot_cannot_transform(invalid_fields):
    sample = fold()
    fitted = fit_weekly_preprocessing(sample.train, E.cutoff)
    with pytest.raises(ValueError, match="invalid weekly preprocessing fit"):
        transform_weekly_validation(replace(fitted, **invalid_fields), sample.validation)


def test_empty_fit_keeps_no_basis_or_stats():
    sample = fold()
    empty = fit_weekly_preprocessing((), E.cutoff)
    bad = replace(empty, mean=Decimal(1), scale=Decimal(1))
    with pytest.raises(ValueError, match="invalid weekly preprocessing fit"):
        transform_weekly_validation(bad, sample.validation)

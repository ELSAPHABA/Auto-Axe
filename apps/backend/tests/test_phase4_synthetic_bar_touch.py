"""Independent first-touch evidence for a supplied complete synthetic OHLC bar."""

from collections import Counter, defaultdict
from decimal import ROUND_DOWN, Decimal, Inexact, InvalidOperation, localcontext
from itertools import combinations, product

import pytest

from autoaxe.domain.synthetic_bar_touch import classify_synthetic_bar_touch

D = Decimal
LOWER, UPPER, AMBIGUOUS, NONE = "LOWER_FIRST", "UPPER_FIRST", "AMBIGUOUS", "NO_TOUCH"
FIELDS = ("open", "high", "low", "close", "lower", "upper")


def _inputs(
    opening: str | int = 5,
    high: str | int = 8,
    low: str | int = 3,
    close: str | int = 6,
    lower: str | int = 4,
    upper: str | int = 7,
) -> dict[str, Decimal]:
    return dict(zip(FIELDS, map(D, (opening, high, low, close, lower, upper)), strict=True))


def _ohlc(path: tuple[int, ...]) -> tuple[int, int, int, int]:
    return path[0], max(path), min(path), path[-1]


def _first_contact(path: tuple[int, ...], lower: int, upper: int) -> str:
    # Actual first observation reaching either zone, without OHLC inference.
    for value in path:
        if value <= lower:
            return LOWER
        if value >= upper:
            return UPPER
    return NONE


@pytest.mark.parametrize(
    ("bar_levels", "expected"),
    [
        ((5, 8, 3, 6, 3, 8), AMBIGUOUS),
        ((3, 8, 3, 6, 3, 8), LOWER),
        ((2, 8, 2, 6, 3, 8), LOWER),
        ((8, 8, 3, 6, 3, 8), UPPER),
        ((9, 9, 3, 6, 3, 8), UPPER),
        ((5, 6, 3, 3, 3, 8), LOWER),
        ((5, 8, 4, 8, 3, 8), UPPER),
        ((5, 7, 4, 6, 3, 8), NONE),
        ((5, 5, 5, 5, 3, 8), NONE),
        ((5, 5, 5, 5, 5, 8), LOWER),
        ((5, 5, 5, 5, 3, 5), UPPER),
    ],
    ids=(
        "dual-exact-extrema",
        "open-equals-lower",
        "open-beyond-lower",
        "open-equals-upper",
        "open-beyond-upper",
        "lower-only-equal-low-close",
        "upper-only-equal-high-close",
        "inside-without-touch",
        "flat-inside",
        "flat-lower",
        "flat-upper",
    ),
)
def test_inclusive_extrema_and_known_opening_observation(bar_levels, expected):
    result = classify_synthetic_bar_touch(**_inputs(*bar_levels))
    assert type(result) is str and result == expected


@pytest.mark.parametrize("closing", (4, 6, 8), ids=("at-lower", "inside", "at-upper"))
def test_identical_ohlc_with_distinct_first_touches_never_chooses_a_path(closing: int):
    lower_then_upper = (7, 3, 9, closing)
    upper_then_lower = (7, 9, 3, closing)
    assert _ohlc(lower_then_upper) == _ohlc(upper_then_lower)
    assert _first_contact(lower_then_upper, 4, 8) == LOWER
    assert _first_contact(upper_then_lower, 4, 8) == UPPER
    # A closer upper level and a close at either level still do not identify
    # which was reached first. The returned scalar is evidence, not a fill.
    assert classify_synthetic_bar_touch(**_inputs(*_ohlc(lower_then_upper), 4, 8)) == AMBIGUOUS


def test_enumerated_paths_by_ohlc_require_the_conservative_answer_for_every_level_pair():
    paths_by_bar: dict[tuple[int, int, int, int], list[tuple[int, ...]]] = defaultdict(list)
    for length in range(2, 6):
        for path in product(range(2, 7), repeat=length):
            paths_by_bar[_ohlc(path)].append(path)
    # Every valid OHLC tuple for these five price values is present. Length
    # four already permits either valid extremum ordering; more paths check
    # repeats and a closing observation on either extremum.
    assert len(paths_by_bar) == 105
    assert sum(map(len, paths_by_bar.values())) == 3900
    checked: Counter[str] = Counter()
    for bar, paths in paths_by_bar.items():
        for lower, upper in combinations(range(1, 8), 2):
            answers = {_first_contact(p, lower, upper) for p in paths}
            if len(answers) == 1:
                (expected,) = answers
            else:
                assert answers == {LOWER, UPPER}, (bar, lower, upper, answers)
                expected = AMBIGUOUS
            assert classify_synthetic_bar_touch(**_inputs(*bar, lower, upper)) == expected, (
                bar,
                lower,
                upper,
                answers,
            )
            checked[expected] += 1
    assert set(checked) == {LOWER, UPPER, AMBIGUOUS, NONE}
    assert checked.total() == 2205


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize(
    "invalid",
    (D(0), D("-1"), D("NaN"), D("sNaN"), D("Infinity"), D("-Infinity"), "5", 5, 5.0, True),
    ids=("zero", "negative", "qnan", "snan", "posinf", "neginf", "text", "int", "float", "bool"),
)
def test_every_price_and_level_requires_a_positive_finite_decimal(field, invalid):
    params = _inputs()
    params[field] = invalid
    with pytest.raises(ValueError):
        classify_synthetic_bar_touch(**params)


@pytest.mark.parametrize(
    "changed",
    [
        {"open": D(2)},
        {"open": D(9)},
        {"close": D(2)},
        {"close": D(9)},
        {"low": D(9)},
        {"high": D(2)},
        {"lower": D(7)},
        {"lower": D(9)},
    ],
    ids=(
        "open-below-low",
        "open-above-high",
        "close-below-low",
        "close-above-high",
        "inverted-low",
        "inverted-high",
        "equal-levels",
        "reversed-levels",
    ),
)
def test_bad_ohlc_or_unordered_levels_are_not_repaired_even_after_a_decisive_open(changed):
    # Starting valid open=5 < lower=6 otherwise provides a decisive first
    # observation. Invalid close/other fields must not be skipped.
    data = _inputs(lower=6)
    with pytest.raises(ValueError):
        classify_synthetic_bar_touch(**(data | changed))


def test_exact_supported_extreme_magnitudes_and_representation_guard():
    data = _inputs("1", "1E+128", "1E-128", "1", "1E-128", "1E+128")
    assert classify_synthetic_bar_touch(**data) == AMBIGUOUS
    assert classify_synthetic_bar_touch(**_inputs(5, "7" * 128, 3, 6, 5, "7" * 128)) == LOWER
    # S18's common boundary also limits the supplied Decimal spelling.
    too_wide = D("1" + "0" * 128)
    assert too_wide == data["upper"] and len(str(too_wide)) == 129
    for field, invalid in (
        ("upper", too_wide),
        ("upper", D("1E+129")),
        ("lower", D("1E-129")),
    ):
        with pytest.raises(ValueError):
            classify_synthetic_bar_touch(**(data | {field: invalid}))


def test_exact_fractional_boundaries_are_independent_of_callers_decimal_context():
    stem = "1." + "0" * 49
    low, middle, high = stem + "1", stem + "2", stem + "3"
    with localcontext() as caller:
        caller.prec, caller.rounding, caller.Emin, caller.Emax = 2, ROUND_DOWN, -3, 3
        caller.traps[Inexact] = caller.traps[InvalidOperation] = True
        caller.flags[Inexact] = True
        state = (dict(caller.flags), dict(caller.traps))
        assert classify_synthetic_bar_touch(**_inputs(middle, high, low, middle, low, high)) == (
            AMBIGUOUS
        )
        assert classify_synthetic_bar_touch(**_inputs(low, high, low, middle, low, high)) == LOWER
        assert classify_synthetic_bar_touch(**_inputs(high, high, low, middle, low, high)) == UPPER
        with pytest.raises(ValueError):
            classify_synthetic_bar_touch(**(_inputs() | {"close": D("sNaN")}))
        assert (caller.prec, caller.rounding, caller.Emin, caller.Emax) == (2, ROUND_DOWN, -3, 3)
        assert (dict(caller.flags), dict(caller.traps)) == state


def test_decimal_subclass_metadata_does_not_change_value_or_create_order_output():
    class FixtureAmount(Decimal):
        def __str__(self) -> str:
            return "caller-specific rendering"

    result = classify_synthetic_bar_touch(
        **{field: FixtureAmount(value) for field, value in _inputs().items()}
    )
    assert type(result) is str and result == AMBIGUOUS

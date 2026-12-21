"""Independent fixtures for first observed touch when a complete tape matches OHLC."""

from collections import defaultdict
from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal, Inexact, InvalidOperation, localcontext
from itertools import combinations, product

import pytest

from autoaxe.domain.synthetic_bar_observed_path import (
    MAX_BAR_OBSERVATIONS,
    SyntheticBarPathObservation,
    SyntheticBarPathResult,
    classify_synthetic_bar_observed_path,
)

START = datetime(2026, 11, 27, 15, tzinfo=UTC)
END = START + timedelta(minutes=3)
US = timedelta(microseconds=1)
LOCAL = timezone(timedelta(hours=5, minutes=45))
D = Decimal
BASE = (100, 120, 80, 105)
LOWER, UPPER, AMBIGUOUS, NONE = "LOWER_FIRST", "UPPER_FIRST", "AMBIGUOUS", "NO_TOUCH"


def _observations(
    prices: tuple[str | int, ...], cuts: tuple[datetime, ...] | None = None
) -> tuple[SyntheticBarPathObservation, ...]:
    times = cuts if cuts is not None else tuple(START + i * US for i in range(len(prices)))
    return tuple(
        SyntheticBarPathObservation(at, D(value))
        for at, value in zip(
            times,
            prices,
            strict=True,
        )
    )


def _run(
    observations,
    *,
    complete: bool = True,
    bar=BASE,
    **overrides,
) -> SyntheticBarPathResult:
    opening, high, low, close = map(D, bar)
    request = dict(
        start_at=START,
        end_at=END,
        open=opening,
        high=high,
        low=low,
        close=close,
        lower=D(80),
        upper=D(120),
        observations=observations,
        complete=complete,
    )
    return classify_synthetic_bar_observed_path(**(request | overrides))


def _ohlc(path: tuple[int, ...]) -> tuple[int, int, int, int]:
    return path[0], max(path), min(path), path[-1]


def _shape(result: SyntheticBarPathResult):
    return result.status, result.observation_index


def _first(path: tuple[int, ...], lower: int, upper: int) -> tuple[str, int | None]:
    for index, point in enumerate(path):
        if point <= lower:
            return LOWER, index
        if point >= upper:
            return UPPER, index
    return NONE, None


def test_complete_opposite_order_witnesses_with_identical_ohlc_resolve_observed_side_only():
    down_first = (100, 101, 80, 120, 105)
    up_first = (100, 120, 80, 101, 105)
    assert _ohlc(down_first) == _ohlc(up_first) == BASE
    first, second = _run(_observations(down_first)), _run(_observations(up_first))
    assert _shape(first) == (LOWER, 2)
    assert _shape(second) == (UPPER, 1)
    assert tuple(field.name for field in fields(first)) == ("status", "observation_index")
    with pytest.raises(FrozenInstanceError):
        first.observation_index = 0
    # When there are two contacts of the same side, the index is the earliest
    # eligible observation, not the smallest price or last agreeing point.
    assert _shape(_run(_observations((100, 80, 80, 120, 105)))) == (LOWER, 1)


@pytest.mark.parametrize("keep", (0, 2, 3, 5), ids=("empty", "pre-touch", "touched", "all-points"))
def test_partial_evidence_cannot_upgrade_coarse_ambiguity_even_if_prefix_has_a_touch(keep):
    down_first = _observations((100, 101, 80, 120, 105))
    up_first = _observations((100, 120, 80, 101, 105))
    assert _shape(_run(down_first[:keep], complete=False)) == (AMBIGUOUS, None)
    assert _shape(_run(up_first[:keep], complete=False)) == (AMBIGUOUS, None)


def test_partial_can_only_retain_bar_only_answer_without_an_observed_index():
    already_known = (80, 123, 80, 104)
    # This partial slice does not itself contain the opening observation.
    assert _shape(_run(_observations((121,)), complete=False, bar=already_known)) == (LOWER, None)
    no_contact = (100, 118, 82, 104)
    assert _shape(_run((), complete=False, bar=no_contact)) == (NONE, None)
    assert _shape(_run(_observations((100, 118, 82, 104)), bar=no_contact)) == (NONE, None)


def test_window_is_left_inclusive_right_exclusive_and_utc_aliases_preserve_order():
    values = (100, 120, 80, 105)
    end_inside = END - US
    exact_left = _observations(values, (START, START + US, START + 2 * US, end_inside))
    no_exact_endpoint = _observations(
        values, (START + US, START + 2 * US, START + 3 * US, end_inside)
    )
    assert _shape(_run(exact_left)) == (UPPER, 1)
    assert _run(exact_left) == _run(no_exact_endpoint)
    aliases = tuple(replace(p, at=p.at.astimezone(LOCAL)) for p in no_exact_endpoint)
    assert _run(aliases, start_at=START.astimezone(LOCAL), end_at=END.astimezone(LOCAL)) == _run(
        exact_left
    )
    with pytest.raises(ValueError):
        _run((*exact_left[:-1], replace(exact_left[-1], at=END)))


def test_single_observation_complete_only_works_for_matching_flat_bar_and_can_touch_at_index_zero():
    point = _observations((80,), (START + US,))
    assert _shape(_run(point, bar=(80, 80, 80, 80))) == (LOWER, 0)
    assert _shape(_run(_observations((120,)), bar=(120, 120, 120, 120))) == (UPPER, 0)
    assert _shape(_run(_observations((100,)), bar=(100, 100, 100, 100))) == (NONE, None)
    with pytest.raises(ValueError):
        _run(point)
    with pytest.raises(ValueError):
        _run((), bar=(100, 100, 100, 100))


@pytest.mark.parametrize(
    "prices",
    [
        (101, 80, 120, 105),
        (100, 80, 120, 104),
        (100, 81, 120, 105),
        (100, 80, 119, 105),
        (100, 80, 121, 105),
        (100, 79, 120, 105),
    ],
    ids=(
        "open-mismatch",
        "close-mismatch",
        "missing-low",
        "missing-high",
        "above-high-after-touch",
        "below-low",
    ),
)
def test_complete_path_requires_exact_open_close_minimum_and_maximum(prices):
    with pytest.raises(ValueError):
        _run(_observations(prices))


_GOOD = _observations((100, 80, 120, 105))


@pytest.mark.parametrize("complete", [True, False], ids=("complete", "partial"))
@pytest.mark.parametrize(
    "bad_last",
    [
        replace(_GOOD[-1], at=START - US),
        replace(_GOOD[-1], at=END),
        replace(_GOOD[-1], at=END + US),
        replace(_GOOD[-1], at=_GOOD[-2].at.astimezone(LOCAL)),
        replace(_GOOD[-1], at=_GOOD[1].at + US // 2),
        replace(_GOOD[-1], at=_GOOD[-1].at.replace(tzinfo=None)),
        replace(_GOOD[-1], at="2026-11-27T15:00:00Z"),
        replace(_GOOD[-1], price=D("sNaN")),
        replace(_GOOD[-1], price=D("Infinity")),
        replace(_GOOD[-1], price=D(0)),
        replace(_GOOD[-1], price=D(-1)),
        replace(_GOOD[-1], price="105"),
        replace(_GOOD[-1], price=D(79)),
        replace(_GOOD[-1], price=D(121)),
        object(),
    ],
    ids=(
        "before-window",
        "exact-end",
        "beyond-end",
        "duplicate-offset",
        "retrograde",
        "naive",
        "text-time",
        "snan",
        "infinity",
        "zero",
        "negative",
        "text-price",
        "below-low",
        "above-high",
        "wrong-row-type",
    ),
)
def test_entire_supplied_tape_is_validated_after_first_touch_even_for_partial(bad_last, complete):
    with pytest.raises(ValueError):
        _run((*_GOOD[:-1], bad_last), complete=complete)


@pytest.mark.parametrize(
    "bad_request",
    [
        {"start_at": START.replace(tzinfo=None)},
        {"end_at": START},
        {"end_at": START - US},
        {"end_at": END.replace(tzinfo=None)},
        {"lower": D(120)},
        {"lower": D(-1)},
        {"upper": D("NaN")},
        {"open": D(121)},
        {"close": D(79)},
        {"complete": 0},
        {"complete": 1},
        {"complete": "false"},
        {"complete": None},
    ],
)
def test_invalid_summary_window_levels_and_explicit_completeness_fail_even_without_observations(
    bad_request,
):
    request = dict(complete=False)
    with pytest.raises(ValueError):
        _run((), **(request | bad_request))


def test_raw_observation_cap_and_ordered_sequence():
    assert MAX_BAR_OBSERVATIONS == 1024
    points = _observations((100,) * (MAX_BAR_OBSERVATIONS + 1))
    flat = (100, 100, 100, 100)
    assert _shape(_run(points[:-1], bar=flat)) == (NONE, None)
    assert _shape(_run(list(points[:-1]), complete=False, bar=flat)) == (NONE, None)
    for complete in (True, False):
        with pytest.raises(ValueError):
            _run(points, complete=complete, bar=flat)
    with pytest.raises(ValueError):
        _run(point for point in _GOOD)


def test_price_bounds_and_exact_comparison_are_context_independent():
    extreme = ("1", "1E+128", "1E-128", "1")
    points = _observations(("1", "1E-128", "1E+128", "1"))
    wide_alias = D("1" + "0" * 128)
    assert wide_alias == points[2].price
    stem = "1." + "0" * 49
    low, middle, high = stem + "1", stem + "2", stem + "3"
    with localcontext() as caller:
        caller.prec, caller.rounding, caller.Emin, caller.Emax = 2, ROUND_DOWN, -3, 3
        caller.traps[Inexact] = caller.traps[InvalidOperation] = True
        caller.flags[Inexact] = True
        state = (dict(caller.flags), dict(caller.traps))
        assert _shape(_run(points, bar=extreme, lower=D("1E-128"), upper=D("1E+128"))) == (
            LOWER,
            1,
        )
        with pytest.raises(ValueError):
            _run(
                (*points[:2], replace(points[2], price=wide_alias), points[3]),
                complete=False,
                bar=extreme,
                lower=D("1E-128"),
                upper=D("1E+128"),
            )
        assert _shape(
            _run(
                _observations((middle, high, low, middle)),
                bar=(middle, high, low, middle),
                lower=D(low),
                upper=D(high),
            )
        ) == (UPPER, 1)
        assert (caller.prec, caller.rounding, caller.Emin, caller.Emax) == (2, ROUND_DOWN, -3, 3)
        assert (dict(caller.flags), dict(caller.traps)) == state


def test_exhaustive_small_timed_paths_and_independent_first_observation_oracle():
    groups: dict[tuple[int, int, int, int], list[tuple[int, ...]]] = defaultdict(list)
    for length in range(1, 5):
        for prices in product(range(2, 6), repeat=length):
            groups[_ohlc(prices)].append(prices)
    assert len(groups) == 50 and sum(map(len, groups.values())) == 340
    tested = 0
    for bar, paths in groups.items():
        for lower, upper in combinations(range(1, 7), 2):
            possible = {_first(p, lower, upper)[0] for p in paths}
            if len(possible) == 1:
                (coarse,) = possible
            else:
                assert possible == {LOWER, UPPER}
                coarse = AMBIGUOUS
            for prices in paths:
                timed = _observations(prices)
                assert _shape(_run(timed, bar=bar, lower=D(lower), upper=D(upper))) == _first(
                    prices, lower, upper
                )
                assert _shape(
                    _run(timed, complete=False, bar=bar, lower=D(lower), upper=D(upper))
                ) == (coarse, None)
                tested += 1
    assert tested == 5100

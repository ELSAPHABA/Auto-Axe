"""Compose only the observable chronological prefix of two supplied synthetic bars."""

from collections.abc import Sequence
from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from autoaxe.domain.synthetic_adjacent_bar_touch import (
    SyntheticBarWindow,
    classify_synthetic_adjacent_bar_touch,
)
from autoaxe.domain.synthetic_bar_admission import MAX_BAR_REVISIONS, SyntheticBarRevision
from autoaxe.domain.synthetic_bar_observed_path import SyntheticBarPathObservation
from autoaxe.domain.synthetic_bar_path_at_cut import SyntheticBarPathReceipt

A = datetime(2026, 11, 27, 16, tzinfo=UTC)
B = A + timedelta(minutes=2)
C = B + timedelta(minutes=3)
CUT = C + timedelta(seconds=1)
US = timedelta(microseconds=1)
LOCAL = timezone(timedelta(hours=5, minutes=45))
SOURCE, SERIES = "designated-fixture", "fixture-series"
LOWER, UPPER = D(90), D(110)
CLEAR = (100, 109, 91, 100)
DUAL = (100, 110, 90, 100)
DOWN = (100, 103, 90, 110, 100)
UP = (100, 110, 90, 103, 100)
UP_ONLY = (100, 110, 95, 100)


def _bar(start=A, end=B, ohlc=CLEAR, revision=1, **changes):
    opening, high, low, close = map(D, ohlc)
    bar = SyntheticBarRevision(
        SOURCE, SERIES, start, end, revision, "FINAL", end, end, opening, high, low, close
    )
    return replace(bar, **changes)


def _path(start=A, end=B, prices=DOWN, revision=1, **changes):
    samples = tuple(SyntheticBarPathObservation(start + i * US, D(p)) for i, p in enumerate(prices))
    return replace(
        SyntheticBarPathReceipt(SOURCE, SERIES, start, end, revision, end, end, samples, True),
        **changes,
    )


def _first(*tape, path=None):
    return SyntheticBarWindow(A, B, tape, path)


def _second(*tape, path=None):
    return SyntheticBarWindow(B, C, tape, path)


def _run(first, second, cutoff=CUT, **changes):
    request = dict(source_id=SOURCE, series_id=SERIES, cutoff=cutoff, lower=LOWER, upper=UPPER)
    return classify_synthetic_adjacent_bar_touch(first=first, second=second, **(request | changes))


def _shape(result):
    return (
        result.status,
        result.window_index,
        tuple(
            (r.status, r.revision, r.touch, r.observation_index, r.path_used)
            for r in result.evidence
        ),
    )


def _known(touch, revision=1, index=None, path=False):
    return ("ADMITTED", revision, touch, index, path)


MISSING = ("NO_ELIGIBLE_REVISION", None, None, None, False)


@pytest.mark.parametrize(
    ("earlier", "status", "evidence"),
    [
        (_first(), "UNAVAILABLE", MISSING),
        (_first(_bar(available_at=CUT + US)), "UNAVAILABLE", MISSING),
        (_first(_bar(ingested_at=CUT + US)), "UNAVAILABLE", MISSING),
        (
            _first(_bar(), _bar(revision=2, status="PROVISIONAL")),
            "UNAVAILABLE",
            ("PROVISIONAL", 2, None, None, False),
        ),
        (
            _first(_bar(), _bar(revision=2, status="INVALIDATED")),
            "UNAVAILABLE",
            ("INVALIDATED", 2, None, None, False),
        ),
        (_first(_bar(ohlc=DUAL)), "AMBIGUOUS", _known("AMBIGUOUS")),
        (_first(_bar(ohlc=UP_ONLY)), "UPPER_FIRST", _known("UPPER_FIRST")),
        (
            _first(_bar(ohlc=DUAL), path=_path()),
            "LOWER_FIRST",
            _known("LOWER_FIRST", index=2, path=True),
        ),
    ],
    ids=(
        "missing",
        "not-public",
        "not-ingested",
        "provisional",
        "invalidated",
        "dual",
        "up",
        "down",
    ),
)
def test_later_direction_ambiguity_or_absence_cannot_replace_earlier_result(
    earlier, status, evidence
):
    for later in (
        _second(_bar(B, C, DUAL), path=_path(B, C, UP)),
        _second(_bar(B, C, DUAL), path=_path(B, C, DOWN)),
        _second(_bar(B, C, DUAL)),
        _second(),
    ):
        assert _shape(_run(earlier, later)) == (status, 0, (evidence,))


@pytest.mark.parametrize(
    ("later", "status", "index", "evidence"),
    [
        (_second(), "UNAVAILABLE", 1, MISSING),
        (
            _second(_bar(B, C), _bar(B, C, revision=3, status="INVALIDATED")),
            "UNAVAILABLE",
            1,
            ("INVALIDATED", 3, None, None, False),
        ),
        (_second(_bar(B, C, DUAL)), "AMBIGUOUS", 1, _known("AMBIGUOUS")),
        (_second(_bar(B, C, UP_ONLY)), "UPPER_FIRST", 1, _known("UPPER_FIRST")),
        (
            _second(_bar(B, C, DUAL), path=_path(B, C, DOWN)),
            "LOWER_FIRST",
            1,
            _known("LOWER_FIRST", index=2, path=True),
        ),
        (_second(_bar(B, C)), "NO_TOUCH", None, _known("NO_TOUCH")),
        (
            _second(_bar(B, C), path=_path(B, C, (100, 91, 109, 100))),
            "NO_TOUCH",
            None,
            _known("NO_TOUCH", path=True),
        ),
    ],
    ids=("missing", "invalidated", "dual", "upper", "lower-path", "clear", "clear-path"),
)
def test_only_confirmed_clear_advances_and_keeps_separate_window_local_evidence(
    later, status, index, evidence
):
    without_path = _first(_bar())
    with_path = _first(_bar(), path=_path(prices=(100, 109, 91, 100)))
    for earlier, used in ((without_path, False), (with_path, True)):
        assert _shape(_run(earlier, later)) == (
            status,
            index,
            (_known("NO_TOUCH", path=used), evidence),
        )


class _Unreadable(Sequence):
    def __len__(self):
        pytest.fail("later evidence length was inspected")

    def __getitem__(self, index):
        pytest.fail("later evidence was read")

    def __iter__(self):
        pytest.fail("later evidence was traversed")


def test_only_the_consumed_prefix_is_read_and_visible_contradiction_is_not_swallowed():
    poison = SyntheticBarWindow(B, C, _Unreadable(), _path(B, C, observations=_Unreadable()))
    corrupt = _second(_bar(B, C, DUAL), path=_path(B, C, (100, 110, 100)))
    cases = (
        (_first(), "UNAVAILABLE"),
        (_first(_bar(ohlc=DUAL)), "AMBIGUOUS"),
        (_first(_bar(ohlc=DUAL), path=_path()), "LOWER_FIRST"),
    )
    for first, expected in cases:
        assert _run(first, poison).status == _run(first, corrupt).status == expected
    with pytest.raises(ValueError):
        _run(_first(_bar()), corrupt)


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_latest_earlier_revision_retracts_later_direction_only_at_exact_common_cut(clock):
    later = _second(_bar(B, C, DUAL), path=_path(B, C, UP))
    old = _bar()
    v2 = _bar(revision=2, status="INVALIDATED", **{clock: CUT})
    for rows in ((v2, old), (old, v2)):
        assert _shape(_run(_first(*rows), later, CUT - US)) == (
            "UPPER_FIRST",
            1,
            (_known("NO_TOUCH"), _known("UPPER_FIRST", index=1, path=True)),
        )
        assert _shape(_run(_first(*rows), later, CUT)) == (
            "UNAVAILABLE",
            0,
            (("INVALIDATED", 2, None, None, False),),
        )


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_delayed_exact_revision_path_can_resolve_earlier_ambiguity_but_not_by_substitution(clock):
    first_rows = (_bar(ohlc=DUAL), _bar(ohlc=DUAL, revision=2))
    later = _second(_bar(B, C, UP_ONLY))
    exact = _path(revision=2, **{clock: CUT})
    assert _shape(_run(_first(*first_rows, path=exact), later, CUT - US)) == (
        "AMBIGUOUS",
        0,
        (_known("AMBIGUOUS", revision=2),),
    )
    for wrong in (
        replace(exact, revision=1),
        replace(exact, complete=False),
        replace(exact, source_id="compatible"),
        replace(exact, series_id="other"),
        _path(B, C, revision=2),
    ):
        assert _shape(_run(_first(*first_rows, path=wrong), later)) == (
            "AMBIGUOUS",
            0,
            (_known("AMBIGUOUS", revision=2),),
        )
    assert _shape(_run(_first(*first_rows, path=exact), later)) == (
        "LOWER_FIRST",
        0,
        (_known("LOWER_FIRST", revision=2, index=2, path=True),),
    )


def test_one_pin_and_window_key_for_both_tapes_no_neighbor_or_compatible_fallback():
    cross = _bar(B, C, UP_ONLY, revision=4)
    foreign = _bar(ohlc=DUAL, revision=3, source_id="compatible")
    other_series = _bar(ohlc=DUAL, revision=2, series_id="other")
    mixed = (cross, foreign, other_series)
    incomplete = _run(_first(*mixed), _second(*mixed))
    assert _shape(incomplete) == ("UNAVAILABLE", 0, (MISSING,))
    for rows in (mixed + (_bar(),), (_bar(),) + mixed[::-1]):
        assert _shape(_run(_first(*rows), _second(*rows))) == (
            "UPPER_FIRST",
            1,
            (_known("NO_TOUCH"), _known("UPPER_FIRST", revision=4)),
        )
    assert _shape(_run(_first(_bar()), _second(replace(cross, source_id="compatible")))) == (
        "UNAVAILABLE",
        1,
        (_known("NO_TOUCH"), MISSING),
    )


def test_exact_bar_end_gate_is_applied_to_each_window_separately():
    first = _first(_bar(available_at=A, ingested_at=A))
    later = _second(_bar(B, C, UP_ONLY, available_at=B, ingested_at=B))
    assert _shape(_run(first, later, B - US)) == ("UNAVAILABLE", 0, (MISSING,))
    for cut in (B, C - US):
        assert _shape(_run(first, later, cut)) == ("UNAVAILABLE", 1, (_known("NO_TOUCH"), MISSING))
    assert _shape(_run(first, later, C)) == (
        "UPPER_FIRST",
        1,
        (_known("NO_TOUCH"), _known("UPPER_FIRST")),
    )


@pytest.mark.parametrize(
    ("t0", "t1", "u0", "u1"),
    [
        (A, B, B + US, C),
        (A, B, B - US, C),
        (B, C, A, B),
        (A, A, A, C),
        (A, B, B, B),
        (A, B, B, C.replace(tzinfo=None)),
        (A, B, B.replace(tzinfo=LOCAL), C),
    ],
    ids=("gap", "overlap", "reversed", "empty-first", "empty-second", "naive", "wall-time-only"),
)
def test_geometry_checked_even_if_earlier_window_would_settle_the_outcome(t0, t1, u0, u1):
    first = SyntheticBarWindow(t0, t1, (_bar(ohlc=UP_ONLY),))
    second = SyntheticBarWindow(u0, u1, _Unreadable())
    with pytest.raises(ValueError):
        _run(first, second)


def test_equivalent_utc_boundary_accepts_different_offsets_and_same_supplied_thresholds():
    earlier, later = _first(_bar()), _second(_bar(B, C, UP_ONLY))
    alias = replace(later, start_at=B.astimezone(LOCAL), end_at=C.astimezone(LOCAL))
    expected = _run(earlier, later)
    assert _run(earlier, alias, CUT.astimezone(LOCAL)) == expected
    assert (expected.status, expected.window_index) == ("UPPER_FIRST", 1)
    # Neither of these two bars reaches the changed thresholds.
    assert (_run(earlier, alias, lower=D(85), upper=D(112))).status == "NO_TOUCH"


def test_each_consumed_tape_respects_its_own_raw_revision_cap():
    first = SyntheticBarWindow(A, B, (_bar(),) * MAX_BAR_REVISIONS)
    later = SyntheticBarWindow(B, C, (_bar(B, C, UP_ONLY),) * MAX_BAR_REVISIONS)
    assert _run(first, later).window_index == 1
    with pytest.raises(ValueError):
        _run(replace(first, revisions=(*first.revisions, _bar())), later)
    with pytest.raises(ValueError):
        _run(first, replace(later, revisions=(*later.revisions, _bar(B, C, UP_ONLY))))


def test_opening_gap_has_no_inferred_crossing_or_fill_and_returns_only_frozen_evidence(monkeypatch):
    # First bar is clear. Second starts already above the boundary; its later low
    # cannot establish a continuous price crossing or an executable boundary price.
    first = _first(_bar())
    later = _second(_bar(B, C, (117, 117, 90, 98)), path=_path(B, C, (117, 90, 98)))

    def no_effect(*args, **kwargs):
        pytest.fail("unexpected external I/O in supplied-fixture classification")

    with monkeypatch.context() as guard:
        for target in ("builtins.open", "socket.socket", "subprocess.Popen"):
            guard.setattr(target, no_effect)
        result = _run(first, later)
    assert _shape(result) == (
        "UPPER_FIRST",
        1,
        (_known("NO_TOUCH"), _known("UPPER_FIRST", index=0, path=True)),
    )
    assert tuple(f.name for f in fields(result)) == ("status", "window_index", "evidence")
    assert type(result.evidence) is tuple
    assert tuple(f.name for f in fields(result.evidence[1])) == (
        "status",
        "revision",
        "touch",
        "observation_index",
        "path_used",
    )
    with pytest.raises(FrozenInstanceError):
        result.window_index = 0

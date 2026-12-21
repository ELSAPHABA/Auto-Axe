"""Bind one independently known complete fixture path to the selected final revision."""

from collections.abc import Iterator, Sequence
from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import overload

import pytest

from autoaxe.domain import synthetic_bar_path_at_cut as composition
from autoaxe.domain.synthetic_bar_admission import (
    SyntheticBarRevision,
    classify_synthetic_bar_at_cut,
)
from autoaxe.domain.synthetic_bar_observed_path import (
    MAX_BAR_OBSERVATIONS,
    SyntheticBarPathObservation,
    classify_synthetic_bar_observed_path,
)
from autoaxe.domain.synthetic_bar_path_at_cut import (
    SyntheticBarPathAtCutResult,
    SyntheticBarPathReceipt,
    classify_synthetic_bar_path_at_cut,
)

START = datetime(2026, 11, 27, 15, tzinfo=UTC)
END = START + timedelta(minutes=5)
US = timedelta(microseconds=1)
LOCAL = timezone(timedelta(hours=5, minutes=45))
D = Decimal
LOWER, UPPER = D(80), D(120)
SOURCE = "fixture-designated"
SERIES = "fixture-price"
AMBIGUOUS_BAR = (100, 120, 80, 105)
NO_TOUCH_BAR = (100, 119, 81, 105)
DOWN = (100, 101, 80, 120, 105)
UP = (100, 120, 80, 101, 105)
NO_EVIDENCE = ("NO_ELIGIBLE_REVISION", None, None, None, False)


def _bar(
    revision: int = 1,
    *,
    available: datetime = END,
    ingested: datetime = END,
    status: str = "FINAL",
    ohlc: tuple[int, int, int, int] = AMBIGUOUS_BAR,
) -> SyntheticBarRevision:
    values = dict(zip(("open", "high", "low", "close"), map(D, ohlc), strict=True))
    return SyntheticBarRevision(
        source_id=SOURCE,
        series_id=SERIES,
        start_at=START,
        end_at=END,
        revision=revision,
        status=status,
        available_at=available,
        ingested_at=ingested,
        **(values if status == "FINAL" else {}),
    )


def _tape(prices: tuple[int, ...] = DOWN) -> tuple[SyntheticBarPathObservation, ...]:
    return tuple(
        SyntheticBarPathObservation(START + i * US, D(price)) for i, price in enumerate(prices)
    )


def _receipt(
    revision: int = 1,
    *,
    available: datetime = END,
    ingested: datetime = END,
    observations: Sequence[SyntheticBarPathObservation] | None = None,
    complete: bool = True,
) -> SyntheticBarPathReceipt:
    return SyntheticBarPathReceipt(
        source_id=SOURCE,
        series_id=SERIES,
        start_at=START,
        end_at=END,
        revision=revision,
        available_at=available,
        ingested_at=ingested,
        observations=_tape() if observations is None else observations,
        complete=complete,
    )


def _request(rows, cut):
    return dict(
        source_id=SOURCE,
        series_id=SERIES,
        start_at=START,
        end_at=END,
        cutoff=cut,
        revisions=rows,
        lower=LOWER,
        upper=UPPER,
    )


def _run(rows, cut=END, path=None, **changes) -> SyntheticBarPathAtCutResult:
    return classify_synthetic_bar_path_at_cut(**(_request(rows, cut) | {"path": path} | changes))


def _shape(result: SyntheticBarPathAtCutResult):
    return result.status, result.revision, result.touch, result.observation_index, result.path_used


def _coarse(rows, cut=END):
    baseline = classify_synthetic_bar_at_cut(**_request(rows, cut))
    return baseline.status, baseline.revision, baseline.touch, None, False


def _direct(prices=DOWN, ohlc=AMBIGUOUS_BAR):
    opening, high, low, close = map(D, ohlc)
    result = classify_synthetic_bar_observed_path(
        start_at=START,
        end_at=END,
        open=opening,
        high=high,
        low=low,
        close=close,
        lower=LOWER,
        upper=UPPER,
        observations=_tape(prices),
        complete=True,
    )
    return result.status, result.observation_index


@pytest.mark.parametrize(
    ("bar_pub", "bar_ing", "path_pub", "path_ing"),
    [(-1, -1, -1, -1), (4, 3, 0, 0), (0, 1, 4, 2), (1, 0, 2, 4), (1, 4, 4, 3)],
    ids=(
        "bar-end-last",
        "bar-publication-last",
        "path-publication-last",
        "path-ingestion-last",
        "equal-last-gates",
    ),
)
def test_bar_end_and_both_bar_and_receipt_clocks_are_independent_inclusive_gates(
    bar_pub, bar_ing, path_pub, path_ing, monkeypatch
):
    row = _bar(available=END + bar_pub * US, ingested=END + bar_ing * US)
    witness = _receipt(available=END + path_pub * US, ingested=END + path_ing * US)
    real = composition.classify_synthetic_bar_observed_path
    calls = []

    def tracked(**kwargs):
        calls.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(composition, "classify_synthetic_bar_observed_path", tracked)
    bar_known = max(END, row.available_at, row.ingested_at)
    path_known = max(bar_known, witness.available_at, witness.ingested_at)
    for cut in sorted(
        {
            END - US,
            bar_known - US,
            bar_known,
            witness.available_at - US,
            witness.available_at,
            witness.ingested_at - US,
            witness.ingested_at,
            path_known - US,
        }
    ):
        if cut < path_known:
            actual = _shape(_run((row,), cut, witness))
            assert actual == _coarse((row,), cut)
            assert actual in (NO_EVIDENCE, ("ADMITTED", 1, "AMBIGUOUS", None, False))
    assert not calls
    exact = _run((row,), path_known, witness)
    assert _shape(exact) == ("ADMITTED", 1, "LOWER_FIRST", 2, True)
    assert len(calls) == 1 and calls[0]["observations"] == witness.observations
    assert _run((row,), path_known + US, witness) == exact
    assert (exact.touch, exact.observation_index) == _direct()


def test_same_ohlc_on_distinct_revisions_never_allows_stale_path_reuse():
    rows = (
        _bar(1, available=END + US, ingested=END),
        _bar(2, available=END + 3 * US, ingested=END + 4 * US),
        _bar(3, available=END + 6 * US, status="PROVISIONAL"),
        _bar(4, available=END + 7 * US, status="INVALIDATED"),
        _bar(5, available=END + 8 * US),
    )
    first = _receipt(1, ingested=END + 2 * US)
    second = _receipt(2, available=END + 4 * US, ingested=END + 5 * US, observations=_tape(UP))
    assert _direct(DOWN) == ("LOWER_FIRST", 2)
    assert _direct(UP) == ("UPPER_FIRST", 1)
    observations = (
        (END, first, NO_EVIDENCE),
        (END + US, first, ("ADMITTED", 1, "AMBIGUOUS", None, False)),
        (END + 2 * US, first, ("ADMITTED", 1, "LOWER_FIRST", 2, True)),
        (END + 3 * US, second, ("ADMITTED", 1, "AMBIGUOUS", None, False)),
        (END + 4 * US, first, ("ADMITTED", 2, "AMBIGUOUS", None, False)),
        (END + 4 * US, second, ("ADMITTED", 2, "AMBIGUOUS", None, False)),
        (END + 5 * US, first, ("ADMITTED", 2, "AMBIGUOUS", None, False)),
        (END + 5 * US, second, ("ADMITTED", 2, "UPPER_FIRST", 1, True)),
        (END + 6 * US, second, ("PROVISIONAL", 3, None, None, False)),
        (END + 7 * US, second, ("INVALIDATED", 4, None, None, False)),
        (END + 8 * US, second, ("ADMITTED", 5, "AMBIGUOUS", None, False)),
    )
    for cut, receipt, expected in observations:
        for tape in (rows, rows[::-1]):
            actual = _shape(_run(tape, cut, receipt))
            assert actual == expected
            if not actual[-1]:
                assert actual == _coarse(tape, cut)


class _Unreadable(Sequence[SyntheticBarPathObservation]):
    def __getitem__(self, index):
        pytest.fail("ineligible receipt's sample was inspected")

    def __len__(self) -> int:
        pytest.fail("ineligible receipt's sample count was inspected")

    def __iter__(self) -> Iterator[SyntheticBarPathObservation]:
        pytest.fail("ineligible receipt's samples were iterated")


@pytest.mark.parametrize(
    "changes",
    [
        {"source_id": "fixture-other"},
        {"series_id": "fixture-other-series"},
        {"start_at": START - US},
        {"end_at": END + US},
        {"revision": 99},
        {"revision": True},
        {"available_at": END + US},
        {"ingested_at": END + US},
        {"complete": False},
    ],
    ids=(
        "source",
        "series",
        "start",
        "end",
        "revision",
        "bool-revision",
        "future-publication",
        "future-ingestion",
        "partial",
    ),
)
def test_irrelevant_or_partial_single_receipt_does_not_inspect_any_samples(changes):
    row = _bar()
    poison = _receipt(observations=_Unreadable())
    assert _shape(_run((row,), path=replace(poison, **changes))) == _coarse((row,))
    assert _shape(_run((row,))) == ("ADMITTED", 1, "AMBIGUOUS", None, False)


@pytest.mark.parametrize("status", ["PROVISIONAL", "INVALIDATED"])
def test_nonfinal_latest_revision_can_never_use_an_older_or_same_revision_receipt(status):
    rows = (_bar(), _bar(2, status=status))
    for rev in (1, 2):
        receipt = _receipt(rev, observations=_Unreadable())
        assert _shape(_run(rows, path=receipt)) == (status, 2, None, None, False)
    assert _shape(_run((_bar(),), END - US, _receipt(observations=_Unreadable()))) == NO_EVIDENCE
    assert _shape(_run((), path=_receipt(observations=_Unreadable()))) == NO_EVIDENCE


@pytest.mark.parametrize(
    "corrupt",
    [
        _tape((101, 80, 120, 105)),
        _tape((100, 80, 120, 104)),
        _tape((100, 81, 120, 105)),
        _tape((100, 80, 119, 105)),
        (*_tape()[:-1], replace(_tape()[-1], at=END)),
        (*_tape()[:-1], replace(_tape()[-1], at=_tape()[-2].at.astimezone(LOCAL))),
        (*_tape()[:-1], replace(_tape()[-1], price=D("sNaN"))),
        (),
    ],
    ids=(
        "bad-open",
        "bad-close",
        "missing-low",
        "missing-high",
        "at-excluded-end",
        "duplicate-offset",
        "bad-late-price",
        "empty-complete",
    ),
)
def test_only_matching_visible_complete_receipt_must_pass_strict_observed_path_reconciliation(
    corrupt,
):
    row = _bar()
    receipt = _receipt(observations=corrupt, ingested=END + US)
    assert _shape(_run((row,), END, receipt)) == _coarse((row,))
    assert _shape(_run((row,), END + US, replace(receipt, revision=2))) == _coarse((row,))
    with pytest.raises(ValueError):
        _run((row,), END + US, receipt)


@pytest.mark.parametrize("bad", (0, 1, None, "true"))
def test_matching_visible_receipt_requires_explicit_boolean_claim(bad):
    receipt = _receipt(observations=_Unreadable(), complete=bad)
    with pytest.raises(ValueError):
        _run((_bar(),), path=receipt)
    assert _shape(_run((_bar(),), path=replace(receipt, available_at=END + US))) == (
        "ADMITTED",
        1,
        "AMBIGUOUS",
        None,
        False,
    )


@pytest.mark.parametrize(
    "bad_metadata",
    [
        {"start_at": START.replace(tzinfo=None)},
        {"available_at": END.replace(tzinfo=None)},
        {"ingested_at": None},
    ],
    ids=("window-time", "available-time", "ingest-time"),
)
def test_pinned_receipt_with_unusable_eligibility_metadata_cannot_refine(bad_metadata):
    row = _bar()
    receipt = _receipt(observations=_Unreadable())
    with pytest.raises(ValueError):
        _run((row,), path=replace(receipt, **bad_metadata))


def test_proven_wrong_pin_or_future_publication_exits_before_unusable_later_fields():
    row = _bar()
    receipt = _receipt(observations=_Unreadable())
    foreign_window = replace(receipt, end_at=END + US, available_at=None)
    hidden = replace(receipt, available_at=END + US, ingested_at=None)
    assert _shape(_run((row,), path=foreign_window)) == _coarse((row,))
    assert _shape(_run((row,), path=hidden)) == _coarse((row,))
    with pytest.raises(ValueError):
        _run((row,), END + US, hidden)
    assert _shape(_run((), path=object())) == NO_EVIDENCE
    assert _shape(_run((_bar(status="PROVISIONAL"),), path=object())) == (
        "PROVISIONAL",
        1,
        None,
        None,
        False,
    )
    with pytest.raises(ValueError):
        _run((row,), path=object())


def test_visible_conflicting_bar_revisions_cannot_be_selected_by_a_receipt():
    row = _bar()
    contradiction = replace(row, high=D(121), available_at=END + US)
    receipt = _receipt(observations=_Unreadable(), complete=False)
    assert _shape(_run((row, contradiction), END, receipt)) == _coarse((row, contradiction))
    for rows in ((row, contradiction), (contradiction, row)):
        with pytest.raises(ValueError):
            _run(rows, END + US, receipt)


def test_no_touch_on_complete_used_path_is_distinct_from_coarse_or_missing_evidence():
    row = _bar(ohlc=NO_TOUCH_BAR)
    tape = _tape((100, 119, 81, 105))
    assert _direct((100, 119, 81, 105), NO_TOUCH_BAR) == ("NO_TOUCH", None)
    assert _shape(_run(())) == NO_EVIDENCE
    assert _shape(_run((row,))) == ("ADMITTED", 1, "NO_TOUCH", None, False)
    used = _run((row,), path=_receipt(observations=tape))
    assert _shape(used) == ("ADMITTED", 1, "NO_TOUCH", None, True)
    assert tuple(field.name for field in fields(used)) == (
        "status",
        "revision",
        "touch",
        "observation_index",
        "path_used",
    )
    with pytest.raises(FrozenInstanceError):
        used.path_used = False


def test_utc_equivalent_receipt_window_and_clocks_and_open_contact_index_zero():
    row = _bar(ohlc=(120, 120, 80, 105))
    observations = _tape((120, 100, 80, 105))
    aliases = tuple(replace(p, at=p.at.astimezone(LOCAL)) for p in observations)
    original = _receipt(observations=observations)
    local = replace(
        original,
        start_at=START.astimezone(LOCAL),
        end_at=END.astimezone(LOCAL),
        available_at=END.astimezone(LOCAL),
        ingested_at=END.astimezone(LOCAL),
        observations=aliases,
    )
    direct = _direct((120, 100, 80, 105), (120, 120, 80, 105))
    assert direct == ("UPPER_FIRST", 0)
    admit = _run(
        (row,),
        END.astimezone(LOCAL),
        local,
        start_at=START.astimezone(LOCAL),
        end_at=END.astimezone(LOCAL),
    )
    assert admit == _run((row,), END, original)
    assert _shape(admit) == ("ADMITTED", 1, "UPPER_FIRST", 0, True)


class _ReadOnce[T](Sequence[T]):
    def __init__(self, data: tuple[T, ...]):
        self.data = data
        self.reads = 0

    @overload
    def __getitem__(self, index: int) -> T: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[T]: ...

    def __getitem__(self, index: int | slice) -> T | Sequence[T]:
        return self.data[index]

    def __len__(self) -> int:
        return len(self.data)

    def __iter__(self) -> Iterator[T]:
        self.reads += 1
        assert self.reads == 1, "original fixture sequence was traversed twice"
        return iter(self.data)


def test_matched_receipt_preserves_raw_snapshot_and_observation_cap():
    prices = DOWN + (105,) * (MAX_BAR_OBSERVATIONS + 1 - len(DOWN))
    points = _tape(prices)
    tape = _ReadOnce(points[:-1])
    bars = _ReadOnce((_bar(),))
    used = _run(bars, path=_receipt(observations=tape))
    assert _shape(used) == ("ADMITTED", 1, "LOWER_FIRST", 2, True)
    assert bars.reads == tape.reads == 1
    with pytest.raises(ValueError):
        _run((_bar(),), path=_receipt(observations=points))
    assert _shape(_run((_bar(),), path=_receipt(revision=2, observations=points))) == (
        "ADMITTED",
        1,
        "AMBIGUOUS",
        None,
        False,
    )

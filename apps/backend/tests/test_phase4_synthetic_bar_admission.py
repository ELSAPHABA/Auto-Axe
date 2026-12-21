"""Conservative point-in-time admission of one pinned finalized synthetic bar."""

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from random import Random

import pytest

from autoaxe.domain import synthetic_bar_admission as admission
from autoaxe.domain.synthetic_bar_admission import (
    MAX_BAR_REVISIONS,
    SyntheticBarAdmission,
    SyntheticBarRevision,
    classify_synthetic_bar_at_cut,
)

START = datetime(2026, 11, 27, 15, tzinfo=UTC)
END = START + timedelta(minutes=5)
US = timedelta(microseconds=1)
S = timedelta(seconds=1)
LOCAL = timezone(timedelta(hours=5, minutes=45))
SOURCE = "fixture-designated"
SERIES = "fixture-price"
D = Decimal
LOWER, UPPER = D(80), D(120)
NO_EVIDENCE = ("NO_ELIGIBLE_REVISION", None, None)

# Valid hand-checked completed bars, independent of the S37 classifier.
BAR_CASES = {
    "AMBIGUOUS": ("100", "120", "80", "100"),
    "NO_TOUCH": ("100", "119", "81", "103"),
    "LOWER_FIRST": ("80", "124", "79", "100"),
    "UPPER_FIRST": ("100", "120", "85", "103"),
}


def _row(
    revision: int = 1,
    *,
    status: str = "FINAL",
    available: datetime = END,
    ingested: datetime = END,
    touch: str = "AMBIGUOUS",
) -> SyntheticBarRevision:
    prices = dict(zip(("open", "high", "low", "close"), map(D, BAR_CASES[touch]), strict=True))
    return SyntheticBarRevision(
        source_id=SOURCE,
        series_id=SERIES,
        start_at=START,
        end_at=END,
        revision=revision,
        status=status,
        available_at=available,
        ingested_at=ingested,
        **(prices if status == "FINAL" else {}),
    )


def _classify(rows, cut=END, **overrides) -> SyntheticBarAdmission:
    request = dict(
        source_id=SOURCE,
        series_id=SERIES,
        start_at=START,
        end_at=END,
        cutoff=cut,
        revisions=rows,
        lower=LOWER,
        upper=UPPER,
    )
    return classify_synthetic_bar_at_cut(**(request | overrides))


def _shape(result: SyntheticBarAdmission):
    return result.status, result.revision, result.touch


@pytest.mark.parametrize(
    ("publication_lag", "ingestion_lag"),
    [(-1, -1), (0, 0), (2, 1), (1, 2)],
    ids=("independent-bar-end", "all-three-equal", "publication-last", "ingestion-last"),
)
def test_end_publication_and_ingestion_are_independent_inclusive_gates(
    publication_lag: int, ingestion_lag: int, monkeypatch: pytest.MonkeyPatch
):
    available, ingested = END + publication_lag * US, END + ingestion_lag * US
    row = _row(available=available, ingested=ingested)
    real = admission.classify_synthetic_bar_touch
    calls = []

    def tracked(**kwargs):
        calls.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(admission, "classify_synthetic_bar_touch", tracked)
    for cut in sorted({END - US, END, available - US, available, ingested - US, ingested}):
        if cut < END or cut < available or cut < ingested:
            assert _shape(_classify((row,), cut)) == NO_EVIDENCE
    assert not calls
    exact = max(END, available, ingested)
    result = _classify((row,), exact)
    assert _shape(result) == ("ADMITTED", 1, "AMBIGUOUS")
    assert len(calls) == 1 and calls[0]["open"] == D(100)
    assert _classify((row,), exact + US) == result
    with pytest.raises(FrozenInstanceError):
        result.touch = "NO_TOUCH"


def test_latest_visible_provisional_or_invalidation_is_not_a_prior_final_fallback(monkeypatch):
    real = admission.classify_synthetic_bar_touch
    calls = []

    def tracked(**kwargs):
        calls.append(kwargs)
        return real(**kwargs)

    rows = (
        _row(1, available=END + 4 * S, ingested=END + 4 * S, touch="UPPER_FIRST"),
        _row(2),
        replace(_row(3, status="PROVISIONAL", available=END + S, ingested=END + S), high=D("sNaN")),
        _row(4, available=END + 2 * S, ingested=END + S, touch="NO_TOUCH"),
        _row(5, status="INVALIDATED", available=END + 3 * S, ingested=END + 2 * S),
        _row(6, available=END + 4 * S, ingested=END + 5 * S, touch="LOWER_FIRST"),
    )
    monkeypatch.setattr(admission, "classify_synthetic_bar_touch", tracked)
    expected = (
        (END - US, NO_EVIDENCE, 0),
        (END, ("ADMITTED", 2, "AMBIGUOUS"), 1),
        (END + S - US, ("ADMITTED", 2, "AMBIGUOUS"), 2),
        (END + S, ("PROVISIONAL", 3, None), 2),
        (END + 2 * S - US, ("PROVISIONAL", 3, None), 2),
        (END + 2 * S, ("ADMITTED", 4, "NO_TOUCH"), 3),
        (END + 3 * S, ("INVALIDATED", 5, None), 3),
        (END + 4 * S, ("INVALIDATED", 5, None), 3),
        (END + 5 * S - US, ("INVALIDATED", 5, None), 3),
        (END + 5 * S, ("ADMITTED", 6, "LOWER_FIRST"), 4),
    )
    for cut, outcome, calls_so_far in expected:
        assert _shape(_classify(rows[::-1], cut)) == outcome
        assert len(calls) == calls_so_far


def test_selected_scope_is_one_source_one_series_and_exact_both_window_edges():
    selected = _row(1)
    offscope = (
        replace(_row(7, status="INVALIDATED"), source_id="fixture-other"),
        replace(_row(8, status="PROVISIONAL"), series_id="fixture-other-series"),
        replace(_row(9, status="INVALIDATED"), start_at=START - US),
        replace(_row(10, status="PROVISIONAL"), end_at=END - US),
        # A foreign malformed price cannot poison the pinned source's read.
        replace(_row(11), source_id="fixture-other", open=D("sNaN"), revision=0),
    )
    future_invalid = replace(
        _row(3, available=END + 2 * S, ingested=END), revision=False, open=D("sNaN")
    )
    assert _shape(_classify(offscope + (future_invalid,))) == NO_EVIDENCE
    assert _classify((*offscope, selected, future_invalid)) == _classify((selected,))
    assert _shape(_classify((selected, future_invalid), END + 2 * S - US)) == (
        "ADMITTED",
        1,
        "AMBIGUOUS",
    )
    with pytest.raises(ValueError):
        _classify((selected, future_invalid), END + 2 * S)


def _alias(row: SyntheticBarRevision) -> SyntheticBarRevision:
    return replace(
        row,
        start_at=row.start_at.astimezone(LOCAL),
        end_at=row.end_at.astimezone(LOCAL),
        available_at=row.available_at.astimezone(LOCAL),
        ingested_at=row.ingested_at.astimezone(LOCAL),
    )


def test_duplicate_eligible_evidence_coalesces_equivalent_economics_and_utc():
    original = _row(16)
    same = replace(_alias(original), open=D("1e2"), high=D("120.000"))
    basis = _classify((original,))
    assert _shape(basis) == ("ADMITTED", 16, "AMBIGUOUS")
    actual = _classify(
        (same, original),
        END.astimezone(LOCAL),
        start_at=START.astimezone(LOCAL),
        end_at=END.astimezone(LOCAL),
    )
    assert actual == basis == _classify((original, same))


def test_visible_revision_conflicts_fail_even_if_another_final_would_supersede_them():
    earlier = _row(1)
    hidden_conflict = replace(earlier, available_at=END + S, open=D(80))
    chosen = _row(2, touch="NO_TOUCH")
    foreign_duplicate = replace(earlier, source_id="other", open=D(80))
    rows = (chosen, hidden_conflict, foreign_duplicate, earlier)
    assert _shape(_classify(rows, END + S - US)) == ("ADMITTED", 2, "NO_TOUCH")
    with pytest.raises(ValueError):
        _classify(rows, END + S)
    with pytest.raises(ValueError):
        _classify(rows[::-1], END + S)
    # Same economics as the valid compact high but inadmissible by S37's
    # width bound; a duplicate must not make it depend on input order.
    compact = replace(chosen, high=D("1E+128"))
    wide_alias = replace(compact, high=D("1" + "0" * 128))
    for permutation in ((compact, wide_alias), (wide_alias, compact)):
        with pytest.raises(ValueError):
            _classify(permutation)


@pytest.mark.parametrize(
    "change",
    [
        {"revision": True},
        {"revision": 0},
        {"revision": 2**53},
        {"revision": "3"},
        {"status": "UNREVIEWED"},
        {"available_at": END.replace(tzinfo=None)},
        {"ingested_at": None},
        {"open": None},
        {"high": D("sNaN")},
        {"low": D(101)},
        {"close": D(150)},
    ],
    ids=(
        "bool-revision",
        "zero-revision",
        "revision-overflow",
        "text-revision",
        "invalid-status",
        "naive-published",
        "missing-ingest",
        "partial-final",
        "nonfinite-final",
        "inverted-final",
        "out-of-range-close",
    ),
)
def test_invalid_scoped_metadata_or_chosen_final_does_not_return_an_older_final(change):
    with pytest.raises(ValueError):
        _classify((_row(), replace(_row(2), **change)))


@pytest.mark.parametrize(
    "overrides",
    [
        {"source_id": ""},
        {"series_id": "has spaces"},
        {"source_id": "x" * 129},
        {"start_at": START.replace(tzinfo=None)},
        {"end_at": START},
        {"end_at": START - US},
        {"cutoff": END.replace(tzinfo=None)},
        {"lower": "80"},
        {"lower": D(0)},
        {"lower": UPPER},
        {"upper": D("sNaN")},
    ],
)
def test_invalid_request_affects_even_an_empty_or_not_closed_tape(overrides):
    with pytest.raises(ValueError):
        _classify((), END - US, **overrides)


def test_caps_apply_to_raw_records_not_only_matching_or_unique_rows():
    assert MAX_BAR_REVISIONS == 1024
    rows = tuple(_row(i) for i in range(1, MAX_BAR_REVISIONS))
    last = _row(2**53 - 1, touch="UPPER_FIRST")
    assert _shape(_classify((*rows, last))) == ("ADMITTED", 2**53 - 1, "UPPER_FIRST")
    foreign = replace(_row(), source_id="fixture-other")
    assert _shape(_classify((foreign,) * MAX_BAR_REVISIONS)) == NO_EVIDENCE
    with pytest.raises(ValueError):
        _classify((foreign,) * (MAX_BAR_REVISIONS + 1))
    with pytest.raises(ValueError):
        _classify(_row() for _ in range(1))


def test_seeded_different_publication_ingestion_and_revision_orders_match_scan_oracle():
    rng = Random(380072)
    statuses = ("FINAL", "PROVISIONAL", "INVALIDATED", "FINAL")
    touches = tuple(BAR_CASES)
    observed = set()
    for _ in range(24):
        declarations = []
        for revision in range(1, 8):
            status, touch = rng.choice(statuses), rng.choice(touches)
            publication, ingestion = rng.randrange(-1, 9), rng.randrange(-1, 9)
            row = _row(
                revision,
                status=status,
                touch=touch,
                available=END + publication * US,
                ingested=END + ingestion * US,
            )
            outcome = (
                ("ADMITTED", revision, touch) if status == "FINAL" else (status, revision, None)
            )
            declarations.append((row, publication, ingestion, outcome))
        tape = [item[0] for item in declarations]
        rng.shuffle(tape)
        for cut in range(-2, 11):
            expected = NO_EVIDENCE
            if cut >= 0:
                for _, pub, ing, outcome in declarations:
                    if pub <= cut and ing <= cut:
                        expected = outcome
            observed.add((expected[0], expected[2]))
            assert _shape(_classify(tape, END + cut * US)) == expected
            assert _shape(_classify(tuple(tape[::-1]), END + cut * US)) == expected
    assert observed == {
        ("NO_ELIGIBLE_REVISION", None),
        ("PROVISIONAL", None),
        ("INVALIDATED", None),
        *(("ADMITTED", touch) for touch in touches),
    }

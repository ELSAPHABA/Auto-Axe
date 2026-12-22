"""Point-in-time blackout decisions from explicitly covered synthetic calendar snapshots."""

from collections.abc import Sequence
from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from autoaxe.domain.synthetic_event_blackout import (
    MAX_BLACKOUT_SECONDS,
    MAX_CALENDAR_EVENTS,
    MAX_CALENDAR_REVISIONS,
    SyntheticCalendarRevision,
    SyntheticScheduledEvent,
    classify_synthetic_event_blackout,
)

T = datetime(2026, 12, 22, 5, tzinfo=UTC)
S = timedelta(seconds=1)
US = timedelta(microseconds=1)
LOCAL = timezone(timedelta(hours=5, minutes=45))
SOURCE, CALENDAR = "fixture-official", "fixture-events"


def _event(key, at=T):
    return SyntheticScheduledEvent(key, at)


def _revision(*events, revision=1, **changes):
    row = SyntheticCalendarRevision(
        source_id=SOURCE,
        calendar_id=CALENDAR,
        revision=revision,
        available_at=T - 100 * S,
        ingested_at=T - 100 * S,
        coverage_start=T - 200 * S,
        coverage_end=T + 200 * S,
        complete=True,
        events=events,
    )
    return replace(row, **changes)


def _run(rows, cutoff=T, before=5, after=2, **changes):
    args = dict(
        source_id=SOURCE,
        calendar_id=CALENDAR,
        cutoff=cutoff,
        before_seconds=before,
        after_seconds=after,
        revisions=rows,
    )
    return classify_synthetic_event_blackout(**(args | changes))


def _out(result):
    return result.status, result.revision, result.blocking_event_ids


@pytest.mark.parametrize(
    ("cut", "expected"),
    [
        (T - 5 * S - US, "CLEAR"),
        (T - 5 * S, "BLOCKED"),
        (T - US, "BLOCKED"),
        (T, "BLOCKED"),
        (T + 2 * S - US, "BLOCKED"),
        (T + 2 * S, "CLEAR"),
    ],
)
def test_asymmetric_event_interval_includes_start_and_excludes_end(cut, expected):
    assert _out(_run((_revision(_event("decision")),), cut)) == (
        expected,
        1,
        ("decision",) if expected == "BLOCKED" else (),
    )


@pytest.mark.parametrize(
    ("before", "after", "offset", "expected"),
    [
        (0, 2, -US, "CLEAR"),
        (0, 2, 0 * US, "BLOCKED"),
        (5, 0, -US, "BLOCKED"),
        (5, 0, 0 * US, "CLEAR"),
    ],
)
def test_one_sided_windows_do_not_borrow_time_from_the_other_side(before, after, offset, expected):
    assert _run((_revision(_event("e")),), T + offset, before, after).status == expected


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        (T - 2 * S, T + 5 * S + US, "CLEAR"),
        (T - 2 * S + US, T + 5 * S + US, "UNKNOWN"),
        (T - 2 * S, T + 5 * S, "UNKNOWN"),
        (T - 2 * S, T + 5 * S - US, "UNKNOWN"),
        (T + S, T + 30 * S, "UNKNOWN"),
        (T - 30 * S, T - S, "UNKNOWN"),
    ],
)
def test_complete_but_empty_requires_coverage_of_neighbor_event_times_not_just_the_cut(
    left, right, expected
):
    row = _revision(coverage_start=left, coverage_end=right)
    assert _out(_run((row,))) == (expected, 1, ())


def test_positive_witness_inside_narrow_coverage_can_block_when_absence_cannot_clear():
    # The event is right at the latest relevant center; its blackout has just started.
    right = _event("right", T + 5 * S)
    empty = _revision(coverage_start=right.scheduled_at, coverage_end=right.scheduled_at + US)
    assert _out(_run((empty,))) == ("UNKNOWN", 1, ())
    assert _out(_run((replace(empty, events=(right,)),))) == ("BLOCKED", 1, ("right",))


def test_all_and_only_overlapping_event_ids_sorted_and_order_invariant():
    rows = (
        _event("late", T + 5 * S + US),
        _event("z", T - 2 * S + US),
        _event("past", T - 2 * S),
        _event("middle", T),
        _event("a", T + 5 * S),
    )
    for events in (rows, tuple(reversed(rows))):
        assert _out(_run((_revision(*events),))) == ("BLOCKED", 1, ("a", "middle", "z"))


def test_received_complete_revision_replaces_not_unions_retimed_and_removed_events():
    old = _revision(_event("removed"), _event("moved"))
    new = _revision(
        _event("moved", T + 30 * S),
        revision=2,
        available_at=T - 10 * S,
        ingested_at=T,
    )
    for rows in ((old, new), (new, old)):
        assert _out(_run(rows, T - US)) == ("BLOCKED", 1, ("moved", "removed"))
        assert _out(_run(rows, T)) == ("CLEAR", 2, ())
        assert _out(_run(rows, T + 25 * S)) == ("BLOCKED", 2, ("moved",))


class _Unseen(Sequence):
    def __getitem__(self, index):
        pytest.fail("irrelevant calendar event payload was inspected")

    def __len__(self):
        pytest.fail("irrelevant calendar event payload was sized")

    def __iter__(self):
        pytest.fail("irrelevant calendar event payload was traversed")


@pytest.mark.parametrize("gating_clock", ("available_at", "ingested_at"))
def test_both_independent_knowledge_clocks_and_latest_incomplete_never_fall_back(gating_clock):
    old = _revision(_event("mature"))
    latest = _revision(revision=7, complete=False, events=_Unseen(), **{gating_clock: T})
    # Highest eligible version wins, not last row, publication time or event id.
    lower = _revision(revision=3, available_at=T - S, ingested_at=T - S)
    for rows in ((old, latest, lower), (lower, latest, old)):
        assert _out(_run(rows, T - S - US)) == ("BLOCKED", 1, ("mature",))
        assert _out(_run(rows, T - US)) == ("CLEAR", 3, ())
        assert _out(_run(rows, T)) == ("UNKNOWN", 7, ())


def test_future_and_different_pins_are_inert_without_an_eligible_designated_snapshot():
    withheld = (
        _revision(events=_Unseen(), revision=2, available_at=T + US),
        _revision(events=_Unseen(), revision=3, ingested_at=T + US),
        _revision(events=_Unseen(), revision=5, source_id="compatible"),
        _revision(events=_Unseen(), revision=9, calendar_id="other-calendar"),
    )
    for rows in ((), withheld, withheld[::-1]):
        assert _out(_run(rows)) == ("UNKNOWN", None, ())
    assert _out(_run((*withheld, _revision(_event("known"))))) == ("BLOCKED", 1, ("known",))


def test_calendar_and_event_time_aliases_represent_the_same_instant():
    utc = _revision(_event("release", T + 5 * S))
    alias = replace(
        utc,
        available_at=utc.available_at.astimezone(LOCAL),
        ingested_at=utc.ingested_at.astimezone(LOCAL),
        coverage_start=utc.coverage_start.astimezone(LOCAL),
        coverage_end=utc.coverage_end.astimezone(LOCAL),
        events=(_event("release", (T + 5 * S).astimezone(LOCAL)),),
    )
    assert _out(_run((utc,))) == ("BLOCKED", 1, ("release",))
    assert _run((alias,), T.astimezone(LOCAL)) == _run((utc,))


@pytest.mark.parametrize(
    "events",
    [
        (_event("dated", T.replace(tzinfo=None)),),
        (_event(""),),
        (_event("x"), _event("x", T + US)),
        (_event("outside", T - 200 * S - US),),
        (_event("outside", T + 200 * S),),
        (_event("would-block"), object()),
    ],
    ids=("naive", "empty-id", "duplicate-id", "before-cover", "exclusive-end", "bad-after-block"),
)
def test_selected_complete_event_payload_is_fully_validated_even_after_a_would_be_witness(events):
    with pytest.raises(ValueError):
        _run((_revision(*events),))


@pytest.mark.parametrize(
    "changes",
    [
        {"coverage_start": T, "coverage_end": T},
        {"coverage_start": T + S, "coverage_end": T},
        {"coverage_start": T.replace(tzinfo=None)},
        {"revision": True},
        {"revision": 0},
        {"complete": 1},
    ],
)
def test_invalid_selected_revision_metadata_cannot_establish_clear(changes):
    with pytest.raises(ValueError):
        _run((_revision(**changes),))


@pytest.mark.parametrize(
    "changes",
    [
        {"source_id": ""},
        {"calendar_id": ""},
        {"cutoff": T.replace(tzinfo=None)},
        {"before_seconds": -1},
        {"after_seconds": -1},
        {"before_seconds": True},
        {"before_seconds": 0, "after_seconds": 0},
        {"before_seconds": MAX_BLACKOUT_SECONDS + 1},
        {"after_seconds": 1.5},
    ],
)
def test_invalid_request_rejected_even_with_no_snapshot(changes):
    with pytest.raises(ValueError):
        _run((), **changes)


@pytest.mark.parametrize("conflict", [False, True])
def test_two_visible_records_for_one_revision_never_depend_on_list_order(conflict):
    old = _revision(_event("old"))
    other = replace(old, events=(_event("different"),)) if conflict else old
    hidden = replace(other, ingested_at=T + US)
    # An invisible duplicate cannot invalidate the currently selected row.
    assert _out(_run((old, hidden))) == ("BLOCKED", 1, ("old",))
    for rows in ((old, other), (other, old), (_revision(revision=2), old, other)):
        with pytest.raises(ValueError):
            _run(rows)


def test_superseded_payloads_are_not_consulted_and_incomplete_never_implies_clear():
    retired = _revision(events=_Unseen())
    current = _revision(revision=3)
    assert _out(_run((retired, current))) == ("CLEAR", 3, ())
    incomplete = replace(current, complete=False, coverage_end=None, events=_Unseen())
    assert _out(_run((retired, incomplete))) == ("UNKNOWN", 3, ())


def test_each_raw_fixture_cap_is_inclusive_and_checked_before_granting_any_decision():
    assert (MAX_CALENDAR_REVISIONS, MAX_CALENDAR_EVENTS, MAX_BLACKOUT_SECONDS) == (
        1024,
        1024,
        31 * 86400,
    )
    foreign = _revision(source_id="other")
    assert _out(_run((foreign,) * MAX_CALENDAR_REVISIONS)) == ("UNKNOWN", None, ())
    with pytest.raises(ValueError):
        _run((foreign,) * (MAX_CALENDAR_REVISIONS + 1))
    names = tuple(f"e:{i:04}" for i in range(MAX_CALENDAR_EVENTS))
    events = tuple(_event(name) for name in reversed(names))
    assert _out(_run((_revision(*events),))) == ("BLOCKED", 1, names)
    with pytest.raises(ValueError):
        _run((_revision(*events, _event("extra")),))


@pytest.mark.parametrize("edge", ["min", "max"])
def test_arithmetic_near_utc_limits_does_not_wrap_or_turn_incomplete_coverage_into_clear(edge):
    if edge == "min":
        start = cut = datetime.min.replace(tzinfo=UTC)
        event, end = cut + S, cut + 10 * S
    else:
        end = datetime.max.replace(tzinfo=UTC)
        start, cut, event = end - 10 * S, end - 2 * S, end - S
    empty = _revision(coverage_start=start, coverage_end=end, available_at=start, ingested_at=start)
    assert _out(_run((empty,), cut)) == ("UNKNOWN", 1, ())
    present = replace(empty, events=(_event("edge", event),))
    assert _out(_run((present,), cut)) == ("BLOCKED", 1, ("edge",))


def test_frozen_decision_carries_witness_ids_not_execution_or_permission(monkeypatch):
    def no_effect(*args, **kwargs):
        pytest.fail("calendar-only fixture classification attempted external I/O")

    row = _revision(_event("scheduled"))
    with monkeypatch.context() as guard:
        for name in ("builtins.open", "socket.socket", "subprocess.Popen"):
            guard.setattr(name, no_effect)
        result = _run((row,))
    assert _out(result) == ("BLOCKED", 1, ("scheduled",))
    assert tuple(f.name for f in fields(result)) == ("status", "revision", "blocking_event_ids")
    assert type(result.blocking_event_ids) is tuple
    with pytest.raises(FrozenInstanceError):
        result.status = "CLEAR"

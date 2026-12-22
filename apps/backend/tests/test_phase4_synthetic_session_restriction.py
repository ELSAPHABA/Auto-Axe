"""Check the fixture XNYS restriction and economic blackout at one identical instant."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from autoaxe.domain.synthetic_event_blackout import (
    SyntheticCalendarRevision,
    SyntheticScheduledEvent,
)
from autoaxe.domain.synthetic_session_restriction import classify_synthetic_session_restriction

PIN = "xnys_regular_2024_2028_reviewed_20261129"
SOURCE, CALENDAR = "fixture-economic", "fixture-schedule"
US = timedelta(microseconds=1)
S = timedelta(seconds=1)
DAY = timedelta(days=1)
LOCAL = timezone(timedelta(hours=9))


def _t(iso):
    return datetime.fromisoformat(iso + "+00:00")


OPEN = _t("2026-11-27T14:30")
CLOSE = _t("2026-11-27T18:00")


def _row(at, *events, **changes):
    row = SyntheticCalendarRevision(
        SOURCE, CALENDAR, 3, at - DAY, at - DAY, at - DAY, at + DAY, True, events
    )
    return replace(row, **changes)


def _run(at, rows, venue=PIN, **changes):
    params = dict(
        venue_version=venue,
        cutoff=at,
        source_id=SOURCE,
        calendar_id=CALENDAR,
        before_seconds=3,
        after_seconds=2,
        revisions=rows,
    )
    return classify_synthetic_session_restriction(**(params | changes))


def _out(answer):
    econ = answer.economic
    return (
        answer.status,
        answer.venue_status,
        answer.venue_version,
        econ.status,
        econ.revision,
        econ.blocking_event_ids,
    )


# UTC literals, not times inferred using the venue function under test. Dates on
# both sides of the spring/fall clock changes have different UTC openings.
@pytest.mark.parametrize(
    ("opening", "closing"),
    [
        (_t("2026-03-06T14:30"), _t("2026-03-06T21:00")),
        (_t("2026-03-09T13:30"), _t("2026-03-09T20:00")),
        (_t("2026-10-30T13:30"), _t("2026-10-30T20:00")),
        (_t("2026-11-02T14:30"), _t("2026-11-02T21:00")),
        (OPEN, CLOSE),
        (_t("2028-07-03T13:30"), _t("2028-07-03T17:00")),
    ],
    ids=(
        "spring-before",
        "spring-after",
        "fall-before",
        "fall-after",
        "short-winter",
        "short-summer",
    ),
)
def test_reviewed_regular_and_early_session_edges_in_utc_and_another_offset(opening, closing):
    rows = (_row(opening),)
    for at, venue, overall in (
        (opening - US, "CLOSED", "BLOCKED"),
        (opening, "OPEN", "CLEAR"),
        (opening + US, "OPEN", "CLEAR"),
        (closing - US, "OPEN", "CLEAR"),
        (closing, "CLOSED", "BLOCKED"),
        (closing + US, "CLOSED", "BLOCKED"),
    ):
        expected = (overall, venue, PIN, "CLEAR", 3, ())
        assert _out(_run(at, rows)) == expected
        assert _out(_run(at.astimezone(LOCAL), rows)) == expected


@pytest.mark.parametrize(
    "cut",
    [
        _t("2026-11-26T15:00"),  # Thanksgiving.
        _t("2026-11-28T15:00"),  # Weekend next to early close.
        _t("2026-07-03T15:00"),  # Friday observed holiday.
        _t("2025-01-09T15:00"),  # One-off closure in the reviewed seed.
    ],
)
def test_closed_dates_do_not_gain_a_session_even_with_clear_economic_coverage(cut):
    assert _out(_run(cut, (_row(cut),))) == ("BLOCKED", "CLOSED", PIN, "CLEAR", 3, ())
    assert _out(_run(cut, ())) == ("BLOCKED", "CLOSED", PIN, "UNKNOWN", None, ())


@pytest.mark.parametrize(
    ("cut", "economic", "expected_venue", "expected_total"),
    [
        (OPEN, "CLEAR", "OPEN", "CLEAR"),
        (OPEN, "BLOCKED", "OPEN", "BLOCKED"),
        (OPEN, "UNKNOWN", "OPEN", "UNKNOWN"),
        (CLOSE, "CLEAR", "CLOSED", "BLOCKED"),
        (CLOSE, "BLOCKED", "CLOSED", "BLOCKED"),
        (CLOSE, "UNKNOWN", "CLOSED", "BLOCKED"),
        (_t("2029-01-08T15:00"), "CLEAR", "UNKNOWN", "UNKNOWN"),
        (_t("2029-01-08T15:00"), "BLOCKED", "UNKNOWN", "BLOCKED"),
        (_t("2029-01-08T15:00"), "UNKNOWN", "UNKNOWN", "UNKNOWN"),
    ],
)
def test_public_result_keeps_both_findings_even_when_one_finding_already_blocks(
    cut, economic, expected_venue, expected_total
):
    if economic == "BLOCKED":
        rows = (_row(cut, SyntheticScheduledEvent("z", cut), SyntheticScheduledEvent("a", cut)),)
        revision, blockers = 3, ("a", "z")
    elif economic == "CLEAR":
        rows, revision, blockers = (_row(cut),), 3, ()
    else:
        rows, revision, blockers = (), None, ()
    assert _out(_run(cut, rows)) == (
        expected_total,
        expected_venue,
        PIN,
        economic,
        revision,
        blockers,
    )


def test_same_cut_across_market_and_economic_half_open_boundaries():
    # The first blackout ends at OPEN; the second starts at CLOSE.
    row = _row(
        OPEN,
        SyntheticScheduledEvent("pre", OPEN - 2 * S),
        SyntheticScheduledEvent("late", CLOSE + 3 * S),
    )
    expected = (
        (OPEN - US, "BLOCKED", "CLOSED", "BLOCKED", ("pre",)),
        (OPEN, "CLEAR", "OPEN", "CLEAR", ()),
        (CLOSE - US, "CLEAR", "OPEN", "CLEAR", ()),
        (CLOSE, "BLOCKED", "CLOSED", "BLOCKED", ("late",)),
    )
    for cut, total, venue, economic, blockers in expected:
        assert _out(_run(cut, (row,))) == (total, venue, PIN, economic, 3, blockers)


def test_same_cut_across_delayed_calendar_revision_and_early_close():
    old = _row(OPEN, SyntheticScheduledEvent("late", CLOSE))
    newer = _row(OPEN, revision=4, ingested_at=CLOSE, complete=False)
    for rows in ((old, newer), (newer, old)):
        assert _out(_run(CLOSE - US, rows)) == ("BLOCKED", "OPEN", PIN, "BLOCKED", 3, ("late",))
        assert _out(_run(CLOSE, rows)) == ("BLOCKED", "CLOSED", PIN, "UNKNOWN", 4, ())


@pytest.mark.parametrize(
    ("cut", "venue", "total"),
    [
        (_t("2024-01-01T05:00") - US, "UNKNOWN", "UNKNOWN"),
        (_t("2024-01-01T05:00"), "CLOSED", "BLOCKED"),
        (_t("2029-01-01T05:00") - US, "CLOSED", "BLOCKED"),
        (_t("2029-01-01T05:00"), "UNKNOWN", "UNKNOWN"),
    ],
)
def test_version_horizon_applies_to_new_york_local_date_not_utc_year(cut, venue, total):
    assert _out(_run(cut, (_row(cut),))) == (total, venue, PIN, "CLEAR", 3, ())


@pytest.mark.parametrize(
    "cut", [datetime.min.replace(tzinfo=UTC), datetime.max.replace(tzinfo=UTC)]
)
def test_extreme_outside_venue_coverage_remains_unknown_without_overflow(cut):
    assert _out(_run(cut, ())) == ("UNKNOWN", "UNKNOWN", PIN, "UNKNOWN", None, ())


@pytest.mark.parametrize(
    "other_version",
    ["fixture-1", "us_equity_regular_2024_2026_reviewed_20261127", "xnys-unreviewed"],
)
def test_legacy_or_other_well_formed_venue_pin_never_silently_substituted(other_version):
    assert _out(_run(OPEN, (_row(OPEN),), venue=other_version)) == (
        "UNKNOWN",
        "UNKNOWN",
        other_version,
        "CLEAR",
        3,
        (),
    )
    assert _out(
        _run(OPEN, (_row(OPEN, SyntheticScheduledEvent("e", OPEN)),), venue=other_version)
    ) == (
        "BLOCKED",
        "UNKNOWN",
        other_version,
        "BLOCKED",
        3,
        ("e",),
    )


@pytest.mark.parametrize("bad", ["", "embedded space", "x" * 129, True, None])
def test_invalid_venue_input_is_not_an_ordinary_unknown_version(bad):
    with pytest.raises(ValueError):
        _run(OPEN, (), venue=bad)


def test_malformed_economic_request_or_evidence_is_not_hidden_behind_a_known_closed_venue():
    duplicate_id = _row(
        CLOSE, SyntheticScheduledEvent("same", CLOSE), SyntheticScheduledEvent("same", CLOSE)
    )
    for rows in ((duplicate_id,), (_row(CLOSE), _row(CLOSE))):
        with pytest.raises(ValueError):
            _run(CLOSE, rows)
    with pytest.raises(ValueError):
        _run(CLOSE, (), before_seconds=-1)
    with pytest.raises(ValueError):
        _run(OPEN.replace(tzinfo=None), ())


def test_foreign_calendar_cannot_clear_an_open_venue():
    foreign = _row(OPEN, source_id="alternative")
    mismatched = _row(OPEN, calendar_id="different")
    assert _out(_run(OPEN, (foreign, mismatched))) == ("UNKNOWN", "OPEN", PIN, "UNKNOWN", None, ())


def test_rule_local_clear_is_immutable_and_has_no_order_or_global_authorization(monkeypatch):
    def no_effect(*args, **kwargs):
        pytest.fail("synthetic policy invoked external I/O")

    rows = (_row(OPEN),)
    with monkeypatch.context() as guard:
        guard.setenv("AUTOAXE_EQUITY_CALENDAR_MANIFEST", "nonexistent-fixture")
        for target in ("builtins.open", "io.open", "socket.socket", "subprocess.Popen"):
            guard.setattr(target, no_effect)
        result = _run(OPEN, rows)
    assert _out(result) == ("CLEAR", "OPEN", PIN, "CLEAR", 3, ())
    assert tuple(f.name for f in fields(result)) == (
        "status",
        "venue_status",
        "venue_version",
        "economic",
    )
    assert tuple(f.name for f in fields(result.economic)) == (
        "status",
        "revision",
        "blocking_event_ids",
    )
    with pytest.raises(FrozenInstanceError):
        result.status = "BLOCKED"

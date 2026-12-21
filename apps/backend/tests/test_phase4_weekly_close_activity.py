"""Independent synthetic S22-to-S24 close-activity checks (no positions or fills inferred)."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from random import Random

import pytest

from autoaxe.domain.realized_equity import RealizedTrade
from autoaxe.domain.realized_payoff import summarize_realized_payoff
from autoaxe.domain.round_trip_cost import SyntheticFill, account_round_trip
from autoaxe.domain.weekly_close_activity import summarize_weekly_close_activity
from autoaxe.domain.weekly_realized_returns import (
    WeekCoverage,
    WeeklyRealizedReturns,
    summarize_weekly_realized_returns,
)

START = datetime(2026, 10, 25, 12, tzinfo=UTC)
WEEK = timedelta(days=7)
TICK = timedelta(microseconds=1)
OFFSET = timezone(-5 * timedelta(hours=1))
ACTIVE, IDLE, UNKNOWN = "ACTIVE", "CONFIRMED_IDLE", "UNKNOWN"


def _cut(i: int) -> datetime:
    return START + i * WEEK


def _trade(at: datetime, net: str | int) -> RealizedTrade:
    return RealizedTrade(at, "USD", Decimal(net))


def _weekly(
    coverage: Sequence[bool], trades: Sequence[RealizedTrade] = ()
) -> WeeklyRealizedReturns:
    return summarize_weekly_realized_returns(
        start_at=START,
        opening_balance=Decimal(100),
        currency="USD",
        coverage=tuple(WeekCoverage(_cut(i), known) for i, known in enumerate(coverage, 1)),
        trades=trades,
    )


def _longest(statuses: tuple[str, ...], wanted: str) -> int:
    # Distances between separators independently give every consecutive run size.
    split = (-1, *(i for i, s in enumerate(statuses) if s != wanted), len(statuses))
    return max(after - before - 1 for before, after in zip(split[:-1], split[1:], strict=True))


def _check_tape(coverage: Sequence[bool], trades: Sequence[RealizedTrade]) -> None:
    report = summarize_weekly_close_activity(returns=_weekly(coverage, trades))
    expected = []
    for i, complete in enumerate(coverage):
        left, right = _cut(i), _cut(i + 1)
        count = sum(left < t.closed_at <= right for t in trades) if complete else None
        status = UNKNOWN if count is None else ACTIVE if count > 0 else IDLE
        expected.append((left, right, status, count))

    assert report.currency == "USD"
    assert all(w.start_at.tzinfo is w.end_at.tzinfo is UTC for w in report.weeks)
    assert tuple((w.start_at, w.end_at, w.status, w.trade_count) for w in report.weeks) == tuple(
        expected
    )
    states = tuple(row[2] for row in expected)
    assert (report.active_count, report.confirmed_idle_count, report.unknown_count) == tuple(
        states.count(s) for s in (ACTIVE, IDLE, UNKNOWN)
    )
    assert (
        report.longest_active_run,
        report.longest_confirmed_idle_run,
        report.longest_unknown_run,
    ) == tuple(_longest(states, s) for s in (ACTIVE, IDLE, UNKNOWN))


def test_gap_hides_partial_close_but_later_local_activity_and_idle_are_still_known():
    coverage = (True, True, True, True, False, False, True, True, True)
    known = (
        _trade(_cut(1) - TICK, 7),
        _trade(_cut(1).astimezone(OFFSET), -7),
        _trade(_cut(1) + TICK, -100),
        _trade(_cut(6) + TICK, 0),
        _trade(_cut(9), 3),
    )
    with_partial = (*known[:3], _trade(_cut(5), "1e260"), *known[3:])
    weekly = _weekly(coverage, with_partial)
    assert weekly == _weekly(coverage, known)
    assert weekly.weeks[0].net == 0 and weekly.weeks[0].trade_count == 2
    assert weekly.weeks[2].opening_balance == 0 and weekly.weeks[2].return_fraction is None
    assert weekly.weeks[6].opening_balance is None and weekly.weeks[6].return_fraction is None
    report = summarize_weekly_close_activity(returns=weekly)
    assert tuple((w.status, w.trade_count) for w in report.weeks) == (
        (ACTIVE, 2),
        (ACTIVE, 1),
        (IDLE, 0),
        (IDLE, 0),
        (UNKNOWN, None),
        (UNKNOWN, None),
        (ACTIVE, 1),
        (IDLE, 0),
        (ACTIVE, 1),
    )
    assert (
        report.longest_active_run,
        report.longest_confirmed_idle_run,
        report.longest_unknown_run,
    ) == (2, 2, 2)
    _check_tape(coverage, with_partial)


def test_same_close_timeline_cannot_distinguish_holding_first_two_weeks_from_late_entry():
    early, late, close = START + TICK, _cut(2) + TICK, _cut(3)
    by_entry = []
    for opened in (early, late):
        buy = SyntheticFill(
            "fixture:ABC:equity",
            "USD",
            "BUY",
            opened,
            opened,
            Decimal(1),
            Decimal(10),
            Decimal(10),
            Decimal(0),
            Decimal(0),
        )
        sell = replace(buy, side="SELL", reference_at=close, filled_at=close)
        result = account_round_trip(buy, sell)
        assert result.entry.filled_at == opened and result.net == 0
        trades = (RealizedTrade(result.exit.filled_at, "USD", result.net),)
        payoff = summarize_realized_payoff(currency="USD", trades=trades)
        assert (payoff.win_count, payoff.loss_count, payoff.zero_count) == (0, 0, 1)
        activity = summarize_weekly_close_activity(returns=_weekly((True,) * 3, trades))
        assert tuple((w.status, w.trade_count) for w in activity.weeks) == (
            (IDLE, 0),
            (IDLE, 0),
            (ACTIVE, 1),
        )
        assert sum(w.trade_count for w in activity.weeks if w.trade_count is not None) == (
            payoff.win_count + payoff.loss_count + payoff.zero_count
        )
        by_entry.append(activity)
    assert early < _cut(1) < _cut(2) < late < close
    assert by_entry[0] == by_entry[1]


def test_independent_raw_tape_oracle_including_absent_categories():
    rng = Random(240052)
    _check_tape((True,) * 4, ())
    _check_tape((False,) * 4, ())
    _check_tape((True,) * 4, tuple(_trade(_cut(i), 0) for i in range(1, 5)))
    for i in range(32):
        coverage = tuple(rng.choice((False, True, True)) for _ in range(1 + i % 17))
        trades = tuple(
            _trade(_cut(week) - offset * TICK, rng.randrange(-150, 50))
            for week in range(1, len(coverage) + 1)
            for offset in reversed(range(rng.randrange(6)))
        )
        _check_tape(coverage, trades)


@pytest.mark.parametrize("with_closes", [False, True], ids=["idle", "active"])
def test_unknown_week_splits_matching_status_on_either_side(with_closes):
    coverage = (True, True, False, True, True)
    trades = tuple(_trade(_cut(i), 0) for i in (1, 2, 4, 5)) if with_closes else ()
    report = summarize_weekly_close_activity(returns=_weekly(coverage, trades))
    assert tuple(w.status for w in report.weeks) == (
        (ACTIVE, ACTIVE, UNKNOWN, ACTIVE, ACTIVE)
        if with_closes
        else (IDLE, IDLE, UNKNOWN, IDLE, IDLE)
    )
    assert (report.longest_active_run, report.longest_confirmed_idle_run) == (
        (2, 0) if with_closes else (0, 2)
    )


def test_equivalent_offset_dates_across_dst_are_normalized_in_timeline():
    weekly = _weekly((True, False), (_trade(_cut(1), 0),))
    first, second = weekly.weeks
    edtime = timezone(-4 * timedelta(hours=1))
    ktime = timezone(9 * timedelta(hours=1))
    local_start = first.start_at.astimezone(edtime)
    local_end = first.end_at.astimezone(OFFSET)
    assert (local_start.hour, local_end.hour) == (8, 7)
    equivalent = replace(
        weekly,
        weeks=(
            replace(first, start_at=local_start, end_at=local_end),
            replace(second, start_at=second.start_at.astimezone(ktime)),
        ),
    )
    expected = summarize_weekly_close_activity(returns=weekly)
    actual = summarize_weekly_close_activity(returns=equivalent)
    assert actual == expected
    assert all(row.start_at.tzinfo is row.end_at.tzinfo is UTC for row in actual.weeks)


def test_maximum_weeks_and_disclosed_counts_are_accepted_but_extra_are_rejected():
    trades = tuple(_trade(START + i * TICK, 0) for i in range(1, 1025))
    weekly = _weekly((True,) * 256, trades)
    report = summarize_weekly_close_activity(returns=weekly)
    assert len(report.weeks) == 256
    assert report.weeks[0].trade_count == 1024
    assert (report.active_count, report.confirmed_idle_count, report.unknown_count) == (1, 255, 0)
    assert report.longest_confirmed_idle_run == 255
    last = weekly.weeks[-1]
    another = replace(last, start_at=last.end_at, end_at=last.end_at + WEEK)
    with pytest.raises(ValueError):
        summarize_weekly_close_activity(returns=replace(weekly, weeks=(*weekly.weeks, another)))
    # 1024 and 1 are individually valid counts, but the known sum exceeds the tape cap.
    first, second = weekly.weeks[:2]
    with pytest.raises(ValueError):
        summarize_weekly_close_activity(
            returns=replace(weekly, weeks=(first, replace(second, trade_count=1)))
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"complete": 1},
        {"complete": 0},
        {"trade_count": True},
        {"trade_count": -1},
        {"trade_count": Decimal(1)},
        {"trade_count": None},
        {"trade_count": 1025},
        {"net": Decimal(1)},
        {"net": None},
        {"net": Decimal("NaN")},
        {"net": Decimal("sNaN")},
        {"net": Decimal("Infinity")},
        {"net": 0},
        {"complete": False, "net": None},
        {"complete": False, "trade_count": None},
    ],
    ids=(
        "true-int",
        "false-int",
        "bool-count",
        "negative-count",
        "decimal-count",
        "absent-count",
        "count-over-cap",
        "no-close-but-net",
        "no-net",
        "nan-net",
        "snan-net",
        "inf-net",
        "nondecimal-net",
        "incomplete-disclosed-zero-count",
        "incomplete-disclosed-zero-net",
    ),
)
def test_rejects_forged_coverage_count_or_net_instead_of_guessing_activity(changes):
    weekly = _weekly((True,))
    row = replace(weekly.weeks[0], **changes)
    with pytest.raises(ValueError):
        summarize_weekly_close_activity(returns=replace(weekly, weeks=(row,)))


def test_rejects_forged_report_types_dates_and_noncontiguous_timeline():
    weekly = _weekly((True, False))
    first, second = weekly.weeks
    states = (
        replace(weekly, currency="usd"),
        replace(weekly, weeks=()),
        replace(weekly, weeks=list(weekly.weeks)),
        replace(weekly, weeks=(first, object())),
        replace(weekly, weeks=(replace(first, start_at="2026-10-25"), second)),
        replace(weekly, weeks=(replace(first, start_at=START.replace(tzinfo=None)), second)),
        replace(weekly, weeks=(replace(first, end_at=first.end_at + TICK), second)),
        replace(weekly, weeks=(first, replace(second, start_at=_cut(2), end_at=_cut(3)))),
        replace(weekly, weeks=(first, first)),
        replace(weekly, weeks=(second, first)),
        object(),
    )
    for invalid in states:
        with pytest.raises(ValueError):
            summarize_weekly_close_activity(returns=invalid)

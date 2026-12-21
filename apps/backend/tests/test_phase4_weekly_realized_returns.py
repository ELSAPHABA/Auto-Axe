"""Independent checks for explicit synthetic weekly UTC coverage and net returns."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Context, Decimal, Inexact, localcontext
from fractions import Fraction
from random import Random

import pytest

from autoaxe.domain.realized_equity import MAX_TRADES, RealizedTrade, summarize_realized_equity
from autoaxe.domain.realized_payoff import summarize_realized_payoff
from autoaxe.domain.weekly_realized_returns import (
    MAX_WEEKS,
    WeekCoverage,
    WeeklyRealizedReturns,
    summarize_weekly_realized_returns,
)

START = datetime(2026, 10, 25, 12, tzinfo=UTC)
WEEK = timedelta(days=7)
TICK = timedelta(microseconds=1)
EDT = timezone(timedelta(hours=-4), "EDT")
EST = timezone(timedelta(hours=-5), "EST")
D = Decimal
F = Fraction
OPENING = D("100")


def _cut(n: int) -> datetime:
    return START + n * WEEK


def _coverage(*complete: bool) -> tuple[WeekCoverage, ...]:
    return tuple(WeekCoverage(_cut(n), known) for n, known in enumerate(complete, start=1))


def _trade(at: datetime, net: str | int) -> RealizedTrade:
    return RealizedTrade(at, "USD", D(net))


def _report(
    coverage: Sequence[WeekCoverage],
    trades: Sequence[RealizedTrade] = (),
    *,
    initial: Decimal = OPENING,
) -> WeeklyRealizedReturns:
    return summarize_weekly_realized_returns(
        start_at=START, opening_balance=initial, currency="USD", coverage=coverage, trades=trades
    )


def _round(x: Fraction) -> Decimal:
    return Context(prec=34, rounding=ROUND_HALF_EVEN, traps=[]).divide(
        D(x.numerator), D(x.denominator)
    )


def _assert_oracle(
    coverage: Sequence[WeekCoverage], trades: Sequence[RealizedTrade], initial: Decimal = OPENING
) -> None:
    report = _report(coverage, trades, initial=initial)
    assert report.currency == "USD"
    snapshot: Fraction | None = F(initial)
    left = START
    for row, evidence in zip(report.weeks, coverage, strict=True):
        right = evidence.end_at
        assert (row.start_at, row.end_at, row.complete) == (left, right, evidence.complete)
        if evidence.complete:
            before = snapshot
            # Enumerate each bucket independently rather than consuming a one-pass cursor.
            bucket = [F(t.net) for t in trades if left < t.closed_at <= right]
            net = sum(bucket, F(0))
            snapshot = before + net if before is not None else None
            ratio = net / before if before is not None and before > 0 else None
            assert row.trade_count == len(bucket) and row.net is not None and F(row.net) == net
            assert row.opening_balance == before
            assert row.ending_balance == snapshot
            assert row.return_fraction == (_round(ratio) if ratio is not None else None)
        else:
            snapshot = None
            assert (
                row.trade_count,
                row.net,
                row.opening_balance,
                row.ending_balance,
                row.return_fraction,
            ) == (None, None, None, None, None)
        left = right


def test_microsecond_boundaries_closed_on_the_right_and_confirmed_empty_week_is_zero():
    coverage = _coverage(True, True, True)
    trades = (
        _trade(START + TICK, 11),
        _trade(_cut(1) - TICK, 2),
        _trade(_cut(1), 7),
        _trade(_cut(1) + TICK, -30),
        _trade(_cut(2), 18),
    )
    result = _report(coverage, trades)
    assert tuple(
        (w.trade_count, w.net, w.opening_balance, w.ending_balance, w.return_fraction)
        for w in result.weeks
    ) == ((3, 20, 100, 120, D(".2")), (2, -12, 120, 108, D("-.1")), (0, 0, 108, 108, 0))
    assert _report(coverage[:2], trades).weeks == result.weeks[:2]
    _assert_oracle(coverage, trades)


def test_gap_is_not_zero_and_later_known_counts_or_nets_do_not_recreate_balances():
    coverage = _coverage(True, False, True, True)
    partial = _trade(_cut(2), 123)
    known = _trade(_cut(2) + TICK, -5)
    report = _report(coverage, (partial, known))
    # Knowing one close in an incomplete bucket does not make its totals known.
    assert report == _report(coverage, (known,))
    assert tuple(
        (w.complete, w.trade_count, w.net, w.opening_balance, w.ending_balance, w.return_fraction)
        for w in report.weeks
    ) == (
        (True, 0, 0, 100, 100, 0),
        (False, None, None, None, None, None),
        (True, 1, -5, None, None, None),
        (True, 0, 0, None, None, None),
    )
    _assert_oracle(coverage, (partial, known))


def test_nonpositive_known_opening_never_divides_and_positive_recovery_is_not_retroactive():
    coverage = _coverage(True, True, True, True)
    trades = tuple(_trade(_cut(i), net) for i, net in enumerate((-100, -5, 10, 1), start=1))
    report = _report(coverage, trades)
    assert tuple(w.opening_balance for w in report.weeks) == (100, 0, -5, 5)
    assert tuple(w.ending_balance for w in report.weeks) == (0, -5, 5, 6)
    assert tuple(w.return_fraction for w in report.weeks) == (-1, None, None, D(".2"))
    _assert_oracle(coverage, trades)


def test_utc_seven_days_across_fall_clock_change_is_not_the_same_local_wall_clock_hour():
    opening_local, ending_local = START.astimezone(EDT), _cut(1).astimezone(EST)
    assert opening_local.hour == 8 and ending_local.hour == 7
    original = _report(_coverage(True), (_trade(_cut(1), 25),))
    local_end = WeekCoverage(ending_local, True)
    result = summarize_weekly_realized_returns(
        start_at=opening_local,
        opening_balance=OPENING,
        currency="USD",
        coverage=[local_end],
        trades=[_trade(ending_local, 25)],
    )
    assert result == original
    assert result.weeks[0].start_at.tzinfo is result.weeks[0].end_at.tzinfo is UTC
    with pytest.raises(ValueError):
        _report((WeekCoverage(ending_local.replace(hour=8), True),))


def test_fraction_oracle_over_signed_closes_and_explicit_gaps():
    rng = Random(220412)
    for sample in range(24):
        complete = tuple(sample % 3 == 0 or bool(rng.randrange(3)) for _ in range(8))
        coverage = _coverage(*complete)
        trades = tuple(
            _trade(_cut(week) - i * TICK, f"{rng.randrange(-45_000, 32_000)}e-3")
            for week in range(1, len(coverage) + 1)
            for i in reversed(range(rng.randrange(6)))
        )
        _assert_oracle(coverage, trades, initial=D("93.125"))


def test_complete_weeks_share_the_same_net_as_payoff_and_realized_equity():
    coverage = _coverage(True, True, True)
    trades = (_trade(_cut(1), 13), _trade(_cut(1) + TICK, "-3.85"), _trade(_cut(3), "-2.82"))
    weekly = _report(coverage, trades)
    payoff = summarize_realized_payoff(currency="USD", trades=trades)
    equity = summarize_realized_equity(
        initial_at=START, initial_balance=OPENING, currency="USD", trades=trades
    )
    assert sum(F(w.net) for w in weekly.weeks if w.net is not None) == F(payoff.net) == F("6.33")
    assert weekly.weeks[-1].ending_balance == equity.points[-1].balance == D("106.33")


@pytest.mark.parametrize("preexisting_flag", [False, True], ids=["clean", "already-sticky"])
def test_exact_amounts_and_greatly_separated_return_scales_preserve_caller_context(
    preexisting_flag,
):
    coverage = _coverage(True, True)
    with localcontext() as ctx:
        ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax = 3, ROUND_DOWN, -9, 9
        ctx.traps[Inexact] = True
        ctx.clear_flags()
        ctx.flags[Inexact] = preexisting_flag
        before = dict(ctx.flags)
        trades = (_trade(_cut(1), "1e-512"), _trade(_cut(2), "-2e-512"))
        report = _report(coverage, trades, initial=D("1e260"))
        assert dict(ctx.flags) == before
        assert (ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax, ctx.traps[Inexact]) == (
            3,
            ROUND_DOWN,
            -9,
            9,
            True,
        )
    assert report.weeks[0].ending_balance == F(10) ** 260 + F(1, 10**512)
    assert report.weeks[1].ending_balance == F(10) ** 260 - F(1, 10**512)
    assert tuple(w.return_fraction for w in report.weeks) == (D("1e-772"), D("-2e-772"))
    _assert_oracle(coverage, trades, initial=D("1e260"))


def test_bounded_coverage_and_closes_accept_limits_but_no_extras():
    assert (MAX_WEEKS, MAX_TRADES) == (256, 1024)
    windows = _coverage(*(True,) * (MAX_WEEKS + 1))
    trades = tuple(_trade(START + n * TICK, 1) for n in range(1, MAX_TRADES + 2))
    report = _report(windows[:-1], trades[:-1])
    assert len(report.weeks) == MAX_WEEKS
    assert report.weeks[0].trade_count == MAX_TRADES
    assert report.weeks[-1].ending_balance == OPENING + MAX_TRADES
    with pytest.raises(ValueError):
        _report(windows)
    with pytest.raises(ValueError):
        _report(windows[:-1], trades)


@pytest.mark.parametrize(
    "ends",
    [(), (_cut(1) - TICK,), (_cut(1) + TICK,), (_cut(2),), (_cut(1), _cut(1)), (_cut(1), START)],
    ids=("empty", "short", "long", "skip-cut", "duplicate", "reversed"),
)
def test_invalid_coverage_is_not_sorted_or_repaired(ends):
    with pytest.raises(ValueError):
        _report(tuple(WeekCoverage(end, True) for end in ends))


@pytest.mark.parametrize("complete", [None, 0, 1, "true"], ids=("missing", "zero", "one", "text"))
def test_coverage_must_be_explicit_boolean(complete):
    with pytest.raises(ValueError):
        _report((WeekCoverage(_cut(1), complete),))


def test_naive_opening_cut_invalidates_coverage():
    with pytest.raises(ValueError):
        _report((WeekCoverage(_cut(1).replace(tzinfo=None), True),))
    with pytest.raises(ValueError):
        summarize_weekly_realized_returns(
            start_at=START.replace(tzinfo=None),
            opening_balance=OPENING,
            currency="USD",
            coverage=_coverage(True),
            trades=(),
        )


@pytest.mark.parametrize("initial", [D(0), D(-1), D("NaN"), D("Infinity"), "100"])
def test_initial_balance_requires_a_positive_finite_decimal(initial):
    with pytest.raises(ValueError):
        _report(_coverage(False), initial=initial)


@pytest.mark.parametrize(
    "trades",
    [
        (_trade(START - TICK, 1),),
        (_trade(START, 1),),
        (_trade(_cut(1) + TICK, 1),),
        (_trade(_cut(1), 1), _trade(_cut(1).astimezone(EST), 2)),
        (_trade(_cut(1), 1), _trade(_cut(1) - TICK, 2)),
        (RealizedTrade(_cut(1), "EUR", D(1)),),
    ],
    ids=("before-start", "at-start", "after-end", "duplicate", "reversed", "currency"),
)
def test_invalid_close_is_not_silently_discarded_even_in_missing_week(trades):
    with pytest.raises(ValueError):
        _report(_coverage(False), trades)

"""Independent composition contracts for an explicitly covered synthetic realized report."""

import io
import socket
from collections.abc import Iterator, Sequence
from dataclasses import FrozenInstanceError, dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Context, Decimal, Inexact, localcontext
from fractions import Fraction
from typing import overload

import pytest

from autoaxe.domain.realized_equity import RealizedTrade
from autoaxe.domain.synthetic_realized_report import summarize_synthetic_realized_report
from autoaxe.domain.weekly_realized_returns import WeekCoverage

START = datetime(2026, 10, 25, 12, tzinfo=UTC)
WEEK = timedelta(days=7)
TICK = timedelta(microseconds=1)
OFFSET = timezone(timedelta(hours=-5))
D = Decimal
WEEKLY_RF = D(".01")


def _cut(i: int) -> datetime:
    return START + i * WEEK


def _coverage(*known: bool) -> tuple[WeekCoverage, ...]:
    return tuple(WeekCoverage(_cut(i), value) for i, value in enumerate(known, 1))


def _trade(at: datetime, net: int | str) -> RealizedTrade:
    return RealizedTrade(at, "USD", D(net))


TAPE = (
    _trade(START + TICK, 25),
    _trade(_cut(1), -5),
    _trade(_cut(2) + TICK, 0),
    _trade(_cut(3), -30),
    _trade(_cut(4).astimezone(OFFSET), 9),
)


def _report(
    coverage: Sequence[WeekCoverage],
    trades: Sequence[RealizedTrade] = (),
    *,
    risk_free: Decimal = WEEKLY_RF,
    periods: int = 25,
    start_at: datetime = START,
):
    return summarize_synthetic_realized_report(
        start_at=start_at,
        opening_balance=D(100),
        currency="USD",
        coverage=coverage,
        trades=trades,
        weekly_risk_free=risk_free,
        periods_per_year=periods,
    )


def _rounded(value: Fraction, *, sqrt: bool = False) -> Decimal:
    high = Context(prec=120, rounding=ROUND_HALF_EVEN)
    approximation = high.divide(D(value.numerator), D(value.denominator))
    if sqrt:
        approximation = high.sqrt(approximation)
    return Context(prec=34, rounding=ROUND_HALF_EVEN).plus(approximation)


def test_complete_report_preserves_one_tape_and_reconciles_all_the_sections():
    report = _report(_coverage(True, True, True, True), TAPE)
    assert (report.currency, report.start_at, report.end_at, report.opening_balance) == (
        "USD",
        START,
        _cut(4),
        D(100),
    )
    assert report.status == "COMPLETE" and report.gaps == ()
    assert report.trade_log == TAPE
    assert [t.closed_at for t in report.trade_log].count(_cut(4)) == 1
    assert report.trade_log[-1].closed_at.tzinfo is report.end_at.tzinfo is UTC
    weekly = report.weekly_returns.weeks
    assert tuple((r.start_at, r.end_at) for r in weekly) == tuple(
        (_cut(i), _cut(i + 1)) for i in range(4)
    )
    assert tuple((r.trade_count, r.net, r.opening_balance, r.ending_balance) for r in weekly) == (
        (2, 20, 100, 120),
        (0, 0, 120, 120),
        (2, -30, 120, 90),
        (1, 9, 90, 99),
    )
    assert tuple(r.return_fraction for r in weekly) == (D(".2"), D(0), D("-.25"), D(".1"))
    activity = report.close_activity
    assert tuple((w.status, w.trade_count) for w in activity.weeks) == (
        ("ACTIVE", 2),
        ("CONFIRMED_IDLE", 0),
        ("ACTIVE", 2),
        ("ACTIVE", 1),
    )
    assert (activity.active_count, activity.confirmed_idle_count, activity.unknown_count) == (
        3,
        1,
        0,
    )
    assert (activity.longest_active_run, activity.longest_confirmed_idle_run) == (2, 1)

    payoff = report.payoff
    assert payoff is not None
    assert (payoff.win_count, payoff.loss_count, payoff.zero_count) == (2, 2, 1)
    assert (payoff.total_gain, payoff.total_loss, payoff.net) == (34, 35, -1)
    assert (payoff.average_win, payoff.average_loss) == (D(17), D("17.5"))
    assert payoff.payoff_ratio == _rounded(Fraction(34, 35))
    assert payoff.win_count + payoff.loss_count + payoff.zero_count == len(report.trade_log)
    assert sum(r.trade_count for r in weekly if r.trade_count is not None) == len(report.trade_log)
    assert sum(r.net for r in weekly if r.net is not None) == payoff.net

    equity = report.equity
    assert equity is not None
    assert tuple(p.at for p in equity.points) == (START, *(t.closed_at for t in TAPE))
    assert tuple(p.balance for p in equity.points) == (100, 125, 120, 120, 90, 99)
    for drawdown in (equity.max_absolute_drawdown, equity.max_relative_drawdown):
        assert (drawdown.peak_at, drawdown.trough_at) == (START + TICK, _cut(3))
        assert (drawdown.peak_balance, drawdown.trough_balance) == (125, 90)
        assert (drawdown.amount, drawdown.fraction) == (35, D(".28"))
    assert equity.points[-1].balance == weekly[-1].ending_balance == D(100) + payoff.net

    sharpe = report.weekly_sharpe
    assert sharpe.status == "OK"
    assert (sharpe.weekly_risk_free, sharpe.periods_per_year, sharpe.week_count) == (
        D(".01"),
        25,
        4,
    )
    assert sharpe.mean_excess_return == D(".0025")
    assert sharpe.sample_variance == _rounded(Fraction(179, 4800))
    assert sharpe.weekly_sharpe == _rounded(Fraction(3, 17900), sqrt=True)
    assert sharpe.annualized_sharpe == _rounded(Fraction(3, 716), sqrt=True)
    assert all(s.currency == report.currency for s in (payoff, equity, sharpe, activity))


def test_incomplete_report_never_publishes_partial_tape_as_drawdown_or_payoff():
    coverage = _coverage(True, False, False, True, True)
    before = _trade(_cut(1), 5)
    after = _trade(_cut(3) + TICK, -4)
    final = _trade(_cut(5), 7)
    known = (before, after, final)
    fragments = (_trade(_cut(1) + TICK, -33), _trade(_cut(3), "1e260"))
    alternate = (_trade(_cut(2), "1e-512"), _trade(_cut(3) - TICK, "-1e260"))
    report = _report(coverage, (before, *fragments, after, final))
    assert report == _report(coverage, known)
    assert report == _report(coverage, (before, *alternate, after, final))
    assert report.trade_log == known
    assert report.status == "INCOMPLETE_COVERAGE"
    assert tuple((g.start_at, g.end_at) for g in report.gaps) == (
        (_cut(1), _cut(2)),
        (_cut(2), _cut(3)),
    )
    assert report.equity is report.payoff is None

    sharpe = report.weekly_sharpe
    assert sharpe.status == "INCOMPLETE_COVERAGE"
    assert (
        sharpe.mean_excess_return,
        sharpe.sample_variance,
        sharpe.weekly_sharpe,
        sharpe.annualized_sharpe,
    ) == (None, None, None, None)
    assert tuple(
        (w.trade_count, w.net, w.opening_balance, w.ending_balance, w.return_fraction)
        for w in report.weekly_returns.weeks
    ) == (
        (1, 5, 100, 105, D(".05")),
        (None, None, None, None, None),
        (None, None, None, None, None),
        (1, -4, None, None, None),
        (1, 7, None, None, None),
    )
    assert tuple((w.status, w.trade_count) for w in report.close_activity.weeks) == (
        ("ACTIVE", 1),
        ("UNKNOWN", None),
        ("UNKNOWN", None),
        ("ACTIVE", 1),
        ("ACTIVE", 1),
    )


def test_all_unknown_and_confirmed_no_closes_do_not_collapse_to_the_same_report():
    unknown = _report(_coverage(False, False), (_trade(_cut(2), 17),))
    empty = _report(_coverage(True, True))
    assert unknown.trade_log == empty.trade_log == ()
    assert unknown.status == "INCOMPLETE_COVERAGE"
    assert unknown.equity is unknown.payoff is None
    assert len(unknown.gaps) == 2 and unknown.close_activity.unknown_count == 2
    assert unknown.weekly_sharpe.status == "INCOMPLETE_COVERAGE"
    assert unknown.weekly_sharpe.sample_variance is None
    assert empty.status == "COMPLETE" and empty.gaps == ()
    assert empty.equity is not None and empty.payoff is not None
    assert tuple((p.at, p.balance) for p in empty.equity.points) == ((START, 100),)
    assert empty.payoff.net == 0 and empty.payoff.payoff_ratio is None
    assert empty.close_activity.confirmed_idle_count == 2
    assert empty.weekly_sharpe.status == "ZERO_VARIANCE"
    assert empty.weekly_sharpe.mean_excess_return == -D(".01")
    assert empty.weekly_sharpe.sample_variance == 0
    assert empty.weekly_sharpe.annualized_sharpe is None


def test_known_nonpositive_opening_disables_sharpe_without_withholding_evidence():
    report = _report(
        _coverage(True, True, True),
        (_trade(_cut(1), -100), _trade(_cut(2), -5), _trade(_cut(3), 10)),
    )
    assert report.status == "COMPLETE" and report.gaps == ()
    assert tuple(w.opening_balance for w in report.weekly_returns.weeks) == (100, 0, -5)
    assert tuple(w.return_fraction for w in report.weekly_returns.weeks) == (-1, None, None)
    assert report.weekly_sharpe.status == "NONPOSITIVE_OPENING"
    assert report.weekly_sharpe.weekly_sharpe is None
    assert report.equity is not None and report.payoff is not None
    assert report.equity.points[-1].balance == 5
    assert report.payoff.net == -95
    assert report.close_activity.active_count == 3


class _ReadOnce[T](Sequence[T]):
    def __init__(self, evidence: tuple[T, ...]) -> None:
        self.evidence = evidence
        self.iterator_count = 0

    @overload
    def __getitem__(self, index: int) -> T: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[T]: ...

    def __getitem__(self, index: int | slice) -> T | Sequence[T]:
        return self.evidence[index]

    def __len__(self) -> int:
        return len(self.evidence)

    def __iter__(self) -> Iterator[T]:
        self.iterator_count += 1
        assert self.iterator_count == 1
        return iter(self.evidence)


def test_single_snapshot_is_reused_for_every_section_and_each_result_is_immutable():
    coverage = _ReadOnce(_coverage(*(True,) * 4))
    trades = _ReadOnce(TAPE)
    report = _report(coverage, trades)
    assert coverage.iterator_count == trades.iterator_count == 1
    assert (coverage.evidence, trades.evidence) == (_coverage(*(True,) * 4), TAPE)
    assert report == _report(_coverage(*(True,) * 4), TAPE)
    assert isinstance(report.trade_log, tuple)
    with pytest.raises(FrozenInstanceError):
        report.status = "INCOMPLETE_COVERAGE"
    with pytest.raises(FrozenInstanceError):
        report.weekly_returns.weeks[0].trade_count = 0
    with pytest.raises(FrozenInstanceError):
        report.trade_log[0].net = D(999)
    partial = _report(_coverage(False))
    with pytest.raises(FrozenInstanceError):
        partial.gaps[0].end_at = START


@pytest.mark.parametrize("known", [False, True], ids=["unknown", "complete"])
def test_fixture_subclasses_contribute_only_admitted_immutable_evidence(known):
    @dataclass(frozen=True)
    class AnnotatedTrade(RealizedTrade):
        notes: list[str]

    @dataclass(frozen=True)
    class AnnotatedCoverage(WeekCoverage):
        notes: list[str]

    trade_notes = ["testing-only input metadata"]
    coverage_notes = ["not coverage evidence"]
    tagged_trade = AnnotatedTrade(_cut(1), "USD", D(1), trade_notes)
    tagged_coverage = AnnotatedCoverage(_cut(1), known, coverage_notes)
    report = _report((tagged_coverage,), (tagged_trade,))
    expected = _report(_coverage(known), (_trade(_cut(1), 1),))
    assert report == expected
    if known:
        (logged,) = report.trade_log
        assert type(logged) is RealizedTrade
        assert logged is not tagged_trade and not hasattr(logged, "notes")
    else:
        assert report.trade_log == ()
    trade_notes.append("changed after report")
    coverage_notes.clear()
    assert report == expected
    assert _report((tagged_coverage,), (tagged_trade,)) == report


def test_primitive_subclasses_cannot_retain_mutable_timestamp_currency_or_amount_metadata():
    class AnnotatedTimestamp(datetime):
        pass

    class AnnotatedCurrency(str):
        pass

    class AnnotatedDecimal(Decimal):
        pass

    start = AnnotatedTimestamp(2026, 10, 25, 12, tzinfo=UTC)
    stamp = AnnotatedTimestamp.fromisoformat(_cut(1).astimezone(OFFSET).isoformat())
    currency = AnnotatedCurrency("USD")
    opening, net, risk_free = map(AnnotatedDecimal, ("100", "1.00", ".01"))
    extras = (start, stamp, currency, opening, net, risk_free)
    for item in extras:
        item.notes = ["ancillary caller state"]
    report = summarize_synthetic_realized_report(
        start_at=start,
        opening_balance=opening,
        currency=currency,
        coverage=(WeekCoverage(stamp, True),),
        trades=(RealizedTrade(stamp, currency, net),),
        weekly_risk_free=risk_free,
        periods_per_year=25,
    )
    expected = _report(_coverage(True), (_trade(_cut(1), "1.00"),))
    assert report == expected
    assert report.equity is not None
    (logged,) = report.trade_log
    for timestamp in (report.start_at, report.end_at, logged.closed_at, report.equity.points[0].at):
        assert type(timestamp) is datetime and timestamp.tzinfo is UTC
    for value in (report.currency, report.weekly_returns.currency, logged.currency):
        assert type(value) is str
    for amount in (
        report.opening_balance,
        logged.net,
        report.equity.points[0].balance,
        report.weekly_returns.weeks[0].opening_balance,
        report.weekly_sharpe.weekly_risk_free,
    ):
        assert type(amount) is Decimal
    assert logged.net.as_tuple() == D("1.00").as_tuple()
    for item in extras:
        item.notes.clear()
    assert report == expected


def test_utc_aliases_and_hostile_decimal_context_do_not_force_io_or_change_result(monkeypatch):
    expected = _report(_coverage(*(True,) * 4), TAPE)
    local_cover = tuple(WeekCoverage(_cut(i).astimezone(OFFSET), True) for i in range(1, 5))

    def reject_io(*args, **kwargs):
        pytest.fail("pure synthetic report attempted filesystem or network I/O")

    with localcontext() as caller, monkeypatch.context() as guard:
        caller.prec, caller.rounding, caller.Emin, caller.Emax = 2, ROUND_DOWN, -3, 3
        caller.traps[Inexact] = caller.flags[Inexact] = True
        snapshot = (dict(caller.traps), dict(caller.flags))
        guard.setattr("builtins.open", reject_io)
        guard.setattr(io, "open", reject_io)
        guard.setattr(socket.socket, "connect", reject_io)
        actual = _report(local_cover, TAPE, start_at=START.astimezone(OFFSET))
        assert (caller.prec, caller.rounding, caller.Emin, caller.Emax) == (2, ROUND_DOWN, -3, 3)
        assert (dict(caller.traps), dict(caller.flags)) == snapshot
    assert actual == expected


@pytest.mark.parametrize(
    "bad_tape",
    [
        (_trade(START, 1),),
        (_trade(_cut(1) + TICK, 1),),
        (_trade(_cut(1), 1), _trade(_cut(1).astimezone(OFFSET), 2)),
        (_trade(_cut(1), 1), _trade(_cut(1) - TICK, 2)),
        (replace(_trade(_cut(1), 1), currency="EUR"),),
        "not-a-tape",
    ],
    ids=("at-start", "after-final-cut", "duplicate", "reversed", "currency", "text-tape"),
)
def test_malformed_even_if_close_would_fall_in_unknown_coverage_is_rejected(bad_tape):
    with pytest.raises(ValueError):
        _report(_coverage(False), bad_tape)


@pytest.mark.parametrize("policy", [{"risk_free": D("sNaN")}, {"periods": True}, {"periods": 367}])
def test_gap_does_not_bypass_policy_validation(policy):
    with pytest.raises(ValueError):
        _report(_coverage(False), **policy)


@pytest.mark.parametrize(
    "coverage", [(), (WeekCoverage(_cut(1) + TICK, False),), _coverage(*(False,) * 257)]
)
def test_invalid_coverage_is_rejected_without_partial_output(coverage):
    with pytest.raises(ValueError):
        _report(coverage)


def test_bounded_maximum_fixture_is_accepted_and_excess_trade_is_rejected():
    trades = tuple(_trade(START + i * TICK, 0) for i in range(1, 1026))
    coverage = _coverage(*(True,) * 256)
    report = _report(coverage, trades[:-1])
    assert len(report.trade_log) == 1024 and len(report.weekly_returns.weeks) == 256
    assert report.equity is not None and report.payoff is not None
    assert len(report.equity.points) == 1025 and report.payoff.zero_count == 1024
    with pytest.raises(ValueError):
        _report(coverage, trades)

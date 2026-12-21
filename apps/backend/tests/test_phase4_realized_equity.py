"""Independent checks for realized-only equity on closed synthetic trades."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Context, Decimal, Inexact, localcontext
from fractions import Fraction
from random import Random

import pytest

from autoaxe.domain.realized_equity import (
    MAX_TRADES,
    Drawdown,
    RealizedTrade,
    summarize_realized_equity,
)
from autoaxe.domain.round_trip_cost import SyntheticFill
from autoaxe.domain.split_exit_cost import account_split_exit

START = datetime(2026, 11, 27, 14, tzinfo=UTC)
TICK = timedelta(microseconds=1)
OFFSET = timezone(timedelta(hours=9))
D = Decimal
F = Fraction
OPENING = D("100")


def _at(tick: int) -> datetime:
    return START + tick * TICK


def _series(nets: Sequence[str | int]) -> tuple[RealizedTrade, ...]:
    return tuple(
        RealizedTrade(closed_at=_at(i), currency="USD", net=D(net))
        for i, net in enumerate(nets, start=1)
    )


def _report(trades: Sequence[RealizedTrade], *, initial_balance: Decimal = OPENING):
    return summarize_realized_equity(
        initial_at=START, initial_balance=initial_balance, currency="USD", trades=trades
    )


def _rounded_fraction(x: Fraction) -> Decimal:
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        return D(x.numerator) / D(x.denominator)


def _assert_oracle(initial: Decimal, trades: Sequence[RealizedTrade]) -> None:
    report = _report(trades, initial_balance=initial)
    amounts = [F(initial)]
    for t in trades:
        amounts.append(amounts[-1] + F(t.net))
    times = [START, *(t.closed_at.astimezone(UTC) for t in trades)]
    assert report.currency == "USD"
    assert tuple((p.at, F(p.balance)) for p in report.points) == tuple(
        zip(times, amounts, strict=True)
    )

    # Re-scan each full prefix rather than sharing the implementation's peak state.
    # Python's max keeps the first occurrence among exactly equal values.
    episodes = [(0, 0, F(0), F(0))]
    for trough in range(1, len(amounts)):
        peak = max(range(trough), key=amounts.__getitem__)
        if amounts[peak] > amounts[trough]:
            loss = amounts[peak] - amounts[trough]
            episodes.append((peak, trough, loss, loss / amounts[peak]))

    for point, key in ((report.max_absolute_drawdown, 2), (report.max_relative_drawdown, 3)):
        peak, trough, loss, share = max(episodes, key=lambda episode: episode[key])
        assert (point.peak_at, point.trough_at) == (times[peak], times[trough])
        assert (F(point.peak_balance), F(point.trough_balance)) == (amounts[peak], amounts[trough])
        assert F(point.amount) == loss
        assert point.fraction == _rounded_fraction(share)


@pytest.mark.parametrize("nets", [(), (0, 0), (0, 10, 0, 1)], ids=["empty", "flat", "nondeclining"])
def test_no_drawdown_keeps_initial_anchor(nets):
    trades = _series(nets)
    result = _report(trades)
    zero = Drawdown(
        peak_at=START,
        trough_at=START,
        peak_balance=D(100),
        trough_balance=D(100),
        amount=D(0),
        fraction=D(0),
    )
    assert result.max_absolute_drawdown == result.max_relative_drawdown == zero
    _assert_oracle(D(100), trades)


def test_largest_amount_and_relative_drawdown_can_be_different_episodes():
    trades = _series((-30, 230, -75, 75))
    result = _report(trades)
    assert tuple(p.balance for p in result.points) == (100, 70, 300, 225, 300)
    assert result.max_absolute_drawdown == Drawdown(
        peak_at=_at(2),
        trough_at=_at(3),
        peak_balance=D(300),
        trough_balance=D(225),
        amount=D(75),
        fraction=D(".25"),
    )
    assert result.max_relative_drawdown == Drawdown(
        peak_at=START,
        trough_at=_at(1),
        peak_balance=D(100),
        trough_balance=D(70),
        amount=D(30),
        fraction=D(".30"),
    )
    assert result.points[:3] == _report(trades[:2]).points
    _assert_oracle(D(100), trades)


def test_first_equal_peak_and_first_equal_trough_are_retained_after_recovery():
    trades = _series((0, -30, 0, 30, -30, 130, 0, -60, 0))
    result = _report(trades)
    assert (result.max_relative_drawdown.peak_at, result.max_relative_drawdown.trough_at) == (
        _at(0),
        _at(2),
    )
    assert (result.max_absolute_drawdown.peak_at, result.max_absolute_drawdown.trough_at) == (
        _at(6),
        _at(8),
    )
    assert result.max_relative_drawdown.fraction == result.max_absolute_drawdown.fraction == D(".3")
    _assert_oracle(D(100), trades)


def test_compare_ratios_exactly_before_rounding_the_winner():
    # Both displayed values are 1/3 at Decimal34, but the later loss is strictly deeper.
    trades = _series((-1, 4, "-2." + "0" * 79 + "1"))
    result = _report(trades, initial_balance=D(3))
    assert result.max_relative_drawdown.fraction == D("0." + "3" * 34)
    assert result.max_relative_drawdown.peak_at == _at(2)
    assert result.max_relative_drawdown.trough_at == _at(3)
    _assert_oracle(D(3), trades)


def test_negative_terminal_balance_allows_drawdown_above_one_without_clamping():
    trades = _series((10, -150))
    result = _report(trades, initial_balance=D(50))
    assert result.points[-1].balance == D(-90)
    assert (
        result.max_absolute_drawdown
        == result.max_relative_drawdown
        == Drawdown(
            peak_at=_at(1),
            trough_at=_at(2),
            peak_balance=D(60),
            trough_balance=D(-90),
            amount=D(150),
            fraction=D("2.5"),
        )
    )
    _assert_oracle(D(50), trades)


def test_exact_fraction_oracle_for_different_realized_series():
    rng = Random(203873)
    for length in range(1, 41):
        # Coefficients are raw signed thousandths, not sampled floats.
        trades = _series(tuple(f"{rng.randrange(-89_000, 93_000)}e-3" for _ in range(length)))
        _assert_oracle(D("89.314"), trades)


def test_offsets_normalize_to_utc_and_input_list_is_not_retained():
    src = list(_series((-2, 3)))
    offset_trades = [
        RealizedTrade(closed_at=t.closed_at.astimezone(OFFSET), currency=t.currency, net=t.net)
        for t in src
    ]
    report = summarize_realized_equity(
        initial_at=START.astimezone(OFFSET),
        initial_balance=D(100),
        currency="USD",
        trades=offset_trades,
    )
    offset_trades.clear()
    assert report == _report(src)
    assert isinstance(report.points, tuple)
    assert all(p.at.tzinfo is UTC for p in report.points)


@pytest.mark.parametrize("preexisting_flag", [False, True], ids=["clear", "already-sticky"])
def test_extreme_exact_equity_and_fraction_ignore_and_preserve_decimal_context(preexisting_flag):
    with localcontext() as ctx:
        ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax = 3, ROUND_DOWN, -9, 9
        ctx.traps[Inexact] = True
        ctx.clear_flags()
        ctx.flags[Inexact] = preexisting_flag
        before = dict(ctx.flags)
        trades = _series(("1e-512", "-2e-512"))
        result = _report(trades, initial_balance=D("1e260"))
        assert dict(ctx.flags) == before
        assert (ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax, ctx.traps[Inexact]) == (
            3,
            ROUND_DOWN,
            -9,
            9,
            True,
        )
    assert F(result.points[1].balance) == F(10) ** 260 + F(1, 10**512)
    assert F(result.points[2].balance) == F(10) ** 260 - F(1, 10**512)
    assert result.max_absolute_drawdown.amount == D("2e-512")
    assert result.max_relative_drawdown.fraction == D("2e-772")
    _assert_oracle(D("1e260"), trades)


def test_s19_dense_net_contributes_once_at_final_close_only():
    details = {
        "instrument_id": "fixture:closed",
        "currency": "USD",
        "half_spread": D("0"),
    }
    entry = SyntheticFill(
        **details,
        side="BUY",
        reference_at=_at(1),
        filled_at=_at(1),
        quantity=D("1e128"),
        reference_price=D("1e128"),
        execution_price=D("1e128"),
        fee=D("1e-128"),
    )
    sales = tuple(
        SyntheticFill(
            **details,
            side="SELL",
            reference_at=_at(i),
            filled_at=_at(i),
            quantity=D("5e127"),
            reference_price=D("2e128"),
            execution_price=D("2e128"),
            fee=D("0"),
        )
        for i in (2, 3)
    )
    closed = account_split_exit(entry, sales)
    assert F(closed.net) == F(10) ** 256 - F(1, 10**128)
    two_closes = (
        RealizedTrade(
            closed_at=closed.exits[-1].filled_at, currency=closed.entry.currency, net=closed.net
        ),
        RealizedTrade(closed_at=_at(4), currency="USD", net=D("-1e256")),
    )
    report = _report(two_closes, initial_balance=D("1e-128"))
    assert tuple((p.at, p.balance) for p in report.points) == (
        (START, D("1e-128")),
        (_at(3), D("1e256")),
        (_at(4), D(0)),
    )
    assert report.max_relative_drawdown.fraction == D(1)
    _assert_oracle(D("1e-128"), two_closes)


def test_trade_bound_accepts_1024_and_rejects_1025():
    assert MAX_TRADES == 1024
    trades = _series((1,) * (MAX_TRADES + 1))
    result = _report(trades[:-1])
    assert len(result.points) == MAX_TRADES + 1
    assert result.points[-1].balance == D(100 + MAX_TRADES)
    with pytest.raises(ValueError):
        _report(trades)


@pytest.mark.parametrize(
    "balance", [D(0), D("-1"), D("NaN"), D("Infinity"), D("1e261"), "100", 100.0, True]
)
def test_invalid_initial_balance_is_rejected(balance):
    with pytest.raises(ValueError):
        _report((), initial_balance=balance)


@pytest.mark.parametrize(
    "nets",
    [(D("NaN"),), (D("Infinity"),), (D("1e261"),), (D("1e-513"),), (1.5,), ("1",)],
    ids=["nan", "infinite", "upper-bound", "lower-bound", "float", "str"],
)
def test_invalid_trade_net_is_rejected(nets):
    with pytest.raises(ValueError):
        trades = (RealizedTrade(closed_at=_at(1), currency="USD", net=nets[0]),)
        _report(trades)


def test_missing_timezone_or_invalid_initial_currency_is_rejected():
    with pytest.raises(ValueError):
        summarize_realized_equity(
            initial_at=START.replace(tzinfo=None),
            initial_balance=D(100),
            currency="USD",
            trades=(),
        )
    with pytest.raises(ValueError):
        summarize_realized_equity(
            initial_at=START, initial_balance=D(100), currency="usd", trades=()
        )
    with pytest.raises(ValueError):
        _report((RealizedTrade(closed_at=_at(1).replace(tzinfo=None), currency="USD", net=D(1)),))


@pytest.mark.parametrize(
    ("closes", "currencies"),
    [
        ((START,), ("USD",)),
        ((_at(-1),), ("USD",)),
        ((_at(2), _at(1)), ("USD", "USD")),
        ((_at(1), _at(1).astimezone(OFFSET)), ("USD", "USD")),
        ((_at(1), _at(2)), ("USD", "EUR")),
    ],
    ids=["at-initial", "before-initial", "unsorted", "same-instant-different-offset", "mixed"],
)
def test_bad_timeline_or_currency_rejects_entire_series(closes, currencies):
    trades = tuple(
        RealizedTrade(closed_at=at, currency=currency, net=D("-1"))
        for at, currency in zip(closes, currencies, strict=True)
    )
    with pytest.raises(ValueError):
        _report(trades)


@pytest.mark.parametrize(
    "trades", ["", b"", bytearray(), (object(),)], ids=["str", "bytes", "bytes+", "row"]
)
def test_non_trade_sequences_are_not_silently_treated_as_empty(trades):
    with pytest.raises(ValueError):
        _report(trades)

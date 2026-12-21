"""Independent payoff-ratio checks for supplied, fully closed synthetic results."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Context, Decimal, Inexact, localcontext
from fractions import Fraction
from random import Random

import pytest

from autoaxe.domain.realized_equity import MAX_TRADES, RealizedTrade, summarize_realized_equity
from autoaxe.domain.realized_payoff import RealizedPayoff, summarize_realized_payoff
from autoaxe.domain.round_trip_cost import SyntheticFill
from autoaxe.domain.split_exit_cost import account_split_exit

START = datetime(2026, 11, 27, 14, tzinfo=UTC)
OFFSET = timezone(timedelta(hours=9))
D = Decimal
F = Fraction


def _at(tick: int) -> datetime:
    return START + timedelta(microseconds=tick)


def _series(nets: Sequence[str | int]) -> tuple[RealizedTrade, ...]:
    return tuple(RealizedTrade(_at(i), "USD", D(net)) for i, net in enumerate(nets, start=1))


def _payoff(trades: Sequence[RealizedTrade]) -> RealizedPayoff:
    return summarize_realized_payoff(currency="USD", trades=trades)


def _round(x: Fraction) -> Decimal:
    return Context(prec=34, rounding=ROUND_HALF_EVEN, traps=[]).divide(
        D(x.numerator), D(x.denominator)
    )


def _assert_oracle(trades: Sequence[RealizedTrade]) -> None:
    result = _payoff(trades)
    signed = [F(trade.net) for trade in trades]
    winners = [n for n in signed if n > 0]
    losers = [-n for n in signed if n < 0]
    gain, loss = sum(winners, F(0)), sum(losers, F(0))
    mean_win = gain / len(winners) if winners else None
    mean_loss = loss / len(losers) if losers else None
    payoff = mean_win / mean_loss if mean_win is not None and mean_loss is not None else None
    assert result.currency == "USD"
    assert (result.win_count, result.loss_count, result.zero_count) == (
        len(winners),
        len(losers),
        signed.count(F(0)),
    )
    assert (F(result.total_gain), F(result.total_loss), F(result.net)) == (gain, loss, sum(signed))
    assert result.average_win == (_round(mean_win) if mean_win is not None else None)
    assert result.average_loss == (_round(mean_loss) if mean_loss is not None else None)
    assert result.payoff_ratio == (_round(payoff) if payoff is not None else None)


def test_mean_payoff_excludes_break_even_and_is_not_gross_profit_factor():
    trades = _series((12, 18, -7, -5, -3, "-0.00"))
    result = _payoff(trades)
    assert result == RealizedPayoff(
        currency="USD",
        win_count=2,
        loss_count=3,
        zero_count=1,
        total_gain=D(30),
        total_loss=D(15),
        net=D(15),
        average_win=D(15),
        average_loss=D(5),
        payoff_ratio=D(3),
    )
    gross_profit_factor = F(result.total_gain) / F(result.total_loss)
    assert gross_profit_factor == 2 and result.payoff_ratio != gross_profit_factor
    _assert_oracle(trades)


@pytest.mark.parametrize(
    ("nets", "expected_win", "expected_loss"),
    [
        ((), None, None),
        ((0, "-0.00"), None, None),
        ((3, 5, 0), D(4), None),
        ((0, -3, -1), None, D(2)),
    ],
    ids=("empty", "only-break-even", "no-losses", "no-wins"),
)
def test_missing_win_or_loss_cohort_never_fabricates_a_mean_or_payoff(
    nets, expected_win, expected_loss
):
    trades = _series(nets)
    result = _payoff(trades)
    assert (result.average_win, result.average_loss, result.payoff_ratio) == (
        expected_win,
        expected_loss,
        None,
    )
    if expected_win is None:
        assert result.total_gain == 0
    if expected_loss is None:
        assert result.total_loss == 0
    _assert_oracle(trades)


def test_exact_payoff_is_rounded_once_not_a_quotient_of_displayed_means():
    trades = _series((".2", ".3", ".5", "-.25", "-.75", "-1"))
    result = _payoff(trades)
    assert result.average_win == D("0." + "3" * 34)
    assert result.average_loss == D("0." + "6" * 33 + "7")
    assert result.payoff_ratio == D(".5")
    assert Context(prec=34, rounding=ROUND_HALF_EVEN, traps=[]).divide(
        result.average_win, result.average_loss
    ) == D("0.4" + "9" * 33)
    _assert_oracle(trades)


def test_equal_amounts_can_have_a_nonunit_mean_payoff_and_zero_net():
    trades = _series((6, -1, -2, -3, 0, 0))
    result = _payoff(trades)
    assert result.net == 0
    assert result.payoff_ratio == D(3)
    _assert_oracle(trades)


def test_fraction_oracle_for_varying_counts_scales_and_signs():
    rng = Random(417215)
    for sample_size in range(1, 41):
        trades = _series(
            tuple(
                f"{rng.randrange(-97_000, 103_000)}e-{rng.randrange(2, 10)}"
                for _ in range(sample_size)
            )
        )
        _assert_oracle(trades)


@pytest.mark.parametrize("preexisting_flag", [False, True], ids=["clean", "already-sticky"])
def test_exact_extreme_sums_and_rounded_means_do_not_mutate_caller_context(preexisting_flag):
    with localcontext() as ctx:
        ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax = 3, ROUND_DOWN, -9, 9
        ctx.traps[Inexact] = True
        ctx.clear_flags()
        ctx.flags[Inexact] = preexisting_flag
        before = dict(ctx.flags)
        trades = _series(("1e260", "1e-512", "-1e-512"))
        result = _payoff(trades)
        assert dict(ctx.flags) == before
        assert (ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax, ctx.traps[Inexact]) == (
            3,
            ROUND_DOWN,
            -9,
            9,
            True,
        )
    assert F(result.total_gain) == F(10) ** 260 + F(1, 10**512)
    assert result.total_loss == D("1e-512")
    assert result.net == D("1e260")
    assert result.average_win == D("5e259")
    assert result.payoff_ratio == D("5e771")
    _assert_oracle(trades)


def test_costs_can_move_a_profitable_gross_split_exit_into_realized_loss_cohort():
    entry = SyntheticFill(
        instrument_id="fixture:payoff",
        currency="USD",
        side="BUY",
        reference_at=_at(1),
        filled_at=_at(1),
        quantity=D(3),
        reference_price=D(10),
        execution_price=D(10),
        half_spread=D(0),
        fee=D(".30"),
    )
    first = replace(
        entry,
        side="SELL",
        filled_at=_at(2),
        quantity=D(1),
        reference_price=D("10.10"),
        execution_price=D("10.10"),
        fee=D(".20"),
    )
    second = replace(first, filled_at=_at(3), quantity=D(2), fee=D(".10"))
    closed = account_split_exit(entry, (first, second))
    assert closed.execution_gross == D(".30")
    assert closed.net == D("-.30")
    trades = (
        RealizedTrade(closed.exits[-1].filled_at, closed.entry.currency, closed.net),
        RealizedTrade(_at(4), "USD", D(".60")),
    )
    payoff = _payoff(trades)
    equity = summarize_realized_equity(
        initial_at=START, initial_balance=D(30), currency="USD", trades=trades
    )
    assert (payoff.win_count, payoff.loss_count, payoff.zero_count) == (1, 1, 0)
    assert (payoff.total_gain, payoff.total_loss, payoff.payoff_ratio) == (D(".60"), D(".30"), D(2))
    assert F(equity.points[-1].balance) == F(equity.points[0].balance) + F(payoff.net)
    _assert_oracle(trades)


def test_same_instants_in_alternate_zones_produce_the_same_valid_payoff():
    trades = _series((1, 2, -6))
    offset_trades = [replace(t, closed_at=t.closed_at.astimezone(OFFSET)) for t in trades]
    assert _payoff(offset_trades) == _payoff(trades)


def test_at_most_1024_closed_trades():
    assert MAX_TRADES == 1024
    trades = _series((1, -1) * 512 + (0,))
    result = _payoff(trades[:-1])
    assert (result.win_count, result.loss_count, result.zero_count) == (512, 512, 0)
    assert result.payoff_ratio == D(1)
    with pytest.raises(ValueError):
        _payoff(trades)


@pytest.mark.parametrize(
    ("times", "currencies"),
    [
        ((_at(2), _at(1)), ("USD", "USD")),
        ((_at(1), _at(1).astimezone(OFFSET)), ("USD", "USD")),
        ((_at(1), _at(2)), ("USD", "EUR")),
    ],
    ids=("unsorted", "same-instant-different-offset", "mixed-currencies"),
)
def test_malformed_timeline_or_currency_fails_without_partial_payoff(times, currencies):
    trades = tuple(
        RealizedTrade(t, currency, D(1)) for t, currency in zip(times, currencies, strict=True)
    )
    with pytest.raises(ValueError):
        _payoff(trades)


@pytest.mark.parametrize("currency", ["", "usd", "USDD", "USD\n"])
def test_currency_is_validated_even_when_there_are_no_trades(currency):
    with pytest.raises(ValueError):
        summarize_realized_payoff(currency=currency, trades=())


@pytest.mark.parametrize("trades", ["", b"", (object(),)], ids=("str", "bytes", "invalid-row"))
def test_invalid_sequence_or_row_is_not_treated_as_a_valid_cohort(trades):
    with pytest.raises(ValueError):
        _payoff(trades)

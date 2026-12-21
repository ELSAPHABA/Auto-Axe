"""Accounting invariants for hypothetical, already completed split exits."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal, Inexact, localcontext
from fractions import Fraction
from random import Random
from typing import Literal

import pytest

from autoaxe.domain.round_trip_cost import SyntheticFill, account_round_trip
from autoaxe.domain.split_exit_cost import account_split_exit

START = datetime(2026, 11, 27, 14, tzinfo=UTC)
OFFSET = timezone(timedelta(hours=9))
D = Decimal
F = Fraction
MONEY_FIELDS = (
    "reference_gross",
    "execution_gross",
    "fee_cost",
    "spread_cost",
    "slippage_cost",
    "total_cost",
    "net",
)


def _fill(
    side: Literal["BUY", "SELL"],
    tick: int,
    quantity: str,
    reference: str,
    executed: str,
    half_spread: str,
    fee: str,
) -> SyntheticFill:
    when = START + timedelta(microseconds=tick)
    return SyntheticFill(
        instrument_id="fixture:split",
        currency="USD",
        side=side,
        reference_at=when,
        filled_at=when,
        quantity=D(quantity),
        reference_price=D(reference),
        execution_price=D(executed),
        half_spread=D(half_spread),
        fee=D(fee),
    )


BUY = _fill("BUY", 0, "5.5", "100.25", "100.37", ".15", ".72")
SALES = (
    _fill("SELL", 1, "1.25", "105.1", "104.95", ".10", ".13"),
    _fill("SELL", 2, "3", "102", "102.16", ".12", ".33"),
    _fill("SELL", 3, "1.25", "97.60", "97.52", ".05", ".21"),
)


def _assert_cashflows(entry: SyntheticFill, sales: tuple[SyntheticFill, ...]) -> None:
    # Three independently calculated cash ledgers: midpoint, bid/ask, execution.
    units = F(entry.quantity)
    mid = (
        sum(F(s.reference_price) * F(s.quantity) for s in sales) - F(entry.reference_price) * units
    )
    bid_ask = (
        sum((F(s.reference_price) - F(s.half_spread)) * F(s.quantity) for s in sales)
        - (F(entry.reference_price) + F(entry.half_spread)) * units
    )
    execution = (
        sum(F(s.execution_price) * F(s.quantity) for s in sales) - F(entry.execution_price) * units
    )
    fees = sum(F(s.fee) for s in sales) + F(entry.fee)
    cash_in = sum(F(s.execution_price) * F(s.quantity) - F(s.fee) for s in sales)
    cash_out = F(entry.execution_price) * units + F(entry.fee)
    net = cash_in - cash_out

    result = account_split_exit(entry, sales)
    assert tuple(F(getattr(result, k)) for k in MONEY_FIELDS) == (
        mid,
        execution,
        fees,
        mid - bid_ask,
        bid_ask - execution,
        mid - net,
        net,
    )


def test_unequal_sales_reconcile_signed_costs_to_cash_and_preserve_actual_fills():
    supplied = list(SALES)
    result = account_split_exit(BUY, supplied)
    supplied.clear()
    assert result.entry == BUY and result.exits == SALES
    assert result.reference_gross == D("8")
    assert result.execution_gross == D("7.5325")
    assert result.fee_cost == D("1.39")
    assert result.spread_cost == D("1.3725")
    assert result.slippage_cost == D("-.905")
    assert result.total_cost == D("1.8575")
    assert result.net == D("6.1425")
    _assert_cashflows(BUY, SALES)


def test_one_sale_matches_existing_round_trip_without_fabricating_an_exit():
    sale = replace(SALES[0], quantity=BUY.quantity)
    single = account_round_trip(BUY, sale)
    split = account_split_exit(BUY, (sale,))
    assert split.entry == single.entry and split.exits == (single.exit,)
    assert all(getattr(split, field) == getattr(single, field) for field in MONEY_FIELDS)


def test_uniform_price_repartition_is_neutral_only_while_total_fees_are_unchanged():
    single = replace(SALES[0], quantity=BUY.quantity, fee=D(".67"))
    partials = tuple(
        replace(
            leg,
            reference_price=single.reference_price,
            execution_price=single.execution_price,
            half_spread=single.half_spread,
        )
        for leg in SALES
    )
    whole = account_split_exit(BUY, [single])
    split = account_split_exit(BUY, partials)
    assert all(getattr(split, field) == getattr(whole, field) for field in MONEY_FIELDS)
    plus_fee = account_split_exit(BUY, (*partials[:-1], replace(partials[-1], fee=D(".31"))))
    assert F(plus_fee.net) == F(split.net) - F(".10")
    assert F(plus_fee.fee_cost) == F(split.fee_cost) + F(".10")
    for field in ("execution_gross", "reference_gross", "spread_cost", "slippage_cost"):
        assert getattr(plus_fee, field) == getattr(split, field)


def test_fraction_oracle_for_heterogeneous_gains_losses_and_costs():
    rng = Random(102991)

    def cents(n: int) -> str:
        return f"{n // 100}.{n % 100:02}"

    for n in range(1, 13):
        quantities = [rng.randrange(1, 500) for _ in range(n)]
        entry = _fill("BUY", 0, cents(sum(quantities)), "15.01", "15.14", ".07", ".31")
        sales = tuple(
            _fill(
                "SELL",
                i + 1,
                cents(quantity),
                cents(rng.randrange(500, 2800)),
                cents(rng.randrange(500, 2800)),
                cents(rng.randrange(60)),
                cents(rng.randrange(100)),
            )
            for i, quantity in enumerate(quantities)
        )
        _assert_cashflows(entry, sales)


def test_equivalent_timezones_and_separate_reference_times_respect_execution_order():
    equivalents = tuple(replace(s, filled_at=s.filled_at.astimezone(OFFSET)) for s in SALES)
    assert account_split_exit(BUY, SALES) == account_split_exit(BUY, equivalents)
    # An older *reference* on a later sale need not be sorted with fill times.
    sales = (*SALES[:-1], replace(SALES[-1], reference_at=START.astimezone(OFFSET)))
    _assert_cashflows(BUY, sales)


@pytest.mark.parametrize("preexisting_flag", [False, True], ids=["clear", "already-sticky"])
def test_exact_extreme_legs_do_not_depend_on_or_change_caller_context(preexisting_flag: bool):
    # All fixtures stay within S18 bounds. The arithmetic spans 384 decimal places.
    entry = _fill("BUY", 0, "1e128", "1e128", "1e128", "1e-128", "1e-128")
    exits = tuple(_fill("SELL", i, "5e127", "2e128", "2e128", "2e-128", "0") for i in (1, 2))
    with localcontext() as ctx:
        ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax = 3, ROUND_DOWN, -9, 9
        ctx.traps[Inexact] = True
        ctx.clear_flags()
        ctx.flags[Inexact] = preexisting_flag
        before = dict(ctx.flags)
        report = account_split_exit(entry, exits)
        assert dict(ctx.flags) == before
        assert (ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax, ctx.traps[Inexact]) == (
            3,
            ROUND_DOWN,
            -9,
            9,
            True,
        )
    assert F(report.net) == F(10) ** 256 - F(1, 10**128)
    _assert_cashflows(entry, exits)


def test_supported_256_leg_boundary_and_reject_257_even_when_fully_closed():
    entry = replace(BUY, quantity=D("256"))
    sales = tuple(_fill("SELL", i, "1", "103", "103.01", ".04", ".01") for i in range(1, 257))
    _assert_cashflows(entry, sales)
    too_many = (*sales, _fill("SELL", 257, "1", "103", "103.01", ".04", ".01"))
    with pytest.raises(ValueError):
        account_split_exit(replace(BUY, quantity=D("257")), too_many)


@pytest.mark.parametrize(
    ("entry", "sales"),
    [
        (BUY, ()),
        (replace(BUY, side="SELL"), SALES),
        (BUY, (SALES[0], replace(SALES[1], side="BUY"), SALES[2])),
        (BUY, (SALES[0], replace(SALES[1], instrument_id="other"), SALES[2])),
        (BUY, (SALES[0], replace(SALES[1], currency="EUR"), SALES[2])),
        (BUY, (SALES[0], SALES[2], SALES[1])),
        (BUY, (replace(SALES[0], reference_at=START, filled_at=START), *SALES[1:])),
        (
            BUY,
            (
                SALES[0],
                replace(
                    SALES[1], reference_at=START, filled_at=SALES[0].filled_at.astimezone(OFFSET)
                ),
                SALES[2],
            ),
        ),
        (BUY, (*SALES[:-1], replace(SALES[-1], quantity=D("1.2499999999999999999999999999")))),
        (BUY, (*SALES[:-1], replace(SALES[-1], quantity=D("1.2500000000000000000000000001")))),
        (BUY, (replace(SALES[0], quantity=D("6")), *SALES[1:])),
    ],
    ids=(
        "empty",
        "not-buy",
        "not-sell",
        "instrument",
        "currency",
        "unsorted",
        "at-entry",
        "same-instant-different-offset",
        "small-shortfall",
        "small-excess",
        "early-oversell",
    ),
)
def test_invalid_split_is_rejected_without_a_result(entry, sales):
    with localcontext() as ctx:
        ctx.prec = 3
        with pytest.raises(ValueError):
            account_split_exit(entry, sales)

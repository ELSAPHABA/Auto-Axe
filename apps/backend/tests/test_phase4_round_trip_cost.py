"""Pure reconciliation of explicit, synthetic round-trip fill pairs."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal, Inexact, localcontext
from typing import Literal

import pytest

from autoaxe.domain.round_trip_cost import SyntheticFill, account_round_trip

BUY_AT = datetime(2026, 11, 27, 15, tzinfo=UTC)
SELL_AT = BUY_AT + timedelta(minutes=5)
TICK = timedelta(microseconds=1)
OFFSET = timezone(timedelta(hours=9))
MONEY = Decimal


def _fill(
    side: Literal["BUY", "SELL"],
    reference: str,
    executed: str,
    *,
    quantity: str = "2.5",
    half_spread: str = "0",
    fee: str = "0",
) -> SyntheticFill:
    filled_at = BUY_AT if side == "BUY" else SELL_AT
    return SyntheticFill(
        instrument_id="fixture:ABC:equity",
        currency="USD",
        side=side,
        reference_at=filled_at,
        filled_at=filled_at,
        quantity=MONEY(quantity),
        reference_price=MONEY(reference),
        execution_price=MONEY(executed),
        half_spread=MONEY(half_spread),
        fee=MONEY(fee),
    )


BUY = _fill("BUY", "100.20", "100.51", half_spread="0.11", fee="0.29")
SELL = _fill("SELL", "104.40", "103.92", half_spread="0.18", fee="0.41")


def test_asymmetric_costs_match_independent_hypothetical_cashflow_without_double_counting():
    result = account_round_trip(BUY, SELL)

    assert result.entry == BUY and result.exit == SELL
    assert result.reference_gross == MONEY("10.5")
    assert result.execution_gross == MONEY("8.525")
    # Two half-spreads totalling 0.29 per unit; adverse residuals 0.20 and 0.30.
    assert result.spread_cost == MONEY("0.725")
    assert result.slippage_cost == MONEY("1.25")
    assert result.fee_cost == MONEY("0.70")
    assert result.total_cost == MONEY("2.675")
    # Synthetic entry outflow includes its fee; exit proceeds are net of its fee.
    assert result.net == MONEY("-251.565") + MONEY("259.39") == MONEY("7.825")
    assert result.net == result.execution_gross - result.fee_cost
    assert result.net == result.reference_gross - result.total_cost


def test_mixed_favorable_and_adverse_residuals_make_a_costed_break_even_loss():
    buy = _fill("BUY", "10", "10.03", quantity="3.125", half_spread="0.05", fee="0.007")
    sell = _fill("SELL", "10", "9.93", quantity="3.125", half_spread="0.06", fee="0.019")

    result = account_round_trip(buy, sell)
    assert result.reference_gross == 0
    assert result.execution_gross == MONEY("-0.3125")
    assert result.spread_cost == MONEY("0.34375")
    # The buy beat the spread-adjusted reference by 0.02; the sell lost 0.01.
    assert result.slippage_cost == MONEY("-0.03125")
    assert result.fee_cost == MONEY("0.026")
    assert result.total_cost == MONEY("0.3385")
    assert result.net == MONEY("-0.3385")


def test_total_cost_can_be_negative_when_provided_fills_improve_on_both_references():
    buy = _fill("BUY", "10", "9.99", quantity="2", half_spread="0.02", fee="0.004")
    sell = _fill("SELL", "10", "10.04", quantity="2", half_spread="0.04", fee="0.006")

    result = account_round_trip(buy, sell)
    assert result.reference_gross == 0
    assert result.execution_gross == MONEY("0.10")
    assert result.spread_cost == MONEY("0.12")
    assert result.slippage_cost == MONEY("-0.22")
    assert result.fee_cost == MONEY("0.01")
    assert result.total_cost == MONEY("-0.09")
    assert result.net == MONEY("0.09")


def test_zero_friction_keeps_a_negative_gross_negative_and_exact():
    buy = _fill("BUY", "200", "200", quantity="1.25")
    sell = _fill("SELL", "180", "180", quantity="1.250")

    result = account_round_trip(buy, sell)
    assert result.reference_gross == result.execution_gross == result.net == MONEY("-25")
    assert result.spread_cost == result.slippage_cost == result.fee_cost == result.total_cost == 0


@pytest.mark.parametrize("caller_inexact", [False, True], ids=["clear-flag", "sticky-flag"])
def test_exact_amounts_at_supported_decimal_range_ignore_caller_rounding_and_limits(
    caller_inexact: bool,
):
    # This is an arithmetic bound witness, not a meaningful hypothetical trade size.
    # 10**256 less 10**-128 requires all 384 nines, not a rounded 10**256.
    expected_net = MONEY("9" * 256 + "." + "9" * 128)

    with localcontext() as context:
        context.prec = 3
        context.rounding = ROUND_DOWN
        context.Emax = 9
        context.Emin = -9
        context.traps[Inexact] = True
        # Flags are sticky: localcontext() copies prior work, including an existing Inexact.
        context.clear_flags()
        context.flags[Inexact] = caller_inexact
        original_flags, original_traps = dict(context.flags), dict(context.traps)
        buy = _fill("BUY", "1e128", "1e128", quantity="1e128", half_spread="1e-128", fee="1e-128")
        sell = _fill("SELL", "2e128", "2e128", quantity="1e128", half_spread="2e-128")
        result = account_round_trip(buy, sell)
        assert (context.prec, context.rounding) == (3, ROUND_DOWN)
        assert (context.Emin, context.Emax) == (-9, 9)
        assert dict(context.traps) == original_traps
        assert dict(context.flags) == original_flags

    assert result.reference_gross == result.execution_gross == MONEY("1e256")
    assert result.spread_cost == MONEY("3")
    assert result.slippage_cost == MONEY("-3")
    assert result.fee_cost == result.total_cost == MONEY("1e-128")
    assert result.net == expected_net


def test_equivalent_aware_timestamps_normalize_and_a_single_tick_later_is_valid():
    bought = replace(
        BUY,
        reference_at=BUY_AT.astimezone(OFFSET),
        filled_at=BUY_AT.astimezone(OFFSET),
    )
    earlier_sell = replace(SELL, reference_at=BUY_AT, filled_at=BUY_AT + TICK)
    equivalent_sell = replace(earlier_sell, filled_at=(BUY_AT + TICK).astimezone(OFFSET))

    result = account_round_trip(bought, equivalent_sell)
    assert result == account_round_trip(BUY, earlier_sell)
    assert result.entry.reference_at.tzinfo is UTC
    assert result.entry.filled_at.tzinfo is UTC
    assert result.exit.filled_at.tzinfo is UTC
    assert result.exit.reference_at == BUY_AT
    assert result.exit.filled_at == BUY_AT + TICK


@pytest.mark.parametrize(
    ("entry", "exit_fill", "message"),
    [
        (BUY, replace(SELL, side="BUY"), "BUY then SELL"),
        (replace(BUY, side="SELL"), replace(SELL, side="BUY"), "BUY then SELL"),
        (
            BUY,
            replace(SELL, reference_at=BUY_AT, filled_at=BUY_AT.astimezone(OFFSET)),
            "exit must follow entry",
        ),
        (
            BUY,
            replace(SELL, reference_at=BUY_AT - TICK, filled_at=BUY_AT - TICK),
            "exit must follow entry",
        ),
        (BUY, replace(SELL, instrument_id="fixture:DEF:equity"), "instrument or currency differs"),
        (BUY, replace(SELL, currency="EUR"), "instrument or currency differs"),
        (BUY, replace(SELL, quantity=MONEY("2.499")), "quantities differ"),
    ],
    ids=("same-side", "reversed", "same-instant-offset", "retrograde", "symbol", "currency", "qty"),
)
def test_round_trip_does_not_pair_unmatched_or_unordered_legs(
    entry: SyntheticFill, exit_fill: SyntheticFill, message: str
):
    with pytest.raises(ValueError, match=message):
        account_round_trip(entry, exit_fill)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("reference_at", BUY_AT.replace(tzinfo=None), "timezone-aware"),
        ("filled_at", BUY_AT.replace(tzinfo=None), "timezone-aware"),
        ("reference_at", (BUY_AT + TICK).astimezone(OFFSET), "reference after fill"),
        ("instrument_id", "invalid fixture id", "invalid fixture instrument"),
        ("currency", "USDX", "invalid fixture currency"),
        ("side", "HOLD", "fill side must be BUY or SELL"),
        ("quantity", MONEY("0"), "quantity must be positive"),
        ("reference_price", MONEY("-1"), "reference_price must be positive"),
        ("execution_price", MONEY("0"), "execution_price must be positive"),
        ("half_spread", MONEY("-0.01"), "half_spread must be nonnegative"),
        ("fee", MONEY("-0.01"), "fee must be nonnegative"),
        ("half_spread", MONEY("100.20"), "half-spread must be below reference price"),
        ("half_spread", MONEY("100.21"), "half-spread must be below reference price"),
        ("quantity", "2.5", "quantity must be a finite Decimal"),
        ("reference_price", 100.2, "reference_price must be a finite Decimal"),
        ("execution_price", MONEY("NaN"), "execution_price must be a finite Decimal"),
        ("fee", MONEY("Infinity"), "fee must be a finite Decimal"),
        ("half_spread", MONEY("sNaN"), "half_spread must be a finite Decimal"),
        ("fee", MONEY("1e-129"), "fee exceeds fixture decimal bounds"),
        ("execution_price", MONEY("1e129"), "execution_price exceeds fixture decimal bounds"),
        ("quantity", MONEY("1" * 129), "quantity exceeds fixture decimal bounds"),
    ],
)
def test_fill_rejects_invalid_clock_or_decimal_data(field: str, value: object, message: str):
    with pytest.raises(ValueError, match=message):
        replace(BUY, **{field: value})


def test_admitted_decimal_bounds_are_closed_under_reconstructing_the_same_fills():
    for quantity in ("1e128", "1e-128", "9" * 127 + "0"):
        buy = _fill("BUY", "1e128", "1e128", quantity=quantity, fee="1e-128")
        sell = _fill("SELL", "2e128", "2e128", quantity=quantity)
        equivalent_buy = replace(buy, reference_at=buy.reference_at.astimezone(OFFSET))
        equivalent_sell = replace(sell)

        assert equivalent_buy == buy and equivalent_sell == sell
        assert account_round_trip(equivalent_buy, equivalent_sell) == account_round_trip(buy, sell)

"""Exact attribution on supplied, fully closed synthetic long positions with split exits."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    Inexact,
    InvalidOperation,
    Overflow,
    localcontext,
)
from itertools import islice

from autoaxe.domain.round_trip_cost import SyntheticFill

MAX_EXIT_LEGS = 256


@dataclass(frozen=True)
class SplitExitCost:
    """Completed fixture fills in their original order and total quote-currency amounts."""

    entry: SyntheticFill
    exits: tuple[SyntheticFill, ...]
    reference_gross: Decimal
    execution_gross: Decimal
    fee_cost: Decimal
    spread_cost: Decimal
    slippage_cost: Decimal
    total_cost: Decimal
    net: Decimal


def account_split_exit(entry: SyntheticFill, exits: Sequence[SyntheticFill]) -> SplitExitCost:
    """Account for one supplied BUY and 1–256 supplied SELLs; never select or create fills."""
    if not isinstance(entry, SyntheticFill) or entry.side != "BUY":
        raise ValueError("split exit requires one completed synthetic BUY")
    if not isinstance(exits, Sequence):
        raise ValueError("split exits must be an ordered sequence")
    legs = tuple(islice(exits, MAX_EXIT_LEGS + 1))
    if not 1 <= len(legs) <= MAX_EXIT_LEGS:
        raise ValueError(f"split exit requires 1 to {MAX_EXIT_LEGS} SELL fills")

    # The S18 fixture bound needs at most 255 fractional and 129 integer places
    # per input. Sums of 256 two-factor products add at most three integer
    # places; 1024 digits suffice. Never round to a mean price or prorate fees.
    with localcontext(
        Context(
            prec=1024,
            rounding=ROUND_HALF_EVEN,
            Emin=-999_999,
            Emax=999_999,
            traps=[Inexact, InvalidOperation, Overflow],
        )
    ):
        remaining = entry.quantity
        reference_gross = -(entry.reference_price * entry.quantity)
        execution_gross = -(entry.execution_price * entry.quantity)
        spread_cost = entry.half_spread * entry.quantity
        buy_slippage = entry.execution_price - entry.reference_price - entry.half_spread
        slippage_cost = buy_slippage * entry.quantity
        fee_cost = entry.fee
        previous_at = entry.filled_at
        for leg in legs:
            if not isinstance(leg, SyntheticFill) or leg.side != "SELL":
                raise ValueError("split exit requires completed synthetic SELL fills")
            if (leg.instrument_id, leg.currency) != (entry.instrument_id, entry.currency):
                raise ValueError("split exit instrument or currency differs")
            if leg.filled_at <= previous_at:
                raise ValueError("split exit fill times must strictly increase after entry")
            if leg.quantity > remaining:
                raise ValueError("split exit quantities exceed entry quantity")

            remaining -= leg.quantity
            previous_at = leg.filled_at
            reference_gross += leg.reference_price * leg.quantity
            execution_gross += leg.execution_price * leg.quantity
            spread_cost += leg.half_spread * leg.quantity
            sell_slippage = leg.reference_price - leg.execution_price - leg.half_spread
            slippage_cost += sell_slippage * leg.quantity
            fee_cost += leg.fee

        if remaining:
            raise ValueError("split exits do not fully close the entry quantity")

        return SplitExitCost(
            entry=entry,
            exits=legs,
            reference_gross=reference_gross,
            execution_gross=execution_gross,
            fee_cost=fee_cost,
            spread_cost=spread_cost,
            slippage_cost=slippage_cost,
            total_cost=fee_cost + spread_cost + slippage_cost,
            # Supplied execution prices already include spread and slippage.
            net=execution_gross - fee_cost,
        )

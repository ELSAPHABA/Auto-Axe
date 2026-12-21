"""Exact attribution of costs on supplied, completed synthetic long round trips."""

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    Inexact,
    InvalidOperation,
    Overflow,
    localcontext,
)
from typing import Literal

from autoaxe.domain.types import decimal_string, utc_datetime


def _amount(value: Decimal, name: str, *, allow_zero: bool) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")
    try:
        decimal_string(value)
    except ValueError as exc:
        raise ValueError(f"{name} exceeds fixture decimal bounds") from exc
    if value < 0 or (not allow_zero and value.is_zero()):
        sign = "nonnegative" if allow_zero else "positive"
        raise ValueError(f"{name} must be {sign}")
    # Retain the admitted representation: flattening 1E+128, for example,
    # creates a 129-character Decimal that no longer satisfies the input bound.
    return Decimal(0) if value.is_zero() else value


@dataclass(frozen=True)
class SyntheticFill:
    """A completed fixture leg; no execution, quote selection, or cost estimate.

    The midpoint reference was stated to be known at reference_at in the
    fixture. Half-spread is in quote currency per unit; fee is total quote
    currency for this leg, not a rate. Execution price already reflects both
    spread and slippage. No quote staleness or external data is verified.
    """

    instrument_id: str
    currency: str
    side: Literal["BUY", "SELL"]
    reference_at: datetime
    filled_at: datetime
    quantity: Decimal
    reference_price: Decimal
    execution_price: Decimal
    half_spread: Decimal
    fee: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_.:-]{1,128}", self.instrument_id
        ):
            raise ValueError("invalid fixture instrument")
        if not isinstance(self.currency, str) or not re.fullmatch(r"[A-Z]{3}", self.currency):
            raise ValueError("invalid fixture currency")
        if self.side not in ("BUY", "SELL"):
            raise ValueError("fill side must be BUY or SELL")
        if not isinstance(self.reference_at, datetime) or not isinstance(self.filled_at, datetime):
            raise ValueError("timezone-aware fixture timestamps required")
        reference_at, filled_at = utc_datetime(self.reference_at), utc_datetime(self.filled_at)
        if reference_at > filled_at:
            raise ValueError("fixture reference after fill")
        object.__setattr__(self, "reference_at", reference_at)
        object.__setattr__(self, "filled_at", filled_at)

        for name in ("quantity", "reference_price", "execution_price", "half_spread", "fee"):
            object.__setattr__(
                self,
                name,
                _amount(getattr(self, name), name, allow_zero=name in ("half_spread", "fee")),
            )
        if self.half_spread >= self.reference_price:
            raise ValueError("half-spread must be below reference price")


@dataclass(frozen=True)
class RoundTripCost:
    """Exact quote-currency amounts; negative slippage is price improvement."""

    entry: SyntheticFill
    exit: SyntheticFill
    reference_gross: Decimal
    execution_gross: Decimal
    fee_cost: Decimal
    spread_cost: Decimal
    slippage_cost: Decimal
    total_cost: Decimal
    net: Decimal


def account_round_trip(entry: SyntheticFill, exit: SyntheticFill) -> RoundTripCost:
    """Attribute costs on a matched synthetic buy-then-sell, entirely offline."""
    if not isinstance(entry, SyntheticFill) or not isinstance(exit, SyntheticFill):
        raise ValueError("round trip requires completed synthetic fills")
    if (entry.side, exit.side) != ("BUY", "SELL"):
        raise ValueError("round trip requires BUY then SELL")
    if entry.filled_at >= exit.filled_at:
        raise ValueError("exit must follow entry")
    if (entry.instrument_id, entry.currency) != (exit.instrument_id, exit.currency):
        raise ValueError("round trip instrument or currency differs")
    if entry.quantity != exit.quantity:
        raise ValueError("round trip quantities differ")

    # The decimal_string bounds imply at most 255 fractional digits and at
    # most 129 integer digits per input. Even after opposite-scale differences,
    # two-factor products and the final sums, 1024 digits suffice without
    # rounding. Trap an inexact result rather than silently losing precision.
    with localcontext(
        Context(
            prec=1024,
            rounding=ROUND_HALF_EVEN,
            Emin=-999_999,
            Emax=999_999,
            traps=[Inexact, InvalidOperation, Overflow],
        )
    ):
        qty = entry.quantity
        reference_gross = (exit.reference_price - entry.reference_price) * qty
        execution_gross = (exit.execution_price - entry.execution_price) * qty
        fee_cost = entry.fee + exit.fee
        spread_cost = (entry.half_spread + exit.half_spread) * qty
        buy_slippage = entry.execution_price - entry.reference_price - entry.half_spread
        sell_slippage = exit.reference_price - exit.execution_price - exit.half_spread
        slippage_cost = (buy_slippage + sell_slippage) * qty
        return RoundTripCost(
            entry=entry,
            exit=exit,
            reference_gross=reference_gross,
            execution_gross=execution_gross,
            fee_cost=fee_cost,
            spread_cost=spread_cost,
            slippage_cost=slippage_cost,
            total_cost=fee_cost + spread_cost + slippage_cost,
            # Spread and slippage were already realized in the supplied fills.
            net=execution_gross - fee_cost,
        )

"""Summarize payoff from supplied, already-net synthetic closed-trade results."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    Inexact,
    InvalidOperation,
    Overflow,
)
from itertools import islice

from autoaxe.domain.realized_equity import MAX_TRADES, RealizedTrade


@dataclass(frozen=True)
class RealizedPayoff:
    """Exact quote-currency totals and Decimal34 means and payoff ratio."""

    currency: str
    win_count: int
    loss_count: int
    zero_count: int
    total_gain: Decimal
    total_loss: Decimal
    net: Decimal
    average_win: Decimal | None
    average_loss: Decimal | None
    payoff_ratio: Decimal | None


def summarize_realized_payoff(*, currency: str, trades: Sequence[RealizedTrade]) -> RealizedPayoff:
    """Report mean positive net / mean absolute negative net, not profit factor.

    Zero results count separately and enter neither mean. A missing side gives
    no corresponding mean or payoff ratio. Input times are the fixture's
    supplied UTC-normalized closes; nothing is sorted, revalued, or executed.
    """
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("invalid fixture currency")
    if not isinstance(trades, Sequence) or isinstance(trades, str | bytes | bytearray):
        raise ValueError("trades must be an ordered sequence")

    # S20 admits adjusted exponents up to 260 and exponents down to -512.
    # Even summing 1024 such amounts and multiplying by a cohort size
    # remains below 800 digits. Trap unexpected inexactness in all totals.
    exact = Context(
        prec=1024,
        rounding=ROUND_HALF_EVEN,
        Emin=-999_999,
        Emax=999_999,
        clamp=0,
        flags=[],
        traps=[Inexact, InvalidOperation, Overflow],
    )
    total_gain = total_loss = Decimal(0)
    win_count = loss_count = zero_count = 0
    previous_at: datetime | None = None
    for index, trade in enumerate(islice(trades, MAX_TRADES + 1)):
        if index == MAX_TRADES:
            raise ValueError(f"at most {MAX_TRADES} realized trades are supported")
        if not isinstance(trade, RealizedTrade):
            raise ValueError("realized payoff requires completed synthetic trade results")
        if trade.currency != currency:
            raise ValueError("trade currency differs from report currency")
        if previous_at is not None and trade.closed_at <= previous_at:
            raise ValueError("realized trade close times must strictly increase")
        previous_at = trade.closed_at
        if trade.net.is_zero():
            zero_count += 1
        elif trade.net.is_signed():
            loss_count += 1
            total_loss = exact.add(total_loss, trade.net.copy_abs())
        else:
            win_count += 1
            total_gain = exact.add(total_gain, trade.net)

    report = Context(
        prec=34,
        rounding=ROUND_HALF_EVEN,
        Emin=-999_999,
        Emax=999_999,
        clamp=0,
        flags=[],
        traps=[DivisionByZero, InvalidOperation, Overflow],
    )
    average_win = report.divide(total_gain, Decimal(win_count)) if win_count else None
    average_loss = report.divide(total_loss, Decimal(loss_count)) if loss_count else None
    payoff_ratio = None
    if win_count and loss_count:
        # Divide exact cohort-scaled totals, not the already rounded means.
        numerator = exact.multiply(total_gain, Decimal(loss_count))
        denominator = exact.multiply(total_loss, Decimal(win_count))
        payoff_ratio = report.divide(numerator, denominator)

    return RealizedPayoff(
        currency=currency,
        win_count=win_count,
        loss_count=loss_count,
        zero_count=zero_count,
        total_gain=total_gain,
        total_loss=total_loss,
        net=exact.subtract(total_gain, total_loss),
        average_win=average_win,
        average_loss=average_loss,
        payoff_ratio=payoff_ratio,
    )

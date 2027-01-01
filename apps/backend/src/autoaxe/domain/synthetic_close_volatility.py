"""Offline synthetic realized close volatility, not a forecast or trading decision.

Use the latest declared 21 reviewed close slots, with 20 simple unitless
close returns and sample variance. Annualization is the fixed convention
252 times daily variance, not an observed one-year horizon or a prediction.
All knowledge and source admission is the actual S84 close result.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise

from autoaxe.domain.synthetic_close_bands import _rational_root, _support
from autoaxe.domain.synthetic_close_indicators import (
    CloseIndicatorEvidence,
    MetricStatus,
    SyntheticCloseIndicators,
    derive_synthetic_close_indicators,
)
from autoaxe.domain.synthetic_weekly_sharpe import _decimal, _report_context, _sqrt34
from autoaxe.domain.weekly_preprocessing import PriceBasis
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.domain.workflow_calendar import XNYS_VERSION

_RETURN_COUNT = 20
_ANNUALIZATION_SESSIONS = 252
_State = tuple[MetricStatus, str | None]


@dataclass(frozen=True)
class CloseVolatilityReturn:
    """One adjacent scheduled close pair; later complete pairs may be known after a gap."""

    session: date
    previous_session: date
    status: MetricStatus
    reason: str | None
    return_exact: Fraction | None
    return_ratio: Decimal | None


@dataclass(frozen=True)
class SyntheticCloseVolatility:
    """Moments use unitless returns; volatility is in percentage points.

    Exact roots are absent for irrational volatility even when AVAILABLE.
    No aggregate is produced without all 20 required adjacent returns.
    """

    close_indicators: SyntheticCloseIndicators
    period: int
    annualization_sessions: int
    status: MetricStatus
    reason: str | None
    required_sessions: tuple[date, ...]
    returns: tuple[CloseVolatilityReturn, ...]
    mean_return_exact: Fraction | None
    mean_return_ratio: Decimal | None
    sample_variance_exact: Fraction | None
    sample_variance: Decimal | None
    annualized_variance_exact: Fraction | None
    annualized_variance: Decimal | None
    daily_volatility_percent_exact: Fraction | None
    daily_volatility_percent: Decimal | None
    annualized_volatility_percent_exact: Fraction | None
    annualized_volatility_percent: Decimal | None


def _view(value: Fraction | None) -> Decimal | None:
    return _decimal(value, _report_context()) if value is not None else None


def _returns(
    points: tuple[CloseIndicatorEvidence, ...], gate: _State | None
) -> tuple[CloseVolatilityReturn, ...]:
    results = []
    for previous, current in pairwise(points):
        exact = None
        if gate is not None:
            state = gate
        elif current.status != "AVAILABLE":
            state = ("UNKNOWN", "current_close_unavailable")
        elif previous.status != "AVAILABLE":
            state = ("UNKNOWN", "prior_close_unavailable")
        else:
            if current.fix is None or previous.fix is None:
                raise ValueError("inconsistent available synthetic close proof")
            state = ("AVAILABLE", None)
            exact = Fraction(current.fix.price) / Fraction(previous.fix.price) - 1
        results.append(
            CloseVolatilityReturn(current.session, previous.session, *state, exact, _view(exact))
        )
    return tuple(results)


def _volatility(variance: Fraction | None) -> tuple[Fraction | None, Decimal | None]:
    if variance is None:
        return None, None
    # Scale the exact squared ratio, not an already rounded standard
    # deviation. _sqrt34 rounds once using exact integer midpoint checks.
    square = 10000 * variance
    return _rational_root(square), _sqrt34(square, negative=False)


def derive_synthetic_close_volatility(
    *,
    basis: PriceBasis,
    seed_start: date,
    target_session: date,
    as_of: datetime,
    rows: tuple[PriceFix, ...],
    calendar_version: str = XNYS_VERSION,
) -> SyntheticCloseVolatility:
    """Derive 20-return sample volatility from one actual S84 close evidence result.

    Older missing slots outside the required suffix do not block the
    aggregate, but all admission validation remains exactly S84. There is
    no gap bridging, log return, implicit history or source fallback.
    """
    source = derive_synthetic_close_indicators(
        basis=basis,
        seed_start=seed_start,
        target_session=target_session,
        as_of=as_of,
        rows=rows,
        calendar_version=calendar_version,
    )
    history = source.history
    gate = None
    if not history or (
        source.target_close_at is not None and source.as_of < source.target_close_at
    ):
        gate = source.rsi14.status, source.rsi14.reason
    points = history[-(_RETURN_COUNT + 1) :]
    state = _support(points, _RETURN_COUNT + 1, gate)
    returns = _returns(points, gate)

    mean = variance = annualized_variance = None
    if state[0] == "AVAILABLE":
        ratios = tuple(item.return_exact for item in returns if item.return_exact is not None)
        if len(ratios) != _RETURN_COUNT:
            raise ValueError("inconsistent available synthetic return suffix")
        mean = sum(ratios, Fraction(0)) / _RETURN_COUNT
        variance = sum(((ratio - mean) ** 2 for ratio in ratios), Fraction(0)) / (_RETURN_COUNT - 1)
        annualized_variance = _ANNUALIZATION_SESSIONS * variance
    return SyntheticCloseVolatility(
        source,
        _RETURN_COUNT,
        _ANNUALIZATION_SESSIONS,
        *state,
        tuple(point.session for point in points),
        returns,
        mean,
        _view(mean),
        variance,
        _view(variance),
        annualized_variance,
        _view(annualized_variance),
        *_volatility(variance),
        *_volatility(annualized_variance),
    )

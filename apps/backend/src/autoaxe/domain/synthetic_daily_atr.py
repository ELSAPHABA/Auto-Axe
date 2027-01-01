"""Coherent offline synthetic daily OHLC proof and Wilder ATR14.

The caller pins one source, one exact price basis and a declared reviewed
XNYS regular-session history. No provider, per-field merge, substitution,
implicit seed, graph execution or order is inferred from these fixtures.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
from typing import Literal

from autoaxe.domain.synthetic_bar_admission import _utc
from autoaxe.domain.synthetic_bar_touch import _price
from autoaxe.domain.synthetic_close_indicators import (
    _FIRST_REVIEWED,
    _LAST_REVIEWED,
    _MAX_REVISION,
    MAX_CIVIL_SPAN,
    MAX_SESSIONS,
    MetricStatus,
    _text,
)
from autoaxe.domain.synthetic_weekly_sharpe import _decimal, _report_context
from autoaxe.domain.weekly_dataset import MAX_DATASET_ROWS
from autoaxe.domain.weekly_preprocessing import PriceBasis
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

_State = tuple[MetricStatus, str | None]
_Schedule = tuple[tuple[date, datetime, datetime], ...]


@dataclass(frozen=True)
class SyntheticDailyBarRevision:
    """One indivisible fixture revision; payload is checked only when relevant and visible."""

    source_id: str
    series_id: str
    ref: str
    revision: int
    start_at: datetime
    end_at: datetime
    available_at: datetime
    ingested_at: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    currency: str
    adjustment: str
    generation: str
    final: bool


@dataclass(frozen=True)
class DailyBarEvidence:
    """A scheduled exact bar, with any selected nonfinal/wrong-basis bar diagnostic only."""

    session: date
    start_at: datetime
    end_at: datetime
    bar: SyntheticDailyBarRevision | None
    status: Literal["AVAILABLE", "UNKNOWN"]
    reason: str | None


@dataclass(frozen=True)
class TrueRangeEvidence:
    """True range of one adjacent scheduled pair, in price units, not a return."""

    session: date
    previous_session: date | None
    status: MetricStatus
    reason: str | None
    value_exact: Fraction | None
    value: Decimal | None


@dataclass(frozen=True)
class ATRValue:
    """Exact Wilder average true range, with a once-rounded Decimal34 price-unit view."""

    period: int
    status: MetricStatus
    reason: str | None
    value_exact: Fraction | None
    value: Decimal | None
    required_sessions: tuple[date, ...]


@dataclass(frozen=True)
class SyntheticDailyATR:
    source_id: str
    basis: PriceBasis
    calendar_version: str
    seed_start: date
    target_session: date
    as_of: datetime
    target_close_at: datetime | None
    history: tuple[DailyBarEvidence, ...]
    true_ranges: tuple[TrueRangeEvidence, ...]
    atr14: ATRValue


def _native_visible(
    row: SyntheticDailyBarRevision,
    start_at: datetime,
    end_at: datetime,
    available_at: datetime,
    ingested_at: datetime,
) -> SyntheticDailyBarRevision:
    if (
        type(row.revision) is not int
        or not 1 <= row.revision <= _MAX_REVISION
        or type(row.final) is not bool
        or end_at > min(available_at, ingested_at)
    ):
        raise ValueError("invalid visible synthetic daily bar revision")
    for identity in (
        row.source_id,
        row.series_id,
        row.ref,
        row.currency,
        row.adjustment,
        row.generation,
    ):
        _text(identity)
    prices = (row.open, row.high, row.low, row.close)
    if any(type(price) is not Decimal for price in prices):
        raise ValueError("visible synthetic daily OHLC requires native Decimal")
    opening, high, low, close = (
        _price(price, name)
        for price, name in zip(prices, ("open", "high", "low", "close"), strict=True)
    )
    if not (low <= opening <= high and low <= close <= high):
        raise ValueError("inconsistent visible synthetic daily OHLC")
    # Copy only native declared fields; retain the complete coherent OHLC
    # even if diagnostic, with no hidden subclass fields or clock aliases.
    return SyntheticDailyBarRevision(
        row.source_id,
        row.series_id,
        row.ref,
        row.revision,
        start_at,
        end_at,
        available_at,
        ingested_at,
        opening,
        high,
        low,
        close,
        row.currency,
        row.adjustment,
        row.generation,
        row.final,
    )


def _history(
    source_id: str,
    basis: PriceBasis,
    schedule: _Schedule,
    cut: datetime,
    rows: tuple[SyntheticDailyBarRevision, ...],
) -> tuple[DailyBarEvidence, ...]:
    starts = {end_at: start_at for _, start_at, end_at in schedule}
    visible: dict[datetime, dict[int, SyntheticDailyBarRevision]] = {
        end_at: {} for end_at in starts
    }
    for row in rows:
        if row.source_id != source_id or row.series_id != basis[0]:
            continue
        end_at = _utc(row.end_at)
        if end_at not in starts:
            continue
        start_at = _utc(row.start_at)
        if start_at != starts[end_at]:
            continue
        # Independent UTC comparisons precede every payload read. Repeated
        # DST wall clocks may otherwise compare equal on the same zone.
        available_at = _utc(row.available_at)
        if available_at > cut:
            continue
        ingested_at = _utc(row.ingested_at)
        if ingested_at > cut:
            continue
        proof = _native_visible(row, start_at, end_at, available_at, ingested_at)
        revisions = visible[end_at]
        prior = revisions.get(proof.revision)
        if prior is not None and prior != proof:
            raise ValueError("conflicting visible synthetic daily bar revisions")
        revisions[proof.revision] = proof

    points: list[DailyBarEvidence] = []
    for day, start_at, end_at in schedule:
        revisions = visible[end_at]
        bar = revisions[max(revisions)] if revisions else None
        reason = (
            "no_visible_bar"
            if bar is None
            else "not_final"
            if not bar.final
            else "price_basis_mismatch"
            if (bar.series_id, bar.currency, bar.adjustment, bar.generation) != basis
            else None
        )
        points.append(
            DailyBarEvidence(
                day, start_at, end_at, bar, "AVAILABLE" if reason is None else "UNKNOWN", reason
            )
        )
    return tuple(points)


def _true_ranges(
    history: tuple[DailyBarEvidence, ...], gate: _State | None
) -> tuple[TrueRangeEvidence, ...]:
    if not history:
        return ()
    first = gate if gate is not None else ("WARMUP", "no_declared_prior_close")
    results = [TrueRangeEvidence(history[0].session, None, *first, None, None)]
    for previous, current in pairwise(history):
        exact = None
        if gate is not None:
            state = gate
        elif current.status != "AVAILABLE":
            state = ("UNKNOWN", "current_bar_unavailable")
        elif previous.status != "AVAILABLE":
            state = ("UNKNOWN", "prior_bar_unavailable")
        else:
            if current.bar is None or previous.bar is None:
                raise ValueError("inconsistent available synthetic daily bar proof")
            high, low, prior = (
                Fraction(current.bar.high),
                Fraction(current.bar.low),
                Fraction(previous.bar.close),
            )
            exact = max(high - low, abs(high - prior), abs(low - prior))
            state = ("AVAILABLE", None)
        results.append(
            TrueRangeEvidence(
                current.session,
                previous.session,
                *state,
                exact,
                _decimal(exact, _report_context()) if exact is not None else None,
            )
        )
    return tuple(results)


def _atr(ranges: tuple[TrueRangeEvidence, ...], gate: _State | None) -> ATRValue:
    days = tuple(item.session for item in ranges)

    def result(state: _State, exact: Fraction | None = None) -> ATRValue:
        return ATRValue(
            14,
            *state,
            exact,
            _decimal(exact, _report_context()) if exact is not None else None,
            days,
        )

    if gate is not None:
        return result(gate)
    if len(ranges) < 15:
        return result(("WARMUP", "insufficient_declared_history"))
    # The first supplied bar anchors the prior close, never an invented TR.
    values: list[Fraction] = []
    for item in ranges[1:]:
        if item.status != "AVAILABLE":
            return result(("UNKNOWN", item.reason))
        if item.value_exact is None:
            raise ValueError("inconsistent available synthetic true range")
        values.append(item.value_exact)
    exact = sum(values[:14], Fraction(0)) / 14
    for value in values[14:]:
        exact = (13 * exact + value) / 14
    return result(("AVAILABLE", None), exact)


def derive_synthetic_daily_atr(
    *,
    source_id: str,
    basis: PriceBasis,
    seed_start: date,
    target_session: date,
    as_of: datetime,
    rows: tuple[SyntheticDailyBarRevision, ...],
    calendar_version: str = XNYS_VERSION,
) -> SyntheticDailyATR:
    """Derive ATR14 from whole visible daily bars and one explicit contiguous seed history.

    All bars use the same knowledge cut and exact reviewed session bounds.
    Before the target close, there is only schedule evidence, never a prior
    session substitute. A missing bar blocks the full-history ATR, while
    later independently complete adjacent pairs can still prove their TR.
    """
    _text(source_id)
    if (
        type(basis) is not tuple
        or len(basis) != 4
        or type(calendar_version) is not str
        or calendar_version != XNYS_VERSION
    ):
        raise ValueError("expected pinned synthetic price basis and XNYS calendar")
    for identity in basis:
        _text(identity)
    if len(basis[0]) > 256:
        raise ValueError("synthetic daily bar series exceeds 256 characters")
    if (
        type(seed_start) is not date
        or type(target_session) is not date
        or seed_start > target_session
    ):
        raise ValueError("invalid declared synthetic session dates")
    cut = _utc(as_of)
    if (
        type(rows) is not tuple
        or len(rows) > MAX_DATASET_ROWS
        or any(not isinstance(row, SyntheticDailyBarRevision) for row in rows)
    ):
        raise ValueError("invalid bounded synthetic daily bar tape")

    target_at: datetime | None = None

    def result(history: tuple[DailyBarEvidence, ...], gate: _State | None) -> SyntheticDailyATR:
        ranges = _true_ranges(history, gate)
        return SyntheticDailyATR(
            source_id,
            basis,
            calendar_version,
            seed_start,
            target_session,
            cut,
            target_at,
            history,
            ranges,
            _atr(ranges, gate),
        )

    if seed_start < _FIRST_REVIEWED or target_session > _LAST_REVIEWED:
        return result((), ("UNKNOWN", "calendar_out_of_range"))
    span = (target_session - seed_start).days
    if span > MAX_CIVIL_SPAN:
        raise ValueError("declared synthetic history exceeds civil span cap")
    target = bounds(target_session, calendar_version)
    if target is None:
        return result((), ("EXCLUDED", "target_session_closed"))
    target_at = target[1]
    if bounds(seed_start, calendar_version) is None:
        return result((), ("EXCLUDED", "seed_session_closed"))

    schedule: list[tuple[date, datetime, datetime]] = []
    for offset in range(span + 1):
        day = seed_start + timedelta(days=offset)
        session = bounds(day, calendar_version)
        if session is not None:
            schedule.append((day, *session))
            if len(schedule) > MAX_SESSIONS:
                raise ValueError("declared synthetic history exceeds session cap")
    if cut < target_at:
        return result(
            tuple(
                DailyBarEvidence(d, start, end, None, "UNKNOWN", "target_not_closed")
                for d, start, end in schedule
            ),
            ("UNKNOWN", "target_not_closed"),
        )
    return result(_history(source_id, basis, tuple(schedule), cut, rows), None)

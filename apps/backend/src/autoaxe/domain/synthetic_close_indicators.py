"""Bounded synthetic close-only ROC and Wilder RSI with exact point-in-time proof.

All sessions come from one reviewed XNYS regular-hours calendar. All fixes
use one declared basis and the same knowledge cut; no session substitution,
implicit history, provider, graph execution, or trading decision.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
from typing import Literal

from autoaxe.domain.synthetic_weekly_sharpe import _decimal, _report_context
from autoaxe.domain.types import decimal_string, utc_datetime
from autoaxe.domain.weekly_dataset import MAX_DATASET_ROWS
from autoaxe.domain.weekly_preprocessing import PriceBasis, _basis
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

MAX_SESSIONS = 256
MAX_CIVIL_SPAN = 800
_MAX_REVISION = 2**53 - 1
_MAX_ID_BYTES = 4096
_FIRST_REVIEWED = date(2024, 1, 1)
_LAST_REVIEWED = date(2028, 12, 31)

MetricName = Literal["ROC5", "ROC10", "ROC20", "RSI14"]
MetricStatus = Literal["AVAILABLE", "UNKNOWN", "WARMUP", "EXCLUDED"]


@dataclass(frozen=True)
class CloseIndicatorEvidence:
    """A scheduled exact close and its selected visible revision, if any.

    A structurally valid nonfinal or wrong-basis revision remains diagnostic
    evidence only; it cannot enter an available metric.
    """

    session: date
    close_at: datetime
    fix: PriceFix | None
    status: Literal["AVAILABLE", "UNKNOWN"]
    reason: str | None


@dataclass(frozen=True)
class CloseIndicatorValue:
    """ROC values are percentage points; RSI is a scalar index from 0 to 100."""

    name: MetricName
    period: int
    status: MetricStatus
    reason: str | None
    value_exact: Fraction | None
    percent: Decimal | None
    required_sessions: tuple[date, ...]


@dataclass(frozen=True)
class SyntheticCloseIndicators:
    basis: PriceBasis
    calendar_version: str
    seed_start: date
    target_session: date
    as_of: datetime
    target_close_at: datetime | None
    history: tuple[CloseIndicatorEvidence, ...]
    roc: tuple[CloseIndicatorValue, ...]
    rsi14: CloseIndicatorValue


def _text(value: object) -> None:
    if (
        type(value) is not str
        or len(value) > _MAX_ID_BYTES
        or not value.strip()
        or len(value.encode("utf-8")) > _MAX_ID_BYTES
    ):
        raise ValueError("invalid bounded synthetic close identity")


def _instant(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("synthetic close timestamp requires aware datetime")
    try:
        return utc_datetime(value)
    except OverflowError as exc:
        raise ValueError("synthetic close timestamp outside UTC datetime range") from exc


def _native_visible(
    row: PriceFix, event_at: datetime, available_at: datetime, ingested_at: datetime
) -> PriceFix:
    if (
        type(row.revision) is not int
        or not 1 <= row.revision <= _MAX_REVISION
        or type(row.final) is not bool
        or type(row.price) is not Decimal
        or not row.price.is_finite()
        or row.price <= 0
        or event_at > min(available_at, ingested_at)
    ):
        raise ValueError("invalid visible synthetic close revision")
    decimal_string(row.price)
    for value in (row.series_id, row.ref, row.currency, row.adjustment, row.generation):
        _text(value)
    # Retain declared native evidence with UTC clocks, discarding arbitrary
    # subclass fields and any noncanonical time aliases on a supplied row.
    return PriceFix(
        row.series_id,
        row.ref,
        row.revision,
        event_at,
        available_at,
        ingested_at,
        row.price,
        row.currency,
        row.adjustment,
        row.generation,
        row.final,
    )


def _history(
    basis: PriceBasis,
    schedule: tuple[tuple[date, datetime], ...],
    cut: datetime,
    rows: tuple[PriceFix, ...],
) -> tuple[CloseIndicatorEvidence, ...]:
    visible: dict[datetime, dict[int, PriceFix]] = {at: {} for _, at in schedule}
    for row in rows:
        if row.series_id != basis[0]:
            continue
        event_at = _instant(row.event_at)
        if event_at not in visible:
            continue
        # Compare each clock as its own absolute UTC instant: repeated local
        # DST wall times can compare equal despite an hour of actual delay.
        available_at = _instant(row.available_at)
        if available_at > cut:
            continue
        ingested_at = _instant(row.ingested_at)
        if ingested_at > cut:
            continue
        # Never examine unrelated series, non-close events, or future-only
        # row payload. Conflicts within any visible revision are invalid.
        proof = _native_visible(row, event_at, available_at, ingested_at)
        revisions = visible[proof.event_at]
        prior = revisions.get(proof.revision)
        if prior is not None and prior != proof:
            raise ValueError("conflicting visible close revisions")
        revisions[proof.revision] = proof
    points: list[CloseIndicatorEvidence] = []
    for session, close_at in schedule:
        revisions = visible[close_at]
        fix = revisions[max(revisions)] if revisions else None
        reason = (
            "no_visible_close"
            if fix is None
            else "not_final"
            if not fix.final
            else "price_basis_mismatch"
            if _basis(fix) != basis
            else None
        )
        points.append(
            CloseIndicatorEvidence(
                session, close_at, fix, "AVAILABLE" if reason is None else "UNKNOWN", reason
            )
        )
    return tuple(points)


def _rsi(prices: tuple[Fraction, ...]) -> Fraction:
    changes = tuple(right - left for left, right in pairwise(prices))
    gains = tuple(max(delta, Fraction(0)) for delta in changes)
    losses = tuple(max(-delta, Fraction(0)) for delta in changes)
    gain = sum(gains[:14], Fraction(0)) / 14
    loss = sum(losses[:14], Fraction(0)) / 14
    # Wilder uses the first 14 changes as a simple seed, then smooths every
    # subsequent change. No sliding-window reset or intermediate rounding.
    for next_gain, next_loss in zip(gains[14:], losses[14:], strict=True):
        gain = (13 * gain + next_gain) / 14
        loss = (13 * loss + next_loss) / 14
    return Fraction(50) if gain == loss == 0 else 100 * gain / (gain + loss)


def _metric(
    name: MetricName,
    period: int,
    required: tuple[CloseIndicatorEvidence, ...],
    gate: tuple[MetricStatus, str] | None,
) -> CloseIndicatorValue:
    days = tuple(point.session for point in required)

    def result(
        status: MetricStatus, reason: str | None, value: Fraction | None = None
    ) -> CloseIndicatorValue:
        return CloseIndicatorValue(
            name,
            period,
            status,
            reason,
            value,
            _decimal(value, _report_context()) if value is not None else None,
            days,
        )

    if gate is not None:
        return result(*gate)
    if len(required) < period + 1:
        return result("WARMUP", "insufficient_declared_history")
    for point in required:
        if point.status != "AVAILABLE":
            return result("UNKNOWN", point.reason)
    prices = tuple(Fraction(p.fix.price) for p in required if p.fix is not None)
    if len(prices) != len(required):
        raise ValueError("inconsistent available close proof")
    exact = _rsi(prices) if name == "RSI14" else 100 * (prices[-1] / prices[0] - 1)
    return result("AVAILABLE", None, exact)


def derive_synthetic_close_indicators(
    *,
    basis: PriceBasis,
    seed_start: date,
    target_session: date,
    as_of: datetime,
    rows: tuple[PriceFix, ...],
    calendar_version: str = XNYS_VERSION,
) -> SyntheticCloseIndicators:
    """Return ROC5/10/20 percentage points and RSI14 from the declared history."""
    if (
        type(basis) is not tuple
        or len(basis) != 4
        or type(calendar_version) is not str
        or calendar_version != XNYS_VERSION
    ):
        raise ValueError("expected pinned synthetic price basis and XNYS calendar")
    for value in basis:
        _text(value)
    if len(basis[0]) > 256:
        raise ValueError("synthetic close series exceeds 256 characters")
    if (
        type(seed_start) is not date
        or type(target_session) is not date
        or seed_start > target_session
    ):
        raise ValueError("invalid declared synthetic session dates")
    if not isinstance(as_of, datetime):
        raise ValueError("synthetic close cut requires aware datetime")
    try:
        cut = utc_datetime(as_of)
    except OverflowError as exc:
        raise ValueError("synthetic close cut outside UTC datetime range") from exc
    if (
        type(rows) is not tuple
        or len(rows) > MAX_DATASET_ROWS
        or any(not isinstance(r, PriceFix) for r in rows)
    ):
        raise ValueError("invalid bounded synthetic close tape")
    target_at: datetime | None = None

    def result(
        history: tuple[CloseIndicatorEvidence, ...], gate: tuple[MetricStatus, str] | None
    ) -> SyntheticCloseIndicators:
        return SyntheticCloseIndicators(
            basis,
            calendar_version,
            seed_start,
            target_session,
            cut,
            target_at,
            history,
            (
                _metric("ROC5", 5, history[-6:], gate),
                _metric("ROC10", 10, history[-11:], gate),
                _metric("ROC20", 20, history[-21:], gate),
            ),
            _metric("RSI14", 14, history, gate),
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

    schedule: list[tuple[date, datetime]] = []
    for offset in range(span + 1):
        day = seed_start + timedelta(days=offset)
        session = bounds(day, calendar_version)
        if session is not None:
            schedule.append((day, session[1]))
            if len(schedule) > MAX_SESSIONS:
                raise ValueError("declared synthetic history exceeds session cap")
    if cut < target_at:
        # Before the requested close, provide calendar proof only. Do not
        # select any tape row or substitute the preceding closed session.
        return result(
            tuple(
                CloseIndicatorEvidence(d, at, None, "UNKNOWN", "target_not_closed")
                for d, at in schedule
            ),
            ("UNKNOWN", "target_not_closed"),
        )
    return result(_history(basis, tuple(schedule), cut, rows), None)

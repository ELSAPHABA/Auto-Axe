"""Offline Friday-to-Monday research labels from pinned finalized price points."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Literal

from autoaxe.domain.types import utc_datetime
from autoaxe.domain.workflow_calendar import NY, XNYS_VERSION, bounds

Target = Literal["MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"]


@dataclass(frozen=True)
class PriceFix:
    series_id: str
    ref: str
    revision: int
    event_at: datetime
    available_at: datetime
    ingested_at: datetime
    price: Decimal
    currency: str
    adjustment: str
    generation: str
    final: bool

    def __post_init__(self) -> None:
        # Repeated wall times (DST fold) from the same zone compare equal in
        # Python. Admission, duplicate detection and known_at require instants.
        object.__setattr__(self, "event_at", utc_datetime(self.event_at))
        object.__setattr__(self, "available_at", utc_datetime(self.available_at))
        object.__setattr__(self, "ingested_at", utc_datetime(self.ingested_at))
        if (
            min(self.available_at, self.ingested_at) < self.event_at
            or self.revision < 1
            or not self.price.is_finite()
            or self.price <= 0
            or not all((self.series_id, self.ref, self.currency, self.adjustment, self.generation))
        ):
            raise ValueError("invalid price fix")


@dataclass(frozen=True)
class ResearchLabel:
    target_id: Target
    return_pct: Decimal
    up: bool
    refs: tuple[str, str]
    known_at: datetime


@dataclass(frozen=True)
class WeeklyResearch:
    session_mask: tuple[bool, ...]
    excluded_reason: str | None
    labels: tuple[ResearchLabel, ...] = ()


def _select(
    rows: tuple[PriceFix, ...], series_id: str, event_at: datetime, cutoff: datetime
) -> PriceFix | None:
    visible: dict[int, PriceFix] = {}
    for row in rows:
        if (
            row.series_id == series_id
            and row.event_at == event_at
            and max(row.available_at, row.ingested_at) <= cutoff
        ):
            prior = visible.get(row.revision)
            if prior is not None and prior != row:
                raise ValueError("conflicting price revisions")
            visible[row.revision] = row
    if not visible:
        return None
    latest = visible[max(visible)]
    return latest if latest.final else None


def _label(target: Target, entry: PriceFix | None, exit_: PriceFix | None) -> ResearchLabel | None:
    if (
        entry is None
        or exit_ is None
        or (
            entry.currency,
            entry.adjustment,
            entry.generation,
        )
        != (exit_.currency, exit_.adjustment, exit_.generation)
    ):
        return None
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        return_pct = (exit_.price - entry.price) / entry.price * 100
    return ResearchLabel(
        target,
        return_pct,
        return_pct > 0,
        (entry.ref, exit_.ref),
        max(entry.available_at, entry.ingested_at, exit_.available_at, exit_.ingested_at),
    )


@dataclass(frozen=True)
class WeeklyInputs:
    session_mask: tuple[bool, ...]
    excluded_reason: str | None
    friday_close: PriceFix | None = None
    monday_open: PriceFix | None = None
    monday_close: PriceFix | None = None

    def research(self) -> WeeklyResearch:
        candidates = (
            _label("MONDAY_CLOSE", self.friday_close, self.monday_close),
            _label("MONDAY_GAP", self.friday_close, self.monday_open),
            _label("MONDAY_INTRADAY", self.monday_open, self.monday_close),
        )
        return WeeklyResearch(
            self.session_mask,
            self.excluded_reason,
            tuple(label for label in candidates if label is not None),
        )


def resolve_weekly_inputs(
    friday: date,
    series_id: str,
    friday_cutoff: datetime,
    label_cutoff: datetime,
    rows: tuple[PriceFix, ...],
) -> WeeklyInputs:
    """Resolve exact pinned facts shared by labels and their manifest."""
    friday_cutoff = utc_datetime(friday_cutoff)
    label_cutoff = utc_datetime(label_cutoff)
    if (
        friday.weekday() != 4
        or friday_cutoff.astimezone(NY).date() != friday
        or label_cutoff < friday_cutoff
        or not series_id
    ):
        raise ValueError("invalid weekly research cutoff")
    week = tuple(bounds(friday - timedelta(days=n), XNYS_VERSION) for n in range(4, -1, -1))
    monday = bounds(friday + timedelta(days=3), XNYS_VERSION)
    mask = tuple(session is not None for session in week)
    friday_session = week[-1]
    if friday_session is None or monday is None:
        return WeeklyInputs(mask, "target_session_closed")
    if not all(mask):
        return WeeklyInputs(mask, "incomplete_feature_week")
    if friday_cutoff < friday_session[1]:
        raise ValueError("Friday close not yet reached")
    friday_close = _select(rows, series_id, friday_session[1], friday_cutoff)
    monday_open = _select(rows, series_id, monday[0], label_cutoff)
    monday_close = _select(rows, series_id, monday[1], label_cutoff)
    return WeeklyInputs(mask, None, friday_close, monday_open, monday_close)


def weekly_labels(
    friday: date,
    series_id: str,
    friday_cutoff: datetime,
    label_cutoff: datetime,
    rows: tuple[PriceFix, ...],
) -> WeeklyResearch:
    """Freeze the Friday anchor; expose each outcome only after its needed fixes."""
    return resolve_weekly_inputs(friday, series_id, friday_cutoff, label_cutoff, rows).research()

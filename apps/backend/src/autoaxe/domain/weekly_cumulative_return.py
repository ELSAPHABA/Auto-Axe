"""Point-in-time synthetic weekly return from two pinned regular-session closes."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from autoaxe.domain.synthetic_weekly_sharpe import _decimal, _report_context
from autoaxe.domain.weekly_dataset import MAX_DATASET_ROWS, _bounded, _validate_selected
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_research import PriceFix, _select
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

type ReturnStatus = Literal["AVAILABLE", "UNKNOWN", "EXCLUDED"]

_FIRST_REVIEWED = date(2024, 1, 1).toordinal()
_LAST_REVIEWED = date(2028, 12, 31).toordinal()


@dataclass(frozen=True)
class WeeklyCumulativeReturn:
    series_id: str
    anchor: WeeklyAnchor
    calendar_version: str
    prior_close_at: datetime | None
    current_close_at: datetime | None
    prior_fix: PriceFix | None
    current_fix: PriceFix | None
    status: ReturnStatus
    reason: str | None
    return_exact: Fraction | None
    return_ratio: Decimal | None


def _admit(
    by_event: dict[datetime, list[PriceFix]], event: datetime, series: str, cut: datetime
) -> PriceFix | None:
    chosen = _select(tuple(by_event[event]), series, event, cut)
    _validate_selected(chosen, cut, by_event)
    if chosen is None or type(chosen) is PriceFix:
        return chosen
    # Only expose native S02 facts, not arbitrary extra attributes of an input subclass.
    return PriceFix(
        chosen.series_id,
        chosen.ref,
        chosen.revision,
        chosen.event_at,
        chosen.available_at,
        chosen.ingested_at,
        chosen.price,
        chosen.currency,
        chosen.adjustment,
        chosen.generation,
        chosen.final,
    )


def build_weekly_cumulative_return(
    *, series_id: str, anchor: WeeklyAnchor, rows: Sequence[PriceFix]
) -> WeeklyCumulativeReturn:
    """Return (current close / prior week's last scheduled close) minus one.

    The exact and displayed values are unitless ratios, not percentage points.
    Both revisions must be known by the *same* Friday anchor cutoff. The next
    Monday's calendar is checked for cohort policy; no Monday prices are used.
    """
    if type(series_id) is not str or not 1 <= len(series_id) <= 256 or not series_id.strip():
        raise ValueError("invalid weekly return series")
    series_id.encode("utf-8")
    if not isinstance(anchor, WeeklyAnchor) or type(anchor.friday) is not date:
        raise ValueError("valid weekly return Friday anchor required")
    anchor = WeeklyAnchor(anchor.friday, anchor.cutoff)
    tape = _bounded(rows, MAX_DATASET_ROWS, "price rows")
    if any(not isinstance(row, PriceFix) for row in tape):
        raise ValueError("weekly return requires price fixes")
    friday = anchor.friday
    cut = anchor.cutoff
    prior_at: datetime | None = None
    current_at: datetime | None = None
    prior: PriceFix | None = None
    current: PriceFix | None = None

    def result(
        status: ReturnStatus, reason: str | None, exact: Fraction | None = None
    ) -> WeeklyCumulativeReturn:
        return WeeklyCumulativeReturn(
            series_id,
            anchor,
            XNYS_VERSION,
            prior_at,
            current_at,
            prior,
            current,
            status,
            reason,
            exact,
            _decimal(exact, _report_context()) if exact is not None else None,
        )

    ordinal = friday.toordinal()
    if ordinal - 4 < _FIRST_REVIEWED or ordinal + 3 > _LAST_REVIEWED:
        return result("UNKNOWN", "calendar_out_of_range")
    week = tuple(bounds(friday - timedelta(days=i), XNYS_VERSION) for i in range(4, -1, -1))
    monday = bounds(friday + timedelta(days=3), XNYS_VERSION)
    current_at = week[-1][1] if week[-1] is not None else None
    if current_at is None or monday is None:
        return result("EXCLUDED", "target_session_closed")
    if None in week:
        return result("EXCLUDED", "incomplete_feature_week")
    if cut < current_at:
        return result("UNKNOWN", "friday_not_closed")

    if ordinal - 11 < _FIRST_REVIEWED:
        return result("UNKNOWN", "calendar_out_of_range")
    for i in range(7, 12):  # Previous civil Friday back to previous civil Monday, no further.
        session = bounds(friday - timedelta(days=i), XNYS_VERSION)
        if session is not None:
            prior_at = session[1]
            break
    if prior_at is None:
        return result("UNKNOWN", "prior_week_no_session")

    by_event: dict[datetime, list[PriceFix]] = {prior_at: [], current_at: []}
    for row in tape:
        if row.series_id == series_id and row.event_at in by_event:
            by_event[row.event_at].append(row)
    prior = _admit(by_event, prior_at, series_id, cut)
    current = _admit(by_event, current_at, series_id, cut)
    if prior is None and current is None:
        return result("UNKNOWN", "both_closes_unavailable")
    if prior is None:
        return result("UNKNOWN", "prior_close_unavailable")
    if current is None:
        return result("UNKNOWN", "current_close_unavailable")
    if (prior.currency, prior.adjustment, prior.generation) != (
        current.currency,
        current.adjustment,
        current.generation,
    ):
        return result("UNKNOWN", "price_basis_mismatch")
    return result("AVAILABLE", None, Fraction(current.price) / Fraction(prior.price) - 1)

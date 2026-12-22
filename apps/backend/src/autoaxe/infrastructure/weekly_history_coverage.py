"""Count civil Fridays against a pinned synthetic dataset, not actual market coverage."""

import json
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Literal

from autoaxe.domain.weekly_dataset import WeeklyDatasetStaging
from autoaxe.domain.workflow_calendar import NY, XNYS_VERSION, bounds
from autoaxe.infrastructure.weekly_dataset_store import read_weekly_dataset

type CalendarStatus = Literal["UNREVIEWED", "EXCLUDED", "NOT_YET_CLOSED", "ELIGIBLE"]
type FeatureStatus = Literal["ABSENT", "EXCLUDED", "UNKNOWN", "AVAILABLE"]
type LabelStatus = Literal["ABSENT", "EXCLUDED", "UNKNOWN", "KNOWN"]
type LabelStatuses = tuple[LabelStatus, LabelStatus, LabelStatus]

_REVIEWED_START = date(2024, 1, 1).toordinal()
_REVIEWED_END = date(2028, 12, 31).toordinal()
_ABSENT: LabelStatuses = ("ABSENT", "ABSENT", "ABSENT")


@dataclass(frozen=True)
class HistoryWeek:
    friday: date
    calendar_status: CalendarStatus
    calendar_reason: str | None
    friday_close_at: datetime | None
    feature_status: FeatureStatus
    label_statuses: LabelStatuses  # MONDAY_CLOSE, MONDAY_GAP, MONDAY_INTRADAY


@dataclass(frozen=True)
class WeeklyHistoryCoverage:
    series_id: str
    manifest_sha256: str
    label_cutoff: datetime
    years: int
    start_exclusive: date
    end_inclusive: date
    weeks: tuple[HistoryWeek, ...]
    eligible_due_count: int
    missing_due_count: int
    available_feature_count: int
    known_label_counts: tuple[int, int, int]  # same order as HistoryWeek.label_statuses


@dataclass(frozen=True)
class _Calendar:
    status: CalendarStatus
    reason: str | None
    mask: tuple[bool, ...] | None
    close: datetime | None
    monday_session: tuple[datetime, datetime] | None


@dataclass(frozen=True)
class _Present:
    status: FeatureStatus
    reason: str | None
    mask: tuple[bool, ...]
    cutoff: datetime
    event_at: datetime | None
    labels: LabelStatuses
    known_at: tuple[datetime | None, ...]


def _calendar(friday: date, cut: datetime) -> _Calendar:
    # All five feature dates AND the next calendar Monday must be reviewed. Test
    # ordinals first, so no out-of-range datetime or unverified calendar is queried.
    if friday.toordinal() - 4 < _REVIEWED_START or friday.toordinal() + 3 > _REVIEWED_END:
        return _Calendar("UNREVIEWED", "calendar_out_of_range", None, None, None)
    sessions = tuple(bounds(friday - timedelta(days=n), XNYS_VERSION) for n in range(4, -1, -1))
    monday = bounds(friday + timedelta(days=3), XNYS_VERSION)
    mask = tuple(session is not None for session in sessions)
    friday_session = sessions[-1]
    close = friday_session[1] if friday_session is not None else None
    if close is None or monday is None:
        return _Calendar("EXCLUDED", "target_session_closed", mask, close, monday)
    if not all(mask):
        return _Calendar("EXCLUDED", "incomplete_feature_week", mask, close, monday)
    return _Calendar("NOT_YET_CLOSED" if cut < close else "ELIGIBLE", None, mask, close, monday)


def _index(snapshot: WeeklyDatasetStaging, start: date, end: date) -> dict[date, _Present]:
    # S52 has already checked exact bytes, schemas, count, order and row associations.
    # Only keep fields needed for coverage, not prices, returns or source identifiers.
    result: dict[date, _Present] = {}
    labels = BytesIO(snapshot.label_bytes)
    for line in BytesIO(snapshot.feature_bytes):
        feature = json.loads(line)
        friday = date.fromisoformat(feature["friday"])
        lines = (labels.readline(), labels.readline(), labels.readline())
        if not start < friday <= end:
            continue
        close, gap, intraday = (json.loads(item) for item in lines)
        fix = feature["friday_close"]
        result[friday] = _Present(
            feature["status"],
            feature["reason"],
            tuple(feature["session_mask"]),
            datetime.fromisoformat(feature["friday_cutoff"]),
            datetime.fromisoformat(fix["event_at"]) if fix is not None else None,
            (close["status"], gap["status"], intraday["status"]),
            tuple(
                datetime.fromisoformat(r["known_at"]) if r["known_at"] is not None else None
                for r in (close, gap, intraday)
            ),
        )
    return result


def _check_present(actual: _Present, expected: _Calendar) -> None:
    if expected.status in ("UNREVIEWED", "NOT_YET_CLOSED") or actual.mask != expected.mask:
        raise ValueError("stored Friday is outside eligible calendar evidence or has a wrong mask")
    if expected.status == "EXCLUDED":
        if actual.status != "EXCLUDED" or actual.reason != expected.reason:
            raise ValueError("stored exclusion differs from the reviewed week")
        # S02 permits an intrinsically excluded Friday to be recorded pre-close.
        return
    if (
        actual.status not in ("AVAILABLE", "UNKNOWN")
        or expected.close is None
        or actual.cutoff < expected.close
        or (actual.status == "AVAILABLE" and actual.event_at != expected.close)
        or expected.monday_session is None
    ):
        raise ValueError("stored Friday evidence differs from the reviewed close")
    opening, closing = expected.monday_session
    for known, earliest in zip(actual.known_at, (closing, opening, closing), strict=True):
        if known is not None and known < earliest:
            raise ValueError("stored Monday label predates its reviewed price event")


def read_weekly_history_coverage(
    root: Path, trusted_manifest_sha256: str, *, years: int = 3
) -> WeeklyHistoryCoverage:
    """Return calendar eligibility separately from the snapshot's physical evidence.

    The civil interval is (NY cutoff date minus N calendar years, NY cutoff date].
    A missing due week is an absent row on an eligible Friday, not a pending label
    or evidence that its historical market data provider had no records.
    """
    if type(years) is not int or years not in (3, 5, 10):
        raise ValueError("history coverage requires 3, 5 or 10 calendar years")
    snapshot = read_weekly_dataset(root, trusted_manifest_sha256)
    manifest = json.loads(snapshot.manifest_bytes)
    cutoff = datetime.fromisoformat(manifest["label_cutoff"])
    try:
        end = cutoff.astimezone(NY).date()
    except OverflowError as exc:
        raise ValueError("label cutoff outside New York date range") from exc
    year = end.year - years
    if year < date.min.year:
        raise ValueError("history anniversary outside supported date range")
    start = end.replace(year=year, day=min(end.day, monthrange(year, end.month)[1]))
    indexed = _index(snapshot, start, end)
    weeks: list[HistoryWeek] = []
    first = start.toordinal() + ((4 - start.weekday()) % 7 or 7)
    for ordinal in range(first, end.toordinal() + 1, 7):
        friday = date.fromordinal(ordinal)
        calendar = _calendar(friday, cutoff)
        actual = indexed.get(friday)
        if actual is not None:
            _check_present(actual, calendar)
        weeks.append(
            HistoryWeek(
                friday,
                calendar.status,
                calendar.reason,
                calendar.close,
                actual.status if actual is not None else "ABSENT",
                actual.labels if actual is not None else _ABSENT,
            )
        )
    close, gap, intraday = (sum(w.label_statuses[i] == "KNOWN" for w in weeks) for i in range(3))
    return WeeklyHistoryCoverage(
        manifest["series_id"],
        snapshot.manifest_sha256,
        cutoff,
        years,
        start,
        end,
        tuple(weeks),
        sum(w.calendar_status == "ELIGIBLE" for w in weeks),
        sum(w.calendar_status == "ELIGIBLE" and w.feature_status == "ABSENT" for w in weeks),
        sum(w.feature_status == "AVAILABLE" for w in weeks),
        (close, gap, intraday),
    )

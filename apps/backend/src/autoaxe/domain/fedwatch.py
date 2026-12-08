"""Validate displayed meeting distributions independently of the scraper."""

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

SID = "US_FED_RATE_PROBABILITY"
SOURCE = "cme_fedwatch"
ARCHIVE_SID = "US_FED_RATE_PROBABILITY_ARCHIVE"
ARCHIVE_SOURCE = "cme_fedwatch_archive"
ARCHIVE_URL = "https://github.com/zuowood1234/cme-fedwatch-tracker"
URL = "https://www.cmegroup.cn/fed-watch/"


def direct_capture(details: Any, received: datetime | None = None) -> tuple[datetime | None, Any]:
    """Worker observation completion, not a CME publication timestamp.

    Legacy captures have no such evidence; never backfill from broker receipt.
    """
    if not isinstance(details, dict) or "captured_at" not in details:
        return None, details
    raw = details["captured_at"]
    if not isinstance(raw, str) or len(raw) > 40:
        raise ValueError("invalid FedWatch capture time")
    captured = datetime.fromisoformat(raw)
    if captured.utcoffset() != timedelta(0):
        raise ValueError("FedWatch capture time must be UTC")
    if received is not None and not timedelta() <= received - captured <= timedelta(hours=24):
        raise ValueError("FedWatch capture outside receipt window")
    return captured.astimezone(UTC), {k: v for k, v in details.items() if k != "captured_at"}


def validate_details(details: Any, today: date) -> list[dict[str, Any]]:
    if not isinstance(details, dict) or set(details) != {
        "current_lower_bp",
        "current_upper_bp",
        "meetings",
    }:
        raise ValueError("invalid FedWatch distribution scope")

    def target(low: Any, high: Any) -> tuple[int, int]:
        if (
            type(low) is not int
            or type(high) is not int
            or not 0 <= low < high <= 2000
            or high - low != 25
        ):
            raise ValueError("invalid target range")
        return low, high

    current = target(details["current_lower_bp"], details["current_upper_bp"])
    meetings = details["meetings"]
    if not isinstance(meetings, list) or not 1 <= len(meetings) <= 24:
        raise ValueError("invalid meeting count")
    dates: list[date] = []
    result = []
    for meeting in meetings:
        if not isinstance(meeting, dict) or set(meeting) != {"meeting_date", "probabilities"}:
            raise ValueError("invalid meeting")
        raw_date = meeting["meeting_date"]
        if not isinstance(raw_date, str):
            raise ValueError("invalid meeting date")
        day = date.fromisoformat(raw_date)
        if day.isoformat() != raw_date or not 0 <= (day - today).days <= 730:
            raise ValueError("meeting date outside snapshot horizon")
        dates.append(day)
        rows = meeting["probabilities"]
        if not isinstance(rows, list) or not 1 <= len(rows) <= 81:
            raise ValueError("invalid target count")
        ranges = []
        totals = [Decimal(0), Decimal(0), Decimal(0)]
        tolerance = Decimal(0)
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"lower_bp", "upper_bp", "probability"}:
                raise ValueError("invalid target outcome")
            band = target(row["lower_bp"], row["upper_bp"])
            if (band[0] - current[0]) % 25:
                raise ValueError("target range not aligned to current rate")
            ranges.append(band)
            raw = row["probability"]
            if not isinstance(raw, str) or not re.fullmatch(r"\d{1,3}(?:\.\d{1,4})?", raw):
                raise ValueError("invalid probability")
            value = Decimal(raw)
            if not 0 <= value <= 100:
                raise ValueError("probability outside range")
            tolerance += Decimal(1).scaleb(-len(raw.partition(".")[2])) / 2
            totals[0 if band[0] < current[0] else 1 if band == current else 2] += value
        if ranges != sorted(set(ranges)) or any(
            a[1] != b[0] for a, b in zip(ranges, ranges[1:], strict=False)
        ):
            raise ValueError("noncontiguous target ranges")
        accepted_rounding = min(tolerance, Decimal("0.5"))
        if abs(sum(totals, Decimal(0)) - 100) > accepted_rounding or any(
            t > 100 + accepted_rounding for t in totals
        ):
            raise ValueError("invalid displayed total")
        result.append(
            {**meeting, "cut": str(totals[0]), "hold": str(totals[1]), "hike": str(totals[2])}
        )
    if dates != sorted(set(dates)):
        raise ValueError("duplicate or unordered meetings")
    return result


def archive_details(details: Any) -> tuple[date, str, dict[str, Any]]:
    """The tracker snapshot day is NOT an official CME event timestamp."""
    if not isinstance(details, dict) or set(details) != {
        "current_lower_bp",
        "current_upper_bp",
        "meetings",
        "snapshot_date",
        "archive_format",
    }:
        raise ValueError("invalid FedWatch archive provenance")
    raw = details["snapshot_date"]
    if not isinstance(raw, str):
        raise ValueError("invalid archive snapshot day")
    snapshot = date.fromisoformat(raw)
    if raw != snapshot.isoformat() or details["archive_format"] not in ("json", "csv"):
        raise ValueError("invalid FedWatch archive provenance")
    return (
        snapshot,
        details["archive_format"],
        {k: v for k, v in details.items() if k not in {"snapshot_date", "archive_format"}},
    )


def validate_candidate(
    item: Any, today: date, *, archive: bool = False, received: datetime | None = None
) -> None:
    if (
        not isinstance(item, dict)
        or set(item)
        != {
            "series_id",
            "value",
            "source_event_at",
            "quality",
            "automated_trading_allowed",
            "details",
        }
        or item["series_id"] != (ARCHIVE_SID if archive else SID)
        or item["source_event_at"] is not None
        or (
            item["quality"] != "manual_review_required"
            or item["automated_trading_allowed"] is not False
        )
    ):
        raise ValueError("invalid FedWatch candidate")
    details = item["details"]
    if archive:
        snapshot, _, details = archive_details(details)
        if not 0 <= (today - snapshot).days <= 7:
            raise ValueError("archive snapshot outside accepted age")
        today = snapshot
    else:
        captured, details = direct_capture(details, received)
        if captured is not None and captured.date() > today:
            raise ValueError("future FedWatch capture day")
    meetings = validate_details(details, today)
    value = item["value"]
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"\d{1,3}(?:\.\d{1,4})?", value)
        or Decimal(value) != Decimal(meetings[0]["hike"])
    ):
        raise ValueError("next meeting hike probability mismatch")

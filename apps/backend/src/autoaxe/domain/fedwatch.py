"""Validate displayed meeting distributions independently of the scraper."""

import re
from datetime import date
from decimal import Decimal
from typing import Any

SID = "US_FED_RATE_PROBABILITY"
SOURCE = "cme_fedwatch"
URL = "https://www.cmegroup.com/ko/markets/interest-rates/cme-fedwatch-tool.html"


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
        if abs(sum(totals, Decimal(0)) - 100) > min(tolerance, Decimal("0.5")) or any(
            t > 100 for t in totals
        ):
            raise ValueError("invalid displayed total")
        result.append(
            {**meeting, "cut": str(totals[0]), "hold": str(totals[1]), "hike": str(totals[2])}
        )
    if dates != sorted(set(dates)):
        raise ValueError("duplicate or unordered meetings")
    return result


def validate_candidate(item: Any, today: date) -> None:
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
        or item["series_id"] != SID
        or item["source_event_at"] is not None
        or (
            item["quality"] != "manual_review_required"
            or item["automated_trading_allowed"] is not False
        )
    ):
        raise ValueError("invalid FedWatch candidate")
    meetings = validate_details(item["details"], today)
    value = item["value"]
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"\d{1,3}(?:\.\d{1,4})?", value)
        or Decimal(value) != Decimal(meetings[0]["hike"])
    ):
        raise ValueError("next meeting hike probability mismatch")

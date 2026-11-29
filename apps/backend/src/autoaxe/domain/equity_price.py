"""Proposed regular-session quote contract; no provider transport or trade grant."""

from datetime import UTC, datetime, time
from decimal import Decimal

from autoaxe.domain.equity_calendar import ReviewedCalendar, load_calendar
from autoaxe.domain.market import Candidate, Quality
from autoaxe.domain.types import utc_string
from autoaxe.domain.volume import NEW_YORK

SOURCE = "yfinance_equity_price"
MAPPING = {
    ("XNAS:NVDA:equity", "XNAS", "equity"): "NVDA",
    ("ARCX:QLD:etf", "ARCX", "etf"): "QLD",
}
VENUES = {"NVDA": "XNAS", "QLD": "ARCX"}


def session(
    symbol: str, at: datetime, calendar: ReviewedCalendar
) -> tuple[datetime, datetime] | None:
    day = at.astimezone(NEW_YORK).date()
    close = calendar.close(symbol, day, as_of=day)
    if close is None:
        return None
    opening = datetime.combine(day, time(9, 30), tzinfo=NEW_YORK).astimezone(UTC)
    return (opening, close) if opening <= at < close else None


def validate_candidate(item: Candidate, symbol: str) -> None:
    at = item.source_event_at
    if at is None or item.key != utc_string(at):
        raise ValueError("regular price requires canonical source timestamp key")
    calendar = load_calendar(as_of=item.available_at.astimezone(NEW_YORK).date())
    day = at.astimezone(NEW_YORK).date()
    if (
        symbol not in VENUES
        or item.series_id != f"{symbol}_REGULAR_PRICE"
        or session(symbol, at, calendar) is None
    ):
        raise ValueError("regular price outside reviewed session")
    if item.quality != Quality.VALID:
        # Explicit invalidation must supersede the same timestamp, never fall back.
        if item.value is not None:
            raise ValueError("invalid price revision must not contain a value")
        return
    m = item.metadata
    if (
        item.value is None
        or not Decimal("1e-12") <= Decimal(item.value) <= Decimal("1e12")
        or m.get("venue") != VENUES[symbol]
        or m.get("currency") != "USD"
        or m.get("price_basis") != "unadjusted"
        or m.get("session_date") != day.isoformat()
        or m.get("calendar_version") != calendar.year(symbol, day).version
        or m.get("source_time_verified") is not True
        or m.get("regular_session_verified") is not True
        or m.get("halted") is not False
        or m.get("invalidated") is not False
        or not isinstance(m.get("provider_evidence"), str)
        or not 1 <= len(m["provider_evidence"].strip()) <= 512
    ):
        raise ValueError("unverified regular price contract")

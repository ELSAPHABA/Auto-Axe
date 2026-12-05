"""Reviewed Cboe regular-session calendar; holiday GTH is intentionally skipped.

https://www.cboe.com/about/hours/us-options/ (2026 and 2027 options schedules)
https://www.cboe.com/tradable_products/vix/faqs (spot calculation hours)
Calendar policy, not evidence of live Yahoo dissemination.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
HOLIDAYS = {
    2026: "01-01 01-19 02-16 04-03 05-25 06-19 07-03 09-07 11-26 12-25",
    2027: "01-01 01-18 02-15 03-26 05-31 06-18 07-05 09-06 11-25 12-24",
}
EARLY = {2026: "11-27 12-24", 2027: "11-26"}


def trading_day(day: date) -> bool:
    if day.year not in HOLIDAYS:
        raise ValueError("VIX calendar year not reviewed")
    return day.weekday() < 5 and day.strftime("%m-%d") not in HOLIDAYS[day.year].split()


def close_at(day: date) -> datetime:
    if not trading_day(day):
        raise ValueError("not a VIX regular trading day")
    close = time(13) if day.strftime("%m-%d") in EARLY[day.year].split() else time(16, 15)
    return datetime.combine(day, close, NY)


def market_state(now: datetime) -> str:
    if now.utcoffset() is None:
        raise ValueError("aware clock required")
    local = now.astimezone(NY)
    day, wall = local.date(), local.time()
    if wall >= time(20, 15):
        return "preopen" if trading_day(day + timedelta(days=1)) else "closed"
    if not trading_day(day):
        return "closed"
    if wall < time(3, 15):
        return "preopen"
    if time(9, 25) <= wall < time(9, 31):
        return "preopen"  # brief dissemination gap, keep socket
    return "open" if local < close_at(day) else "closed"


def last_completed_day(now: datetime) -> date:
    local = now.astimezone(NY)
    day = local.date()
    for _ in range(10):
        if trading_day(day) and local >= close_at(day):
            return day
        day -= timedelta(days=1)
    raise ValueError("no reviewed completed VIX session")

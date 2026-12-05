"""Conservative NYMEX oil collection schedule, not proof of provider session.

Ordinary Globex hours: Sunday-Friday 17:00-16:00 CT.
Holiday/shortened dates are intentionally treated as non-WS collection days.
CME product-specific holiday hours require periodic operator review.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
NY = ZoneInfo("America/New_York")
# Conservative exclusions, including shortened sessions; not an exact CME holiday table.
EXCLUDED = {
    2026: "01-01 01-19 02-16 04-03 05-25 06-19 07-03 09-07 11-26 11-27 12-24 12-25",
    2027: "01-01 01-18 02-15 03-26 05-31 06-18 07-05 09-06 11-25 11-26 12-24",
}


def normal_day(day: date) -> bool:
    return (
        day.year in EXCLUDED
        and day.weekday() < 5
        and day.strftime("%m-%d") not in EXCLUDED[day.year].split()
    )


def market_open(now: datetime) -> bool:
    if now.utcoffset() is None:
        raise ValueError("aware clock required")
    local = now.astimezone(CT)
    wall = local.time()
    if wall >= time(17):
        return normal_day(local.date() + timedelta(days=1))
    return wall < time(16) and normal_day(local.date())


def completed_day(now: datetime) -> date:
    """Latest ordinary session scheduled to have ended, not official finality."""
    if now.utcoffset() is None:
        raise ValueError("aware clock required")
    local = now.astimezone(CT)
    day = local.date()
    for _ in range(10):
        if day.year not in EXCLUDED:
            raise ValueError("oil calendar year not reviewed")
        if normal_day(day) and (day < local.date() or local.time() >= time(16)):
            return day
        day -= timedelta(days=1)
    raise ValueError("no reviewed oil session")


def bar_day_limit(now: datetime) -> date:
    """Allow completed shortened-day labels, but never an in-progress daily bar."""
    local = now.astimezone(CT)
    return local.date() if local.time() >= time(16) else local.date() - timedelta(days=1)

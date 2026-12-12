"""Source-specific reviewed decisions, distinct from daily rate observations."""

import re
from datetime import date

KINDS = {"boj_policy": "boj", "fed_policy": "fed", "boe_policy": "boe", "ecb_policy": "ecb"}
METRICS = {
    "boj": {"BOJ_POLICY_TARGET_LOWER": "low", "BOJ_POLICY_TARGET_UPPER": "high"},
    "fed": {"FED_DECISION_TARGET_LOWER": "low", "FED_DECISION_TARGET_UPPER": "high"},
    "boe": {"BOE_DECISION_BANK_RATE": "low"},
    "ecb": {"ECB_DECISION_DFR": "low"},
}
NEW_SOURCES = ("fed", "boe", "ecb")
MONTHS = tuple(
    "january february march april may june july august september october november december".split()
)


def validate_decision_url(source: str, url: str, day: date) -> None:
    """Exact HTTPS paths only; date/month must match, no query or redirects."""
    if source == "fed":
        valid = (
            url
            == f"https://www.federalreserve.gov/newsevents/pressreleases/monetary{day:%Y%m%d}a.htm"
        )
    elif source == "boe":
        valid = url == (
            f"https://www.bankofengland.co.uk/monetary-policy-summary-and-minutes/"
            f"{day.year}/{MONTHS[day.month - 1]}-{day.year}"
        )
    elif source == "ecb":
        valid = (
            re.fullmatch(
                rf"https://www\.ecb\.europa\.eu/press/pr/date/{day.year}/html/ecb\.mp{day:%y%m%d}~[a-f0-9]{{10}}\.en\.html",
                url,
            )
            is not None
        )
    else:
        valid = False
    if not valid:
        raise ValueError("unrecognized policy decision URL/date")

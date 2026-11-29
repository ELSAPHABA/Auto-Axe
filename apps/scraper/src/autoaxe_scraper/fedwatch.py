"""Permission-gated FedWatch adapter; no guessed live selectors or API.

Only an independently reviewed public iframe URL and DOM contract are accepted.
The reviewed rendering mode is explicit; no fallback on failed requests.
"""

import re
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from scrapling import Selector

from autoaxe_scraper.parsers import SchemaChanged, text
from autoaxe_scraper.reviewed_dom import DOMContract, one

SID = "US_FED_RATE_PROBABILITY"
SOURCE = "cme_fedwatch"


def frame_url(value: str) -> str:
    parts = urlsplit(value)
    if (
        parts.scheme != "https"
        or parts.hostname != "cmegroup-tools.quikstrike.net"
        or parts.port is not None
        or parts.username
        or parts.password
        or parts.fragment
        or parts.path != "/User/QuikStrikeTools.aspx"
        or not parts.query
        or len(value) > 2048
    ):
        raise SchemaChanged("unreviewed FedWatch iframe")
    # The ordinary browser view can acquire session-specific query values.
    # A reviewed manifest must describe the public entry, never a captured
    # session URL. Do not store/replay such identifiers or infer their values.
    if any(
        key.casefold() in {"insid", "qsid"}
        for key, _ in parse_qsl(parts.query, keep_blank_values=True)
    ):
        raise SchemaChanged("session-specific FedWatch iframe is not a reviewed entry")
    return value


def bp(raw: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d{1,4})\s*[-–]\s*(\d{1,4})", raw)
    if not match:
        raise SchemaChanged("expected target range in basis points")
    low, high = map(int, match.groups())
    if not 0 <= low < high <= 2000 or high - low != 25:
        raise SchemaChanged("unexpected target range")
    return low, high


def session_url_matches(entry: str, current: str, session_path: str | None = None) -> bool:
    """Recognize a browser-generated session URL, never construct or replay one."""
    base = urlsplit(frame_url(entry))
    if session_path not in (None, "/User/QuikStrikeView.aspx"):
        return False
    try:
        parts = urlsplit(current)
        if (
            len(current) > 2048
            or not current.isascii()
            or (parts.scheme, parts.netloc, parts.path)
            != (base.scheme, base.netloc, session_path or base.path)
            or parts.fragment
        ):
            return False
        fields = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True)
        stable = [(k, v) for k, v in fields if k not in {"insid", "qsid"}]
        if sorted(stable) != sorted(parse_qsl(base.query, keep_blank_values=True)):
            return False
        insid = [v for k, v in fields if k == "insid"]
        qsid = [v for k, v in fields if k == "qsid"]
        return (
            len(insid) == len(qsid) == 1
            and re.fullmatch(r"[0-9]{1,20}", insid[0]) is not None
            and re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", qsid[0])
            is not None
        )
    except ValueError:
        return False


def parse_table(contract: DOMContract, html: str, *, today: date) -> dict[str, Any]:
    contract.check(SOURCE)
    root = one(Selector(html), contract.selectors["root"])
    title = text(one(root, contract.selectors["title"]))
    current = text(one(root, contract.selectors["current"]))
    table = one(root, contract.selectors["table"])
    # Reviewed contract requires a visible table with ISO dates and bps headers;
    # other layouts/date formats must be independently reviewed before enabling.
    rows = table.css("tr")
    if not 2 <= len(rows) <= 25:
        raise SchemaChanged("unexpected FedWatch row count")
    heads = [text(cell) for cell in rows[0].css("th")]
    return parse_display(
        title,
        current,
        heads,
        [[text(cell) for cell in row.css("td")] for row in rows[1:]],
        today=today,
        futures_price_header=contract.futures_price_header,
        meeting_date_format=contract.meeting_date_format,
    )


def parse_display(
    title: str,
    current_label: str,
    heads: list[str],
    data: list[list[str]],
    *,
    today: date,
    futures_price_header: str | None = None,
    meeting_date_format: str = "iso",
) -> dict[str, Any]:
    if title != "Target Rate - Probabilities":
        raise SchemaChanged("wrong FedWatch section")
    current = bp(current_label)
    if not 1 <= len(data) <= 24:
        raise SchemaChanged("unexpected FedWatch row count")
    if not 2 <= len(heads) <= 83 or heads[0] != "Meeting Date":
        raise SchemaChanged("unexpected FedWatch header")
    # The public user guide says the probabilities view also lists futures
    # prices. Ignore only a single exact independently reviewed header.
    price_index = None
    if futures_price_header is not None:
        if heads[1:].count(futures_price_header) != 1 or futures_price_header == heads[0]:
            raise SchemaChanged("reviewed futures price header absent or ambiguous")
        # A manifest cannot hide a valid rate band as a futures-price column.
        if re.fullmatch(r"\d{1,4}\s*[-–]\s*\d{1,4}", futures_price_header):
            raise SchemaChanged("futures price header cannot be a target range")
        price_index = heads.index(futures_price_header)
    probability_indices = [i for i in range(1, len(heads)) if i != price_index]
    if not 1 <= len(probability_indices) <= 81:
        raise SchemaChanged("unexpected probability column count")
    ranges = [bp(heads[i]) for i in probability_indices]
    if any((low - current[0]) % 25 for low, _ in ranges):
        raise SchemaChanged("target ranges not aligned to current rate")
    if ranges != sorted(set(ranges)) or any(
        a[1] != b[0] for a, b in zip(ranges, ranges[1:], strict=False)
    ):
        raise SchemaChanged("noncontiguous target ranges")
    meetings: list[dict[str, Any]] = []
    for cells in data:
        if len(cells) != len(heads):
            raise SchemaChanged("FedWatch row width changed")
        try:
            raw_date = cells[0]
            if meeting_date_format == "iso":
                meeting = date.fromisoformat(raw_date)
                if meeting.isoformat() != raw_date:
                    raise ValueError("noncanonical ISO date")
            elif meeting_date_format == "day_month_year":
                match = re.fullmatch(r"([0-9]{1,2}) ([A-Z][a-z]{2}) ([0-9]{4})", raw_date)
                if not match:
                    raise ValueError("unexpected date")
                day, month, year = match.groups()
                months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
                meeting = date(int(year), months.index(month) + 1, int(day))
            else:
                raise ValueError("unreviewed date format")
        except ValueError as exc:
            raise SchemaChanged("unverified meeting date") from exc
        if meeting < today or (meeting - today).days > 730:
            raise SchemaChanged("meeting date outside reviewed horizon")
        probabilities: list[dict[str, Any]] = []
        tolerance = Decimal(0)
        for (low, high), raw in zip(ranges, (cells[i] for i in probability_indices), strict=True):
            if not re.fullmatch(r"\d{1,3}(?:\.\d{1,4})?%", raw):
                raise SchemaChanged("invalid probability display")
            p = Decimal(raw[:-1])
            if not 0 <= p <= 100:
                raise SchemaChanged("probability outside range")
            tolerance += Decimal(1).scaleb(-len(raw[:-1].partition(".")[2])) / 2
            probabilities.append({"lower_bp": low, "upper_bp": high, "probability": str(p)})
        total = sum((Decimal(p["probability"]) for p in probabilities), Decimal(0))
        if abs(total - 100) > min(tolerance, Decimal("0.5")):
            raise SchemaChanged("probability total mismatch")
        for direction in (-1, 0, 1):
            subtotal = sum(
                (
                    Decimal(p["probability"])
                    for p in probabilities
                    if ((p["lower_bp"] > current[0]) - (p["lower_bp"] < current[0])) == direction
                ),
                Decimal(0),
            )
            if subtotal > 100:
                raise SchemaChanged("probability subtotal exceeds 100")
        meetings.append({"meeting_date": meeting.isoformat(), "probabilities": probabilities})
    dates = [m["meeting_date"] for m in meetings]
    if dates != sorted(set(dates)):
        raise SchemaChanged("duplicate or unordered meeting dates")
    hike = sum(
        (
            Decimal(p["probability"])
            for p in meetings[0]["probabilities"]
            if p["lower_bp"] > current[0]
        ),
        Decimal(0),
    )
    return {
        "series_id": SID,
        "value": str(hike),
        "source_event_at": None,
        "quality": "manual_review_required",
        "automated_trading_allowed": False,
        "details": {
            "current_lower_bp": current[0],
            "current_upper_bp": current[1],
            "meetings": meetings,
        },
    }


def fetch_fedwatch(contract: DOMContract, *, permit: Callable[[], None]) -> dict[str, Any]:
    contract.check(SOURCE)
    if not contract.frame_url:
        raise SchemaChanged("reviewed iframe URL required")
    frame_url(contract.frame_url)
    if contract.render_mode != "dynamic":
        raise SchemaChanged("FedWatch direct iframe requests disabled")
    from autoaxe_scraper.fedwatch_browser import fetch_rendered

    return fetch_rendered(contract, permit=permit)


def meeting_label_date(raw: str, *, today: date, numeric: bool = False) -> date:
    """Strict English visible tab/date label; compact two-digit years supported."""
    try:
        if numeric:
            # The Korean Current view tab joins month and two-digit year;
            # the displayed meeting date uses separate numeric D M YYYY.
            full = re.fullmatch(r"(\d{1,2}) (\d{1,2}) (\d{4})", raw)
            compact = re.fullmatch(r"(\d{1,2}) (\d{1,2})(\d{2})", raw)
            if full is not None:
                d, m, y = full.groups()
                result = date(int(y), int(m), int(d))
            elif compact is not None:
                d, m, y = compact.groups()
                result = date(2000 + int(y), int(m), int(d))
            else:
                raise ValueError("unreviewed numeric meeting label")
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            result = date.fromisoformat(raw)
        else:
            match = re.fullmatch(r"(\d{1,2}) ([A-Z][a-z]{2}) ?(\d{2}|\d{4})", raw)
            if match is None:
                raise ValueError("unreviewed meeting label")
            day, month, year = match.groups()
            months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
            result = date(
                int(year) + (2000 if len(year) == 2 else 0), months.index(month) + 1, int(day)
            )
        if not 0 <= (result - today).days <= 730:
            raise ValueError("meeting outside horizon")
        return result
    except ValueError as exc:
        raise SchemaChanged("invalid FedWatch meeting date label") from exc


def parse_meeting_rows(
    meeting: date, heads: list[str], rows: list[list[str]], *, today: date, now_header: str
) -> dict[str, Any]:
    """Normalize the Current-view vertical distribution, not comparison columns."""
    if (
        not 2 <= len(heads) <= 8
        or heads[0] != "Target Rate (bps)"
        or now_header == heads[0]
        or heads.count(now_header) != 1
        or not 1 <= len(rows) <= 81
    ):
        raise SchemaChanged("FedWatch meeting table header or row count changed")
    index = heads.index(now_header)
    bands, values, current = [], [], []
    for row in rows:
        if len(row) != len(heads):
            raise SchemaChanged("FedWatch meeting table row width changed")
        raw = row[0]
        label = raw.removesuffix(" (Current)")
        bp(label)
        if raw != label:
            current.append(label)
        bands.append(label)
        raw_value = row[index]
        if not re.fullmatch(r"\d{1,3}(?:\.\d{1,4})?%?", raw_value):
            raise SchemaChanged("invalid current meeting probability")
        values.append(raw_value if raw_value.endswith("%") else raw_value + "%")
    if len(current) != 1:
        raise SchemaChanged("missing or ambiguous current target range")
    return parse_display(
        "Target Rate - Probabilities",
        current[0],
        ["Meeting Date", *bands],
        [[meeting.isoformat(), *values]],
        today=today,
    )

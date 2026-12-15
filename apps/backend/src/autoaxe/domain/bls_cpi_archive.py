"""Read-only identity check for BLS archived CPI-U Table 1.

Not an ingestion adapter. The printed embargo is not independently verified
first availability; archived bytes may change. No backdating or finality claim.
"""

import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

from autoaxe.domain.types import utc_datetime

MAX_BYTES = 4_000_000
URL = re.compile(r"https://www\.bls\.gov/news\.release/archives/cpi_([0-9]{8})\.htm")
MONTHS = (
    "January February March April May June July August September October November December"
).split()
MONTH = "|".join(MONTHS)
WEEKDAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
EMBARGO = re.compile(
    r"Transmission of material in this release is embargoed until "
    rf"([0-9]{{1,2}}):([0-9]{{2}}) a\.m\. \(ET\) ({'|'.join(WEEKDAYS)}), "
    rf"({MONTH}) ([0-9]{{1,2}}), ([0-9]{{4}}) (USDL-[0-9]{{2}}-[0-9]{{4}})"
)
HEADING = re.compile(rf"CONSUMER PRICE INDEX - ({MONTH.upper()}) ([0-9]{{4}})")
SKIP = {"head", "script", "style", "template", "noscript", "svg"}


@dataclass
class Cell:
    tag: str
    attrs: dict[str, str | None]
    parts: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join("".join(self.parts).split())


@dataclass
class Table:
    caption: list[str] = field(default_factory=list)
    rows: list[list[Cell]] = field(default_factory=list)


class Tables(HTMLParser):
    """Text-only, no execution. Reject ambiguous nested/unfinished table markup."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[Table] = []
        self.table: Table | None = None
        self.row: list[Cell] | None = None
        self.cell: Cell | None = None
        self.in_caption = False
        self.skipped: list[str] = []
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in SKIP:
            self.skipped.append(tag)
        if self.skipped:
            return
        if tag == "table":
            if self.table is not None:
                raise ValueError("nested CPI archive table")
            self.table = Table()
        elif self.table is not None:
            if tag == "caption":
                if self.in_caption or self.table.caption:
                    raise ValueError("ambiguous table caption")
                self.in_caption = True
            elif tag == "tr":
                if self.row is not None:
                    raise ValueError("nested table row")
                self.row = []
            elif tag in ("td", "th"):
                if self.row is None or self.cell is not None or len(dict(attrs)) != len(attrs):
                    raise ValueError("ambiguous table cell")
                self.cell = Cell(tag, dict(attrs))

    def handle_endtag(self, tag: str) -> None:
        if self.skipped:
            if tag == self.skipped[-1]:
                self.skipped.pop()
            return
        if self.table is None:
            return
        if tag in ("td", "th"):
            if self.row is None or self.cell is None or self.cell.tag != tag:
                raise ValueError("unmatched table cell")
            self.row.append(self.cell)
            self.cell = None
        elif tag == "tr":
            if self.row is None or self.cell is not None:
                raise ValueError("unfinished table row")
            self.table.rows.append(self.row)
            self.row = None
        elif tag == "caption":
            self.in_caption = False
        elif tag == "table":
            if self.row is not None or self.cell is not None or self.in_caption:
                raise ValueError("unfinished table")
            self.tables.append(self.table)
            self.table = None

    def handle_data(self, data: str) -> None:
        if self.skipped:
            return
        self.text.append(data)
        if self.table is not None and self.in_caption:
            self.table.caption.append(data)
        if self.cell is not None:
            self.cell.parts.append(data)

    def finish(self) -> None:
        self.close()
        if self.skipped or self.table is not None:
            raise ValueError("unfinished archive markup")


def _one[T](items: list[T]) -> T:
    if len(items) != 1:
        raise ValueError("missing or ambiguous CPI evidence")
    return items[0]


def qualify_cpi_archive(raw: bytes, url: str, received_at: datetime) -> dict[str, object]:
    """Check source/period/column/row identity and preserve distinct timestamps."""
    received = utc_datetime(received_at)
    match = URL.fullmatch(url)
    if match is None or not 1 <= len(raw) <= MAX_BYTES:
        raise ValueError("invalid BLS archive URL or size")
    url_day = datetime.strptime(match[1], "%m%d%Y").date()
    parser = Tables()
    parser.feed(raw.decode("utf-8", errors="strict"))
    parser.finish()
    text = " ".join(" ".join(parser.text).split())
    release = _one(list(EMBARGO.finditer(text)))
    release_day = date(int(release[6]), MONTHS.index(release[4]) + 1, int(release[5]))
    if release_day != url_day or WEEKDAYS[release_day.weekday()] != release[3]:
        raise ValueError("archive URL and printed release day mismatch")
    embargo = datetime(
        release_day.year,
        release_day.month,
        release_day.day,
        int(release[1]),
        int(release[2]),
        tzinfo=ZoneInfo("America/New_York"),
    ).astimezone(UTC)
    if embargo > received or int(release[1]) not in range(1, 12):
        raise ValueError("invalid or future printed embargo")
    if release[7][5:7] != str(release_day.year)[-2:]:
        raise ValueError("release identifier year mismatch")
    heading = _one(list(HEADING.finditer(text)))
    period = date(int(heading[2]), [m.upper() for m in MONTHS].index(heading[1]) + 1, 1)
    if period >= release_day.replace(day=1):
        raise ValueError("observation month not before release month")
    caption = (
        "Table 1. Consumer Price Index for All Urban Consumers (CPI-U): U.S. city average, "
        f"by expenditure category, {MONTHS[period.month - 1]} {period.year} "
        "[1982-84=100, unless otherwise noted]"
    )
    table = _one([t for t in parser.tables if " ".join("".join(t.caption).split()) == caption])
    # The official two-level column headings have explicit id/header bindings.
    # Never use a guessed column number or the percent-change table.
    cells = [cell for row in table.rows for cell in row]
    group = _one([c for c in cells if c.tag == "th" and c.text == "Unadjusted indexes"])
    group_id = group.attrs.get("id")
    if not group_id or group.attrs.get("colspan") != "3":
        raise ValueError("unexpected unadjusted-index group")
    month_label = MONTHS[period.month - 1][:3] + "." + str(period.year)
    if period.month == 5:
        month_label = "May" + str(period.year)
    column = _one(
        [
            c
            for c in cells
            if c.tag == "th"
            and "".join(c.text.split()) == month_label
            and c.attrs.get("headers") == group_id
        ]
    )
    column_id = column.attrs.get("id")
    row = _one([r for r in table.rows if r and r[0].tag == "th" and r[0].text == "All items"])
    row_id = row[0].attrs.get("id")
    if not column_id or not row_id or len({group_id, column_id, row_id}) != 3:
        raise ValueError("missing or conflicting CPI semantic headers")
    for ident in (group_id, column_id, row_id):
        _one([c for c in cells if c.attrs.get("id") == ident])
    value_cell = _one(
        [
            c
            for c in row
            if c.tag == "td"
            and (headers := (c.attrs.get("headers") or "").split())
            and len(headers) == 3
            and set(headers) == {group_id, column_id, row_id}
        ]
    )
    if not re.fullmatch(r"[1-9][0-9]{0,3}\.[0-9]{3}", value_cell.text):
        raise ValueError("invalid or missing unadjusted CPI index")
    return {
        "source_id": "bls",
        "series_id": "CUUR0000SA0",
        "observation_month": period.isoformat()[:7],
        "unit": "index_1982_84_100",
        "adjustment": "not_seasonally_adjusted",
        "archived_index": value_cell.text,
        "source_url": url,
        "raw_sha256": hashlib.sha256(raw).hexdigest(),
        "printed_embargo_utc": embargo.isoformat(),
        "release_id": release[7],
        "received_at_utc": received.isoformat(),
        "released_at": None,
        "first_seen_at": None,
        "available_at": None,
        "finality_verified": False,
        "current_source_rights": "unverified",
        "promotion_authorized": False,
    }

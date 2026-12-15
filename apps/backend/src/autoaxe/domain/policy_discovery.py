"""Offline, bounded policy discovery using documented official index identities.

These parsers identify *candidate* documents, not approved decisions or release
times. Live index layout and coverage must be qualified separately. Transport,
source reservations and independent review remain the caller's responsibility.
"""

import re
from datetime import date, datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from autoaxe.domain.policy_decision_scope import MONTHS, validate_decision_url
from autoaxe.domain.types import utc_datetime

POLICY_INDEX_URLS = {
    "fed": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
    "boe": "https://www.bankofengland.co.uk/rss/news",
    "ecb": "https://www.ecb.europa.eu/rss/press.html",
}
MAX_INDEX_BYTES = 4_000_000
MAX_LINKS = 4096
MAX_CANDIDATES = 64
MAX_HREF = 512
MAX_LABEL = 1024
MAX_MARKUP_DEPTH = 64
_SKIP = frozenset({"head", "script", "style", "template", "noscript", "svg"})
_MONTH = "|".join(MONTHS)
_DATE = re.compile(
    rf"\b(?:(?P<iso>[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})"
    rf"|(?P<d>[0-9]{{1,2}}) (?P<m>{_MONTH}) (?P<y>[0-9]{{4}})"
    rf"|(?P<usm>{_MONTH}) (?P<usd>[0-9]{{1,2}}),? (?P<usy>[0-9]{{4}}))\b",
    re.IGNORECASE,
)
_FED = re.compile(r"/newsevents/pressreleases/monetary([0-9]{8})a\.htm")
_ECB = re.compile(r"/press/pr/date/([0-9]{4})/html/ecb\.mp([0-9]{6})~[a-f0-9]{10}\.en\.html")
_BOE_URL = re.compile(
    rf"https://www\.bankofengland\.co\.uk/monetary-policy-summary-and-minutes/"
    rf"([0-9]{{4}})/({_MONTH})-([0-9]{{4}})"
)
_BOE_TITLE = re.compile(
    rf"(?:[^\n]+ - )?({_MONTH}) ([0-9]{{4}}) monetary policy summary and minutes"
)
_BOE_MEETING_DATE = rf"[0-9]{{1,2}} (?:{_MONTH}) [0-9]{{4}}"
_BOE_SUMMARY = re.compile(rf"monetary policy summary, (?:{_MONTH}) [0-9]{{4}}")
_BOE_OPENING = re.compile(
    rf"at its meeting ending on ({_BOE_MEETING_DATE}), "
    r"the (?:mpc|monetary policy committee(?: \(mpc\))?) voted\b.+"
)
_BOE_MINUTES = re.compile(
    rf"minutes of the monetary policy committee meeting ending on ({_BOE_MEETING_DATE})"
)


def _plain(value: str) -> str:
    return " ".join(value.split()).casefold()


def _dates(text: str) -> set[date]:
    """Only explicit complete dates; never derive a day from a month or RSS timestamp."""
    result: set[date] = set()
    for match in _DATE.finditer(_plain(text)):
        try:
            if match["iso"]:
                result.add(date.fromisoformat(match["iso"]))
            else:
                month = MONTHS.index(match["m"] or match["usm"]) + 1
                result.add(
                    date(int(match["y"] or match["usy"]), month, int(match["d"] or match["usd"]))
                )
        except ValueError:
            # An invalid explicit date must not be replaced with a guessed one.
            raise ValueError("invalid policy date evidence") from None
    return result


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.count = 0
        self.skip: list[str] = []
        self.href: str | None = None
        self.label = ""
        self.in_anchor = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP:
            self.skip.append(tag)
            if len(self.skip) > MAX_MARKUP_DEPTH:
                raise ValueError("policy index markup exceeds bound")
        if self.skip or tag != "a":
            return
        self.count += 1
        if self.count > MAX_LINKS or self.in_anchor:
            raise ValueError("invalid or oversized policy index links")
        self.in_anchor = True
        hrefs = [value for name, value in attrs if name == "href"]
        self.href = hrefs[0] if len(hrefs) == 1 else None
        self.label = ""

    def handle_endtag(self, tag: str) -> None:
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
            return
        if tag == "a" and self.in_anchor:
            if self.href and len(self.href) <= MAX_HREF and len(self.label) <= MAX_LABEL:
                self.links.append((self.href, self.label))
            self.in_anchor = False
            self.href = None
            self.label = ""

    def handle_data(self, data: str) -> None:
        if self.in_anchor and not self.skip:
            self.label = (self.label + " " + data)[: MAX_LABEL + 1]

    def finish(self) -> list[tuple[str, str]]:
        self.close()
        if self.skip or self.in_anchor:
            raise ValueError("unclosed policy index markup")
        return self.links


def _rss_links(text: str) -> list[tuple[str, str]]:
    # Never permit a DTD, entity declaration or XML include processing. The
    # standard parser receives only bounded UTF-8 text and no external resolver.
    if re.search(r"<!\s*(?:doctype|entity)\b", text, re.IGNORECASE):
        raise ValueError("unsupported policy RSS declaration")
    try:
        root = ElementTree.fromstring(text)
    except (ElementTree.ParseError, RecursionError) as exc:
        raise ValueError("invalid policy RSS") from exc
    channels = root.findall("channel")
    if root.tag != "rss" or root.get("version") != "2.0" or len(channels) != 1:
        raise ValueError("unrecognized policy RSS shape")
    links: list[tuple[str, str]] = []
    for count, item in enumerate(channels[0].iterfind("item"), 1):
        if count > MAX_LINKS:
            raise ValueError("oversized policy RSS")
        urls, titles = item.findall("link"), item.findall("title")
        if len(urls) != 1 or len(titles) != 1 or len(urls[0]) or len(titles[0]):
            raise ValueError("ambiguous policy RSS item")
        href, label = urls[0].text or "", titles[0].text or ""
        if not href.strip() or not label.strip() or len(href) > MAX_HREF or len(label) > MAX_LABEL:
            raise ValueError("invalid policy RSS item")
        links.append((href, label))
    if not links:
        raise ValueError("empty policy RSS channel")
    return links


def boe_url_month(url: str) -> date:
    """Validate the canonical monthly URL without inventing a meeting day."""
    match = _BOE_URL.fullmatch(url)
    if not match or match[1] != match[3]:
        raise ValueError("unrecognized BoE monthly document URL")
    month = date(int(match[1]), MONTHS.index(match[2]) + 1, 1)
    # Day 1 is only a month representation for exact path validation, never
    # a decision date. Reuse the explicit URL contract before any body GET.
    validate_decision_url("boe", url, month)
    return month


def parse_boe_news_index(raw: bytes, now: datetime) -> tuple[str, ...]:
    """Official rolling news RSS; identify monthly URLs, never use pubDate."""
    today = utc_datetime(now).date()
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_INDEX_BYTES:
        raise ValueError("invalid BoE news index size")
    text = raw.decode("utf-8-sig", errors="strict")
    if "\x00" in text:
        raise ValueError("invalid BoE news index encoding")
    by_month: dict[date, str] = {}
    for href, label in _rss_links(text):
        title = _plain(label)
        if (
            "monetary policy summary and minutes" not in title
            and "/monetary-policy-summary-and-minutes/" not in href.casefold()
        ):
            continue
        month = boe_url_month(href)
        match = _BOE_TITLE.fullmatch(title)
        if not match or date(int(match[2]), MONTHS.index(match[1]) + 1, 1) != month:
            raise ValueError("BoE news decision identity mismatch")
        if month > today:
            continue
        by_month[month] = href
        if len(by_month) > MAX_CANDIDATES:
            raise ValueError("BoE news candidate limit exceeded")
    return tuple(by_month[month] for month in sorted(by_month, reverse=True))


def boe_document_day(text: str, url: str) -> date:
    """Derive a meeting-ending day only from corroborating document body lines."""
    month = boe_url_month(url)
    if not 1 <= len(text.encode("utf-8")) <= 1_000_000 or "\x00" in text:
        raise ValueError("invalid BoE decision text")
    lines = [_plain(line) for line in text.splitlines() if line.strip()]
    heading = f"monetary policy summary, {MONTHS[month.month - 1]} {month.year}"
    headings = [i for i, line in enumerate(lines) if _BOE_SUMMARY.fullmatch(line)]
    minutes = [
        (i, match) for i, line in enumerate(lines) if (match := _BOE_MINUTES.fullmatch(line))
    ]
    if len(headings) != 1 or lines[headings[0]] != heading or len(minutes) != 1:
        raise ValueError("ambiguous BoE decision headings")
    i = headings[0]
    if i + 1 >= minutes[0][0]:
        raise ValueError("missing BoE decision summary")
    opening = _BOE_OPENING.fullmatch(lines[i + 1])
    if not opening or "bank rate" not in lines[i + 1]:
        raise ValueError("missing BoE meeting-ending identity")
    days = _dates(opening[1])
    if len(days) != 1 or days != _dates(minutes[0][1][1]):
        raise ValueError("conflicting BoE meeting-ending dates")
    day = next(iter(days))
    validate_decision_url("boe", url, day)
    return day


def _candidate(source: str, href: str, label: str) -> tuple[date, str] | None:
    if not href or len(href) > MAX_HREF or any(c.isspace() or ord(c) < 32 for c in href):
        return None
    # Reject normalization tricks before resolving relative links. Ignore <base>,
    # scheme-relative links, queries, fragments and encoded path variants.
    if any(c in href for c in ("\\", "%", "?", "#")) or href.startswith("//"):
        return None
    try:
        parsed = urlsplit(href)
        if parsed.scheme and (parsed.scheme != "https" or not parsed.netloc):
            return None
        if any(p in {".", ".."} for p in parsed.path.split("/")):
            return None
        url = urljoin(POLICY_INDEX_URLS[source], href)
        path = urlsplit(url).path
        title = _plain(label)
        if source == "fed":
            match = _FED.fullmatch(path)
            if not match or not (title in {"statement", "html"} or "fomc statement" in title):
                return None
            day = date(int(match[1][:4]), int(match[1][4:6]), int(match[1][6:]))
        elif source == "ecb":
            match = _ECB.fullmatch(path)
            if not match or title != "monetary policy decisions":
                return None
            day = date(int(match[1]), int(match[2][2:4]), int(match[2][4:]))
        else:
            if "monetary policy summary" not in title or "minutes" not in title:
                return None
            if re.search(r"\b(?:published|publication|updated|effective)\b", title):
                return None
            dates = _dates(label)
            if len(dates) != 1:
                return None
            day = next(iter(dates))
        validate_decision_url(source, url, day)
        if source != "boe" and (dates := _dates(label)) and dates != {day}:
            return None
        return day, url
    except ValueError:
        return None


def parse_policy_index(source: str, raw: bytes, now: datetime) -> tuple[tuple[date, str], ...]:
    """Return date-labelled identities; legacy BoE HTML is offline compatibility only.

    Automatic BoE collection exclusively uses parse_boe_news_index and body identity.
    """
    if source not in POLICY_INDEX_URLS or not isinstance(raw, bytes):
        raise ValueError("unsupported policy discovery source")
    today = utc_datetime(now).date()
    if not 1 <= len(raw) <= MAX_INDEX_BYTES:
        raise ValueError("invalid policy index size")
    text = raw.decode("utf-8-sig", errors="strict")
    if "\x00" in text:
        raise ValueError("invalid policy index encoding")
    if source == "ecb":
        links = _rss_links(text)
    else:
        parser = _Links()
        parser.feed(text)
        links = parser.finish()
    by_day: dict[date, str] = {}
    by_url: dict[str, date] = {}
    for href, label in links:
        candidate = _candidate(source, href, label)
        if candidate is None:
            # A rolling general press feed can legitimately contain no decisions.
            # However a recognizable decision item with inconsistent identity is
            # a changed or ambiguous contract, not a successful empty scan.
            if source == "ecb" and (
                _plain(label) == "monetary policy decisions" or _ECB.search(href)
            ):
                raise ValueError("policy RSS decision identity mismatch")
            continue
        day, url = candidate
        if day > today:
            continue
        if (day in by_day and by_day[day] != url) or (url in by_url and by_url[url] != day):
            raise ValueError("conflicting policy document identity")
        by_day[day] = url
        by_url[url] = day
        if len(by_day) > MAX_CANDIDATES:
            raise ValueError("policy index candidate limit exceeded")
    if not by_day and source != "ecb":
        raise ValueError("no recognized policy decisions in index")
    return tuple(sorted(by_day.items(), reverse=True))


def _press_identity(
    text: str,
    day: date,
    headings: set[str],
    rate_marker: str,
    *,
    allow_undated_navigation: bool = False,
) -> bool:
    # The official page may prepend several thousand characters of navigation.
    # Locate the unique exact heading, then require an explicit date in the
    # adjacent header lines, not an arbitrary date elsewhere on the page.
    lines = [_plain(line) for line in text.splitlines() if line.strip()]
    matches = [i for i, line in enumerate(lines) if line in headings]
    if not allow_undated_navigation and len(matches) != 1:
        return False
    qualified: list[int] = []
    for i in matches:
        nearby = lines[max(0, i - 2) : i] + lines[i + 1 : i + 3]
        dates = _dates(" ".join(nearby))
        # The observed ECB layout repeats the exact heading in undated
        # navigation. Ignore only that case; any dated conflicting or
        # ambiguous heading still fails closed.
        if allow_undated_navigation and not dates:
            continue
        if dates != {day} or not any(
            _DATE.fullmatch(line) and _dates(line) == {day} for line in nearby
        ):
            return False
        qualified.append(i)
    if len(qualified) != 1:
        return False
    # The substantive rate marker must follow the document heading; a mention
    # elsewhere in the site navigation or related links is not sufficient.
    i = qualified[0]
    end = next((other for other in matches if other > i), len(lines))
    return rate_marker in " ".join(lines[i + 1 : end])[:16_000]


def is_policy_document(source: str, text: str, url: str, day: date) -> bool:
    """Conservative discovery-only identity screen, not a decision/rate parser.

    Explicit reviewed captures retain their original review-required contract.
    No date, rate, effective time or public release timestamp is produced here.
    """
    try:
        validate_decision_url(source, url, day)
        if (
            not isinstance(text, str)
            or not 1 <= len(text.encode("utf-8")) <= 1_000_000
            or "\x00" in text
        ):
            return False
        if source == "fed":
            return _press_identity(
                text,
                day,
                {"fomc statement", "federal reserve issues fomc statement"},
                "federal funds rate",
            )
        if source == "ecb":
            return _press_identity(
                text,
                day,
                {"monetary policy decisions"},
                "deposit facility",
                allow_undated_navigation=True,
            )
        # A reference in an unrelated article is not a statement heading.
        # The bounded text renderer emits line/paragraph breaks for headings.
        heading = text[:1500]
        lines = {_plain(line) for line in heading.splitlines() if line.strip()}
        body = _plain(text)
        if _dates(heading) != {day}:
            return False
        if source == "boe":
            return "monetary policy summary and minutes" in lines and "bank rate" in body
        return False
    except (ValueError, TypeError):
        return False

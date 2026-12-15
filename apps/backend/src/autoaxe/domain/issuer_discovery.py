"""Pure discovery of the contracted NVIDIA quarterly earnings release URLs.

The official press-release RSS address is documented in Realtime_Quickstart.md.
This parser does not fetch, authorize, infer publication time, or extract guidance.
The existing reviewed explicit-URL intake remains independent.
"""

import re
from xml.etree import ElementTree

from autoaxe.domain.reviewed_documents import validate_ir_url

IR_INDEX_URL = "https://nvidianews.nvidia.com/cats/press_release.xml"
MAX_INDEX_BYTES = 1_000_000
MAX_ITEMS = 256
MAX_RELEASES = 32
MAX_FIELD = 512
QUARTERS = {"first": 1, "second": 2, "third": 3, "fourth": 4}
_TITLE = re.compile(
    r"NVIDIA Announces Financial Results for (First|Second|Third|Fourth) Quarter Fiscal (20\d{2})",
    re.IGNORECASE | re.ASCII,
)
_URL_PERIOD = re.compile(r"-(first|second|third|fourth)-quarter-fiscal-(20\d{2})$", re.ASCII)


def _title_period(title: str) -> tuple[int, int] | None:
    match = _TITLE.fullmatch(" ".join(title.split()))
    return (int(match[2]), QUARTERS[match[1].lower()]) if match else None


def _url_period(url: str) -> tuple[int, int] | None:
    try:
        validate_ir_url(url)
    except ValueError:
        return None
    match = _URL_PERIOD.search(url)
    return (int(match[2]), QUARTERS[match[1]]) if match else None


def _field(item: ElementTree.Element, name: str) -> str:
    fields = item.findall(name)
    if len(fields) != 1 or len(fields[0]):
        raise ValueError("ambiguous issuer RSS field")
    value = fields[0].text or ""
    if not value.strip() or len(value) > MAX_FIELD:
        raise ValueError("invalid issuer RSS field")
    return value


def parse_ir_index(raw: bytes) -> tuple[str, ...]:
    """Return bounded, deduplicated exact release URLs, newest fiscal period first.

    Only RSS title/link fields are used. A recognized title or URL requires
    the other field to identify the same release. No relative URL resolution,
    XML external entities, publication timestamps or alternate sources.
    """
    if not raw or len(raw) > MAX_INDEX_BYTES:
        raise ValueError("invalid issuer RSS size")
    try:
        text = raw.decode("utf-8-sig", errors="strict")
        if "\x00" in text or re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.IGNORECASE):
            raise ValueError("unsupported issuer RSS declarations")
        root = ElementTree.fromstring(text)
    except (UnicodeError, ElementTree.ParseError) as exc:
        raise ValueError("invalid issuer RSS XML") from exc
    channels = root.findall("channel")
    if root.tag != "rss" or root.get("version") != "2.0" or len(channels) != 1:
        raise ValueError("unsupported issuer RSS structure")
    items = channels[0].findall("item")
    if not 1 <= len(items) <= MAX_ITEMS:
        raise ValueError("issuer RSS item limit")
    releases: dict[tuple[int, int], str] = {}
    for item in items:
        title = _field(item, "title")
        url = _field(item, "link")
        title_period = _title_period(title)
        url_period = _url_period(url)
        if title_period is None and url_period is None:
            continue  # Events, filings, and other press releases are not guidance.
        if title_period is None or title_period != url_period:
            raise ValueError("issuer RSS title/link identity mismatch")
        if title_period in releases and releases[title_period] != url:
            raise ValueError("conflicting issuer release identity")
        releases[title_period] = url
        if len(releases) > MAX_RELEASES:
            raise ValueError("issuer RSS release limit")
    return tuple(releases[period] for period in sorted(releases, reverse=True))


def is_ir_document(text: str, url: str) -> bool:
    """Require the fetched text to contain the exact quarterly release heading.

    This is a conservative identity check on the existing bounded text rendering,
    not proof of authenticity, correct guidance values or a publication timestamp.
    An unsupported rendering fails closed; explicit reviewed capture is unchanged.
    """
    period = _url_period(url)
    if (
        period is None
        or not text.strip()
        or len(text.encode("utf-8")) > 1_000_000
        or "\x00" in text
    ):
        return False
    # render_html emits paragraph breaks for block-level elements. Do not treat
    # a link/mention embedded within a longer sentence as an earnings heading.
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    headings = {match for part in paragraphs if (match := _title_period(part)) is not None}
    return headings == {period} and any(
        _title_period(part) is None
        and re.search(
            r"\b(?:revenue|gross margin|net income|earnings per share)\b", part, re.IGNORECASE
        )
        for part in paragraphs
    )

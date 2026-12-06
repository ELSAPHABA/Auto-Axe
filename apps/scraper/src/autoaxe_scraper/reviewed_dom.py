"""Explicit reviewed static DOM contract; synthetic selectors are never live defaults."""

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from scrapling import Selector

from autoaxe_scraper.parsers import DRAM_ITEMS, SchemaChanged, decimal, text
from autoaxe_scraper.policy import FEDWATCH_CN_URL, fixed_target

FIELDS = {
    "cme_fedwatch": {"iframe", "root", "title", "current", "table"},
    "naver": {"root", "symbol", "yield", "timestamp"},
    "dramexchange": {"root", "title", "table", "timestamp"},
}


@dataclass(frozen=True)
class DOMContract:
    source_id: str
    permission_version: int
    expires_at: datetime
    selectors: dict[str, str]
    frame_url: str | None = None
    render_mode: str = "static"
    futures_price_header: str | None = None
    meeting_date_format: str = "iso"
    postback_target: str | None = None
    session_path: str | None = None
    meeting_targets: tuple[str, ...] = ()
    current_probability_header: str | None = None
    grouped_current_view: bool = False
    native_redirect_flow: bool = False
    parent_url: str | None = None

    def check(self, source: str, version: int | None = None) -> None:
        if (
            source != self.source_id
            or self.expires_at <= datetime.now(UTC)
            or (version is not None and version != self.permission_version)
        ):
            raise SchemaChanged("reviewed DOM contract expired or scope changed")


def load_contract(source: str) -> DOMContract:
    path = os.getenv("AUTOAXE_SCRAPE_DOM_CONTRACT")
    digest = os.getenv("AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256")
    if not path or not digest:
        raise SchemaChanged("reviewed DOM contract required")
    with Path(path).open("rb") as stream:
        raw = stream.read(16385)
    if len(raw) > 16384 or hashlib.sha256(raw).hexdigest() != digest:
        raise SchemaChanged("DOM contract hash mismatch")
    data = json.loads(raw)
    session_flow = (
        source == "cme_fedwatch"
        and isinstance(data, dict)
        and type(data.get("version")) is int
        and data["version"] in (2, 3)
    )
    meeting_flow = (
        source == "cme_fedwatch"
        and isinstance(data, dict)
        and type(data.get("version")) is int
        and data["version"] in (4, 5, 6)
    )
    grouped_flow = meeting_flow and data["version"] in (5, 6)
    native_flow = grouped_flow and data["version"] == 6
    changed_path_flow = (session_flow and data["version"] == 3) or meeting_flow
    if (
        not isinstance(data, dict)
        or set(data)
        != (
            {
                "version",
                "source_id",
                "source_url",
                "permission_version",
                "expires_at",
                "evidence_ref",
                "selectors",
            }
            | (
                {"frame_url", "render_mode", "futures_price_header", "meeting_date_format"}
                if source == "cme_fedwatch"
                else set()
            )
            | ({"postback_target"} if session_flow else set())
            | ({"session_path"} if changed_path_flow else set())
            | ({"meeting_targets", "current_probability_header"} if meeting_flow else set())
        )
        or type(data["version"]) is not int
        or data["version"]
        != (
            6
            if native_flow
            else 5
            if grouped_flow
            else 4
            if meeting_flow
            else 3
            if changed_path_flow
            else 2
            if session_flow
            else 1
        )
        or data["source_id"] != source
        or source not in FIELDS
        or not isinstance(data["source_url"], str)
        or data["source_url"]
        not in (
            {fixed_target(source).url, FEDWATCH_CN_URL}
            if source == "cme_fedwatch"
            else {fixed_target(source).url}
        )
        or type(data["permission_version"]) is not int
        or data["permission_version"] < 1
        or not isinstance(data["evidence_ref"], str)
        or not 1 <= len(data["evidence_ref"].strip()) <= 512
        or not isinstance(data["selectors"], dict)
        or set(data["selectors"])
        != (
            {"iframe", "root", "table", "meeting_tabs", "meeting_date"}
            if meeting_flow
            else FIELDS[source] | ({"probabilities_tab"} if source == "cme_fedwatch" else set())
        )
        or any(
            not isinstance(s, str) or not 1 <= len(s) <= 256 or "::" in s
            for s in data["selectors"].values()
        )
    ):
        raise SchemaChanged("invalid reviewed DOM contract")
    expires = datetime.fromisoformat(data["expires_at"])
    if expires.utcoffset() is None:
        raise SchemaChanged("missing contract timezone")
    frame = data.get("frame_url")
    mode = data.get("render_mode", "static")
    if source == "cme_fedwatch":
        from autoaxe_scraper.fedwatch import frame_url

        if not isinstance(frame, str):
            raise SchemaChanged("reviewed FedWatch iframe URL required")
        if mode != "dynamic":
            raise SchemaChanged("FedWatch requires reviewed normal browser navigation")
        frame_url(frame)
        header = data["futures_price_header"]
        if header is not None and (
            not isinstance(header, str) or not 1 <= len(header.strip()) <= 80
        ):
            raise SchemaChanged("reviewed futures price header required")
        if data["meeting_date_format"] not in (
            ("numeric_dmy", "auto")
            if native_flow
            else ("numeric_dmy",)
            if grouped_flow
            else ("iso", "day_month_year")
        ):
            raise SchemaChanged("reviewed meeting date format required")
        if session_flow and (
            not isinstance(data["postback_target"], str)
            or not re.fullmatch(r"[A-Za-z0-9_]+(?:\$[A-Za-z0-9_]+)+", data["postback_target"])
            or len(data["postback_target"]) > 256
        ):
            raise SchemaChanged("reviewed postback target required")
        if changed_path_flow and data["session_path"] != "/User/QuikStrikeView.aspx":
            raise SchemaChanged("reviewed FedWatch session document path required")
        if meeting_flow:
            targets = data["meeting_targets"]
            now_header = data["current_probability_header"]
            if (
                not isinstance(targets, list)
                or not (0 if native_flow else 1) <= len(targets) <= 24
                or any(
                    not isinstance(t, str)
                    or len(t) > 256
                    or not re.fullmatch(r"[A-Za-z0-9_]+(?:\$[A-Za-z0-9_]+)+", t)
                    for t in targets
                )
                or len(set(targets)) != len(targets)
                or not isinstance(now_header, str)
                or not 1 <= len(now_header.strip()) <= 80
                or now_header == "Target Rate (bps)"
                or (grouped_flow and now_header != "NOW *")
                or header is not None
            ):
                raise SchemaChanged(
                    "reviewed FedWatch meeting targets and probability header required"
                )
    contract = DOMContract(
        source,
        data["permission_version"],
        expires,
        data["selectors"],
        frame,
        mode,
        data.get("futures_price_header"),
        data.get("meeting_date_format", "iso"),
        data.get("postback_target"),
        data.get("session_path"),
        tuple(data.get("meeting_targets", ())),
        data.get("current_probability_header"),
        grouped_flow,
        native_flow,
        FEDWATCH_CN_URL
        if source == "cme_fedwatch" and data["source_url"] == FEDWATCH_CN_URL
        else None,
    )
    contract.check(source)
    return contract


def one(node: Any, selector: str) -> Any:
    matches = node.css(selector)
    if len(matches) != 1:
        raise SchemaChanged("reviewed DOM selector absent or ambiguous")
    return matches[0]


def stamp(raw: str, *, dram: bool = False) -> str:
    try:
        if dram:
            match = re.fullmatch(
                r"Last Update:\s*([A-Z][a-z]{2})\.\s*([0-9]{1,2}) "
                r"([0-9]{4}) ([0-9]{2}:[0-9]{2}) \(GMT\+8\)(?: <Price Notice>)?",
                raw,
            )
            if not match:
                raise ValueError("unverified update label")
            month, day, year, hm = match.groups()
            months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
            value = datetime.fromisoformat(
                f"{year}-{months.index(month) + 1:02}-{int(day):02}T{hm}"
            )
            value = value.replace(tzinfo=timezone(timedelta(hours=8)))
        else:
            value = datetime.fromisoformat(raw)
        if value.utcoffset() is None or value > datetime.now(UTC):
            raise ValueError("missing timezone or future source time")
        return value.astimezone(UTC).isoformat()
    except ValueError as exc:
        raise SchemaChanged("invalid displayed source timestamp") from exc


def parse_reviewed(contract: DOMContract, html: str) -> Any:
    contract.check(contract.source_id)
    if len(html.encode("utf-8")) > 1_000_000:
        raise SchemaChanged("HTML exceeds limit")
    selectors = contract.selectors
    root = one(Selector(html), selectors["root"])

    def get(key: str) -> str:
        return text(one(root, selectors[key]))

    if contract.source_id == "naver":
        if get("symbol") != "US2YT=RR":
            raise SchemaChanged("Naver symbol mismatch")
        return {
            "series_id": "UST_2Y_NAVER",
            "value": decimal(get("yield")),
            "source_event_at": stamp(get("timestamp")),
            "quality": "manual_review_required",
        }
    if contract.source_id != "dramexchange" or get("title") != "Module Spot Price":
        raise SchemaChanged("wrong price section")
    source_at = stamp(get("timestamp"), dram=True)
    rows = one(root, selectors["table"]).css("tr")
    if not rows:
        raise SchemaChanged("missing module rows")
    # The public module table uses td.tab_title rather than th headers.
    header = rows[0].css("th")
    if not header:
        header = rows[0].css("td.tab_title")
        if len(header) != len(rows[0].css("td")):
            raise SchemaChanged("module header mismatch")
    columns = [text(cell) for cell in header]
    if columns.count("Item") != 1 or columns.count("Session Average") != 1:
        raise SchemaChanged("module header mismatch")
    result = {}
    for row in rows[1:]:
        cells = row.css("td")
        if len(cells) != len(columns):
            raise SchemaChanged("module row shape mismatch")
        item = text(cells[columns.index("Item")])
        if item not in DRAM_ITEMS:
            continue
        sid = DRAM_ITEMS[item]
        value = decimal(text(cells[columns.index("Session Average")]))
        if sid in result or Decimal(value) <= 0:
            raise SchemaChanged("duplicate or invalid module price")
        result[sid] = {
            "series_id": sid,
            "value": value,
            "item": item,
            "source_event_at": source_at,
            "unit": None,
            "unit_verified": False,
            "source_id": "dramexchange",
            "quality": "manual_review_required",
        }
    if set(result) != set(DRAM_ITEMS.values()):
        raise SchemaChanged("missing required module")
    return [result[sid] for sid in sorted(result)]

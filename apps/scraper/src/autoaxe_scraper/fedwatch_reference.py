"""Reference-shaped QuikStrike DOM/text extraction and optional local JSON/CSV exports.

The browser owns all networking. Parsing is intentionally separate from the
strict Auto-Axe broker candidate: comparative columns are preserved only in
the reference-shaped snapshot, not silently treated as new observations.
"""

import csv
import io
import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from playwright.sync_api import Frame

from autoaxe_scraper.fedwatch import bp, meeting_label_date, parse_meeting_rows
from autoaxe_scraper.parsers import SchemaChanged

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
)
CSV_HEADER = (
    "snapshot_date",
    "meeting_date",
    "rate_range",
    "prob_now",
    "prob_1d",
    "prob_1w",
    "prob_1m",
    "is_most_likely",
    "contract",
    "mid_price",
    "current_target_rate",
)
RATE = re.compile(r"^\d{1,4}\s*[-–]\s*\d{1,4}(?:\s*\(Current\))?$", re.I)
DATE = re.compile(
    r"(?P<day>\d{1,2})\s*(?P<month>\d{1,2}月|\d{1,2}|[A-Za-z]{3,9})"
    r"\s*(?P<year>\d{4}|\d{2})"
)
PERCENT = re.compile(r"^\d{1,3}(?:\.\d{1,4})?\s*%?$")


def parse_date(raw: str, *, today: date) -> date:
    """Accept numeric, Chinese and English month labels without guessing years."""
    label = " ".join(raw.replace("\u00a0", " ").split())
    match = DATE.search(label)
    if match:
        day = int(match["day"])
        month_raw = match["month"].removesuffix("月")
        if month_raw.isdigit():
            month = int(month_raw)
        else:
            names = "jan feb mar apr may jun jul aug sep oct nov dec".split()
            try:
                month = names.index(month_raw[:3].lower()) + 1
            except ValueError as exc:
                raise SchemaChanged("FedWatch meeting month not recognized") from exc
        year = int(match["year"])
        if year < 100:
            year += 2000
        try:
            result = date(year, month, day)
        except ValueError as exc:
            raise SchemaChanged("invalid FedWatch meeting date") from exc
    else:
        result = meeting_label_date(label, today=today, numeric=True)
    if not 0 <= (result - today).days <= 730:
        raise SchemaChanged("FedWatch meeting date outside horizon")
    return result


def probability(raw: Any) -> str:
    if not isinstance(raw, str) or not PERCENT.fullmatch(raw.strip()):
        raise SchemaChanged("missing or invalid displayed FedWatch probability")
    value = raw.strip().removesuffix("%").strip()
    try:
        if not 0 <= Decimal(value) <= 100:
            raise SchemaChanged("probability outside 0-100")
    except InvalidOperation as exc:
        raise SchemaChanged("invalid probability") from exc
    return value


def display_snapshot(frame: Frame) -> dict[str, Any]:
    """Observe visible table cells; do not depend on a particular CSS class set."""
    result: dict[str, Any] = frame.evaluate(
        """() => {
          const visible = (el) => {
            const s = getComputedStyle(el);
            return s.display !== 'none' && s.visibility !== 'hidden'
              && el.getClientRects().length > 0;
          };
          const tables = Array.from(document.querySelectorAll('table'))
            .filter(visible).slice(0, 120).map(t => ({
              rows: Array.from(t.rows).filter(visible).slice(0, 100)
                .map(r => Array.from(r.cells).filter(visible)
                  .map(c => (c.innerText || c.textContent || '').trim()))
            }));
          const dateEl = document.querySelector('#date');
          return {
            tables,
            text: (document.body?.innerText || '').slice(0, 100000),
            dateHint: dateEl && visible(dateEl) ? (dateEl.innerText || '').trim() : ''
          };
        }"""
    )
    return result


def extract_rows(snapshot: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """Find the rate grid using the reference's Target Rate (bps) heading.

    A separate PROBABILITY heading is not required: some QuikStrike layouts
    render it in another row or table. Still require actual visible rate
    ranges and numeric probabilities before accepting a table.
    """
    for table in snapshot.get("tables", []):
        rows = table.get("rows", [])
        heading = " ".join(" ".join(str(cell) for cell in row) for row in rows[:3])
        if not re.search(r"target\s+rate\s*\(\s*bps\s*\)", heading, re.I):
            continue
        output: list[dict[str, Any]] = []
        stamp = ""
        for row in rows:
            if not row:
                continue
            label = " ".join(row[0].split())
            if label.startswith("* Data"):
                stamp = label
            if not RATE.fullmatch(label) or len(row) < 2:
                continue
            if label.casefold().endswith("(current)"):
                label = label[: -len("(current)")].strip() + " (Current)"
            output.append(
                {
                    "range": label,
                    "now": probability(row[1]),
                    "day1": probability(row[2]) if len(row) > 2 and row[2].strip() else None,
                    "week1": probability(row[3]) if len(row) > 3 and row[3].strip() else None,
                    "month1": probability(row[4]) if len(row) > 4 and row[4].strip() else None,
                }
            )
        if output:
            return output, stamp
    return [], ""


def extract_text_rows(text: str) -> list[dict[str, Any]]:
    """Conservative reference-style text fallback, never filling gaps with zeros."""
    output = []
    for line in text.splitlines():
        line = line.strip()
        match = re.match(r"^(\d{1,4}[-–]\d{1,4}(?:\s*\(Current\))?)\s+(.+)$", line)
        if not match:
            continue
        values = re.findall(r"\d{1,3}(?:\.\d{1,4})?\s*%", match[2])
        if not values:
            continue
        output.append(
            {
                "range": match[1],
                "now": probability(values[0]),
                "day1": probability(values[1]) if len(values) > 1 else None,
                "week1": probability(values[2]) if len(values) > 2 else None,
                "month1": probability(values[3]) if len(values) > 3 else None,
            }
        )
    return output


def metadata(snapshot: dict[str, Any]) -> dict[str, str]:
    found: dict[str, str] = {}
    for table in snapshot.get("tables", []):
        rows = table.get("rows", [])
        heading = " ".join(" ".join(map(str, row)) for row in rows[:2])
        if "Meeting Date" not in heading:
            continue
        for row in rows[1:]:
            values = [str(c).strip() for c in row]
            if len(values) >= 4 and DATE.search(values[0]):
                found.update(
                    meeting_date=values[0],
                    contract=values[1],
                    expires=values[2],
                    mid_price=values[3],
                )
                return found
    text = snapshot.get("text", "")
    pattern = (
        r"(\d{1,2}\s*(?:\d{1,2}月|[A-Za-z]{3,9})\s*\d{2,4})"
        r"\s+([A-Za-z0-9]+)\s+"
        r"(\d{1,2}\s*(?:\d{1,2}月|[A-Za-z]{3,9})\s*\d{2,4})"
        r"\s+(\d+(?:\.\d+)?)"
    )
    if match := re.search(pattern, text):
        found.update(meeting_date=match[1], contract=match[2], expires=match[3], mid_price=match[4])
    return found


def displayed_meeting_date(snapshot: dict[str, Any], *, today: date) -> date:
    """Read the actual displayed date, never the requested meeting tab label.

    The visible meeting-info grid and a visible date indicator are independent
    sources. Disagreeing values are not evidence of a completed postback.
    """
    info_date = metadata(snapshot).get("meeting_date")
    indicator_date = snapshot.get("dateHint")
    observed = [
        parse_date(raw, today=today)
        for raw in (info_date, indicator_date)
        if isinstance(raw, str) and raw.strip()
    ]
    if not observed:
        raise SchemaChanged("FedWatch displayed meeting date unavailable")
    if len(set(observed)) != 1:
        raise SchemaChanged("FedWatch displayed meeting dates disagree")
    return observed[0]


def displayed_summary(text: str) -> dict[str, str] | None:
    """Use the visible EASE / NO CHANGE / HIKE table when it is present."""
    lines = [" ".join(line.split()) for line in text.splitlines()]
    for index, line in enumerate(lines):
        upper = line.upper()
        if not all(heading in upper for heading in ("EASE", "NO CHANGE", "HIKE")):
            continue
        for candidate in lines[index + 1 : index + 4]:
            matches = re.findall(r"\d{1,3}(?:\.\d{1,4})?\s*%", candidate)
            if len(matches) >= 3:
                return {
                    key: probability(raw)
                    for key, raw in zip(("ease", "no_change", "hike"), matches[:3], strict=True)
                }
        return None
    return None


def parse_meeting(
    snapshot: dict[str, Any], tab_label: str, *, today: date
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return full tracker-shaped record and strict Auto-Axe single-meeting candidate."""
    info = metadata(snapshot)
    meeting = displayed_meeting_date(snapshot, today=today)
    rows, stamp = extract_rows(snapshot)
    if not rows:
        rows = extract_text_rows(snapshot.get("text", ""))
    if not 1 <= len(rows) <= 81:
        raise SchemaChanged("no valid FedWatch target rate rows")
    current = [r["range"] for r in rows if r["range"].endswith("(Current)")]
    if len(current) != 1:
        raise SchemaChanged("FedWatch current rate marker absent or ambiguous")
    # Existing normalizer checks probability sums, range continuity and current bands.
    normalized = parse_meeting_rows(
        meeting,
        ["Target Rate (bps)", "NOW *"],
        [[r["range"], r["now"]] for r in rows],
        today=today,
        now_header="NOW *",
    )
    for key in ("day1", "week1", "month1"):
        present = [row[key] is not None for row in rows]
        if any(present) and not all(present):
            raise SchemaChanged("partially populated FedWatch comparison distribution")
        if all(present):
            values = [Decimal(row[key]) for row in rows]
            if any(values):
                tolerance = sum(
                    (Decimal(1).scaleb(-len(row[key].partition(".")[2])) / 2 for row in rows),
                    Decimal(0),
                )
                if abs(sum(values, Decimal(0)) - 100) > min(tolerance, Decimal("0.5")):
                    raise SchemaChanged("comparison distribution probability total mismatch")
    target = current[0].removesuffix(" (Current)")
    band = bp(target)
    totals = {"ease": Decimal(0), "no_change": Decimal(0), "hike": Decimal(0)}
    for row in rows:
        lower, _ = bp(row["range"].removesuffix(" (Current)"))
        direction = "ease" if lower < band[0] else "hike" if lower > band[0] else "no_change"
        totals[direction] += Decimal(row["now"])
    visible_summary = displayed_summary(snapshot.get("text", ""))
    if visible_summary is not None:
        if any(
            abs(Decimal(visible_summary[key]) - value) > Decimal("0.5")
            for key, value in totals.items()
        ):
            raise SchemaChanged("FedWatch visible summary disagrees with rate distribution")
        summary = visible_summary
    else:
        # Reference exporter records a summary even when only the target-rate
        # grid is visible; these totals are exactly derivable from NOW.
        summary = {key: str(value) for key, value in totals.items()}
    record = {
        "tab_label": tab_label,
        "meeting_date": meeting.isoformat(),
        "contract": info.get("contract", ""),
        "mid_price": info.get("mid_price", ""),
        "current_target": target,
        "timestamp": stamp or "",
        "summary": summary,
        "rate_probabilities": rows,
    }
    return record, normalized


def write_snapshots(
    meetings: list[dict[str, Any]],
    output_dir: Path,
    *,
    source_url: str,
    snapshot_date: date | None = None,
) -> tuple[Path, Path, int]:
    """Reference daily/YYYY-MM-DD.json and fedwatch_history.csv, local opt-in only.

    Unlike the reference, replace the existing snapshot date's CSV rows to
    avoid duplicate history on a second run that same day.
    """
    day = snapshot_date or datetime.now(UTC).date()
    if not 1 <= len(meetings) <= 24:
        raise SchemaChanged("cannot export partial FedWatch capture")
    dates = [m["meeting_date"] for m in meetings]
    if dates != sorted(set(dates)):
        raise SchemaChanged("cannot export duplicate or unordered meetings")
    daily = output_dir / "daily" / f"{day.isoformat()}.json"
    history = output_dir / "fedwatch_history.csv"
    daily.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "snapshot_date": day.isoformat(),
        "scrape_time": datetime.now(UTC).isoformat(),
        "source_url": source_url,
        "num_meetings": len(meetings),
        "meetings": meetings,
    }
    # The reference writes plain UTF-8 JSON plus a historical flat CSV.
    rows: list[dict[str, str]] = []
    for meeting in meetings:
        maximum = max(Decimal(row["now"]) for row in meeting["rate_probabilities"])
        for row in meeting["rate_probabilities"]:
            rows.append(
                dict(
                    snapshot_date=day.isoformat(),
                    meeting_date=meeting["meeting_date"],
                    rate_range=row["range"],
                    prob_now=row["now"],
                    prob_1d=row["day1"] or "",
                    prob_1w=row["week1"] or "",
                    prob_1m=row["month1"] or "",
                    is_most_likely="1" if maximum > 0 and Decimal(row["now"]) == maximum else "0",
                    contract=meeting["contract"],
                    mid_price=meeting["mid_price"],
                    current_target_rate=meeting["current_target"],
                )
            )
    existing: list[dict[str, str]] = []
    if history.is_file():
        with history.open(encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream)
            if tuple(reader.fieldnames or ()) != CSV_HEADER:
                raise SchemaChanged("existing FedWatch history CSV header changed")
            existing = [row for row in reader if row["snapshot_date"] != day.isoformat()]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_HEADER)
    writer.writeheader()
    writer.writerows([*existing, *rows])
    # Write verified CSV first; a failed write never marks a new JSON successful.
    history.write_text(output.getvalue(), encoding="utf-8")
    daily.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    return daily, history, len(rows)

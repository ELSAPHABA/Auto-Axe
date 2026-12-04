"""Independent, bounded reader of the user-selected third-party daily archive.

Never treats a tracker capture time as a CME source timestamp. No tracker code
or market data is bundled; all external reads require a separate broker lease.
"""

import csv
import io
import json
import os
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from autoaxe_scraper.fedwatch import bp
from autoaxe_scraper.parsers import SchemaChanged
from autoaxe_scraper.transport import (
    PinnedHTTPS,
    ProviderHTTPError,
    SourceBlocked,
    public_addresses,
)

SOURCE = "cme_fedwatch_archive"
SID = "US_FED_RATE_PROBABILITY_ARCHIVE"
HOST = "raw.githubusercontent.com"
ROOT = "/zuowood1234/cme-fedwatch-tracker/main/data/"
HISTORY = "fedwatch_history.csv"
ORIGIN = "https://www.cmegroup.cn/fed-watch/"
MAX_BYTES = 2_000_000
MAX_AGE_DAYS = 7
HEADER = (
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


def day(value: Any) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise SchemaChanged("invalid archive date")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise SchemaChanged("invalid archive date") from exc


def probability(value: Any) -> Decimal:
    if type(value) not in (str, int, Decimal):
        raise SchemaChanged("invalid archived probability type")
    raw = str(value)
    if not re.fullmatch(r"\d{1,3}(?:\.\d{1,4})?", raw):
        raise SchemaChanged("invalid archived probability")
    result = Decimal(raw)
    if not 0 <= result <= 100:
        raise SchemaChanged("archived probability outside range")
    return result


def label(value: Any) -> tuple[tuple[int, int], bool]:
    if not isinstance(value, str):
        raise SchemaChanged("invalid archive target label")
    marker = value.endswith(" (Current)")
    return bp(value.removesuffix(" (Current)")), marker


def check_comparison_columns(
    rows: list[dict[str, Any]], *, current_key: str, comparison_keys: tuple[str, ...]
) -> None:
    """Validate upstream comparison distributions without treating them as new snapshots.

    The tracker publishes independently rounded NOW / 1D / 1W / 1M columns.
    A wholly absent historical column is not a zero-percent distribution; a
    partially populated or malformed one is an invalid capture. This does not
    interpolate, normalize or publish the historical comparison values.
    """
    for key in (current_key, *comparison_keys):
        raw_values = [row.get(key) for row in rows]
        present = [value is not None and value != "" for value in raw_values]
        if not any(present) and key != current_key:
            continue
        if not all(present):
            raise SchemaChanged("incomplete archived comparison column")
        values = [probability(value) for value in raw_values]
        # The upstream tracker emits a full column of zeros for some older
        # 1M comparisons of distant meetings. No historical distribution was
        # published in that case; never interpret 0% each as a valid 0%-sum
        # distribution (nor apply this exception to the current NOW column).
        if key != current_key and all(value == 0 for value in values):
            continue
        tolerance = sum(
            (Decimal(1).scaleb(-len(str(value).partition(".")[2])) / 2 for value in raw_values),
            Decimal(0),
        )
        if abs(sum(values, Decimal(0)) - 100) > min(tolerance, Decimal("0.5")):
            raise SchemaChanged("archived comparison total mismatch")


def check_most_likely(rows: list[dict[str, str]]) -> None:
    """The CSV's highlight must agree with the actual maximum NOW probability."""
    flags = [row["is_most_likely"] for row in rows]
    if not any(flags):
        return  # Older snapshots may omit highlight metadata entirely.
    if any(flag not in {"0", "1"} for flag in flags):
        raise SchemaChanged("invalid archive most-likely marker")
    values = [probability(row["prob_now"]) for row in rows]
    highest = max(values)
    if [flag == "1" for flag in flags] != [v == highest and v > 0 for v in values]:
        raise SchemaChanged("archive most-likely marker disagrees with probabilities")


def normalize(
    snapshot: date, rows: list[tuple[date, str, Any]], *, today: date, file_format: str
) -> dict[str, Any]:
    if not 0 <= (today - snapshot).days <= MAX_AGE_DAYS:
        raise SchemaChanged("archive snapshot outside accepted age")
    groups: dict[date, dict[tuple[int, int], Decimal]] = {}
    marked: set[tuple[int, int]] = set()
    for meeting, raw_label, raw_probability in rows:
        if not 0 <= (meeting - snapshot).days <= 730:
            raise SchemaChanged("archive meeting outside snapshot horizon")
        band, current = label(raw_label)
        if current:
            marked.add(band)
        p = probability(raw_probability)
        outcomes = groups.setdefault(meeting, {})
        if band in outcomes and outcomes[band] != p:
            raise SchemaChanged("conflicting archive duplicate")
        outcomes[band] = p
    if len(marked) != 1 or not 1 <= len(groups) <= 24:
        raise SchemaChanged("archive current target or meeting count invalid")
    current_band = next(iter(marked))
    meetings: list[dict[str, Any]] = []
    for meeting, outcomes in sorted(groups.items()):
        bands = sorted(outcomes)
        if (
            not 1 <= len(bands) <= 81
            or any(a[1] != b[0] for a, b in zip(bands, bands[1:], strict=False))
            or any((low - current_band[0]) % 25 for low, _ in bands)
        ):
            raise SchemaChanged("archive target ranges invalid")
        tolerance = sum(
            (Decimal(1).scaleb(-len(str(p).partition(".")[2])) / 2 for p in outcomes.values()),
            Decimal(0),
        )
        if abs(sum(outcomes.values(), Decimal(0)) - 100) > min(tolerance, Decimal("0.5")):
            raise SchemaChanged("archive distribution total mismatch")
        # Independently rounded percentage columns can sum to 100.1% or
        # 99.9%. Apply the same precision-dependent bound to subtotals as
        # the full distribution, without changing any of the source values.
        for direction in (-1, 0, 1):
            if sum(
                (
                    p
                    for (low, _), p in outcomes.items()
                    if ((low > current_band[0]) - (low < current_band[0])) == direction
                ),
                Decimal(0),
            ) > 100 + min(tolerance, Decimal("0.5")):
                raise SchemaChanged("archive probability subtotal exceeds 100")
        meetings.append(
            {
                "meeting_date": meeting.isoformat(),
                "probabilities": [
                    {"lower_bp": low, "upper_bp": high, "probability": str(outcomes[(low, high)])}
                    for low, high in bands
                ],
            }
        )
    hike = sum(
        (
            Decimal(p["probability"])
            for p in meetings[0]["probabilities"]
            if p["lower_bp"] > current_band[0]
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
            "current_lower_bp": current_band[0],
            "current_upper_bp": current_band[1],
            "meetings": meetings,
            "snapshot_date": snapshot.isoformat(),
            "archive_format": file_format,
        },
    }


def parse_history(raw: bytes, *, today: date) -> dict[str, Any]:
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        if tuple(reader.fieldnames or ()) != HEADER:
            raise SchemaChanged("archive CSV header changed")
        latest: date | None = None
        latest_rows: list[dict[str, str]] = []
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise SchemaChanged("archive CSV row shape changed")
            snapshot = day(row["snapshot_date"])
            if snapshot > today:
                raise SchemaChanged("future archive snapshot")
            if latest is None or snapshot > latest:
                latest, latest_rows = snapshot, []
            if snapshot == latest:
                latest_rows.append(row)
        if latest is None:
            raise SchemaChanged("empty archive history")
        grouped: dict[date, list[dict[str, str]]] = {}
        seen: set[tuple[date, tuple[int, int]]] = set()
        for row in latest_rows:
            meeting = day(row["meeting_date"])
            band, _ = label(row["rate_range"])
            key = (meeting, band)
            if key in seen:
                raise SchemaChanged("duplicate archived history row")
            seen.add(key)
            grouped.setdefault(meeting, []).append(row)
        for meeting_rows in grouped.values():
            for metadata in ("contract", "mid_price", "current_target_rate"):
                if len({row[metadata] for row in meeting_rows}) != 1:
                    raise SchemaChanged("inconsistent archive meeting metadata")
            check_comparison_columns(
                meeting_rows,
                current_key="prob_now",
                comparison_keys=("prob_1d", "prob_1w", "prob_1m"),
            )
            check_most_likely(meeting_rows)
        rows = [
            (day(row["meeting_date"]), row["rate_range"], row["prob_now"]) for row in latest_rows
        ]
        return normalize(latest, rows, today=today, file_format="csv")
    except (UnicodeError, csv.Error) as exc:
        raise SchemaChanged("invalid archive CSV") from exc


def parse_daily(raw: bytes, *, snapshot: date, today: date) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise SchemaChanged("duplicate archive JSON key")
            result[key] = value
        return result

    try:
        payload = json.loads(raw, parse_float=Decimal, object_pairs_hook=unique)
        if (
            not isinstance(payload, dict)
            or day(payload.get("snapshot_date")) != snapshot
            or payload.get("source_url") != ORIGIN
            or not isinstance(payload.get("meetings"), list)
            or type(payload.get("num_meetings")) is not int
            or payload["num_meetings"] != len(payload["meetings"])
            or not 1 <= payload["num_meetings"] <= 24
        ):
            raise SchemaChanged("archive JSON snapshot scope changed")
        rows = []
        seen: set[date] = set()
        for meeting in payload["meetings"]:
            meeting_date = day(meeting["meeting_date"])
            if meeting_date in seen or not 1 <= len(meeting["rate_probabilities"]) <= 81:
                raise SchemaChanged("archive JSON meeting duplicate or empty")
            seen.add(meeting_date)
            check_comparison_columns(
                meeting["rate_probabilities"],
                current_key="now",
                comparison_keys=("day1", "week1", "month1"),
            )
            bands: set[tuple[int, int]] = set()
            current: tuple[int, int] | None = None
            subtotals = [Decimal(0), Decimal(0), Decimal(0)]
            for outcome in meeting["rate_probabilities"]:
                band, marked = label(outcome["range"])
                if band in bands:
                    raise SchemaChanged("archive JSON duplicate range")
                bands.add(band)
                if marked:
                    if current is not None:
                        raise SchemaChanged("duplicate archive current target")
                    current = band
                rows.append((meeting_date, outcome["range"], outcome["now"]))
            if current is None:
                raise SchemaChanged("missing archive current target")
            for outcome in meeting["rate_probabilities"]:
                band, _ = label(outcome["range"])
                index = 0 if band[0] < current[0] else 1 if band == current else 2
                subtotals[index] += probability(outcome["now"])
            summary = meeting.get("summary")
            if summary is not None:
                if not isinstance(summary, dict):
                    raise SchemaChanged("invalid archive summary")
                if summary:
                    if set(summary) != {"ease", "no_change", "hike"}:
                        raise SchemaChanged("invalid archive summary")
                    for value, expected in zip(
                        (summary["ease"], summary["no_change"], summary["hike"]),
                        subtotals,
                        strict=True,
                    ):
                        if abs(probability(value) - expected) > Decimal("0.5"):
                            raise SchemaChanged("archive summary disagrees with probabilities")
        return normalize(snapshot, rows, today=today, file_format="json")
    except (UnicodeError, json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
        raise SchemaChanged("invalid archive JSON") from exc


def download(filename: str, *, permit: Callable[[], None]) -> bytes:
    if filename != HISTORY and not re.fullmatch(r"daily/\d{4}-\d{2}-\d{2}\.json", filename):
        raise SourceBlocked("unregistered archive file")
    if os.getenv("AUTOAXE_FEDWATCH_ARCHIVE_SCRAPLING_EGRESS_VERIFIED") == "1":
        from autoaxe_scraper.scrapling_chain import fetch_reviewed_archive

        return fetch_reviewed_archive(
            f"https://{HOST}{ROOT}{filename}",
            permit=permit,
            browser_egress_verified=(
                os.getenv("AUTOAXE_FEDWATCH_ARCHIVE_BROWSER_EGRESS_VERIFIED") == "1"
            ),
        )
    permit()
    conn = PinnedHTTPS(HOST, public_addresses(HOST)[0])
    try:
        conn.request(
            "GET",
            ROOT + filename,
            headers={
                "Accept": "text/plain, text/csv, application/json",
                "Accept-Encoding": "identity",
                "Connection": "close",
                "User-Agent": "Auto-Axe/0.1 archive-reader",
            },
        )
        response = conn.getresponse()
        if response.status != 200:
            raise ProviderHTTPError(response.status, response.getheader("retry-after"))
        media = (response.getheader("content-type") or "").split(";", 1)[0].strip().lower()
        size = response.getheader("content-length")
        transfer = (response.getheader("transfer-encoding") or "").lower().strip()
        if (
            media not in {"text/plain", "text/csv", "application/json"}
            or response.getheader("content-encoding", "identity").lower() != "identity"
            or transfer not in ("", "chunked")
            or (transfer and size is not None)
            or (size is not None and (not size.isdecimal() or int(size) > MAX_BYTES))
        ):
            raise SourceBlocked("invalid archive HTTP response")
        raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES or (size is not None and len(raw) != int(size)):
            raise SourceBlocked("archive HTTP size mismatch")
        permit()
        return raw
    finally:
        conn.close()


def equivalent(left: dict[str, Any], right: dict[str, Any]) -> bool:
    def signature(item: dict[str, Any]) -> Any:
        d = item["details"]
        return (
            d["snapshot_date"],
            d["current_lower_bp"],
            d["current_upper_bp"],
            [
                (
                    m["meeting_date"],
                    [
                        (p["lower_bp"], p["upper_bp"], Decimal(p["probability"]))
                        for p in m["probabilities"]
                    ],
                )
                for m in d["meetings"]
            ],
        )

    return bool(signature(left) == signature(right))


def fetch_archive(*, permit: Callable[[], None]) -> dict[str, Any]:
    if os.getenv("AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_VERIFIED") != "1":
        raise SourceBlocked("restricted GitHub archive egress not verified")
    today = datetime.now(UTC).date()
    try:
        history = parse_history(download(HISTORY, permit=permit), today=today)
    except ProviderHTTPError as exc:
        if exc.status != 404:
            raise
        # The daily files are independently usable if the index is missing.
        for offset in range(3):
            snapshot = today - timedelta(days=offset)
            try:
                return parse_daily(
                    download(f"daily/{snapshot}.json", permit=permit),
                    snapshot=snapshot,
                    today=today,
                )
            except ProviderHTTPError as daily_error:
                if daily_error.status != 404:
                    raise
        raise
    # The history CSV is the primary fallback snapshot. Avoid requiring a
    # second, independently updated file to match its publication instant.
    return history

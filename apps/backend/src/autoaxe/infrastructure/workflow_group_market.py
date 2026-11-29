"""Read-only, closed daily-bar group comparison. Not a live price or fixture event."""

from datetime import date, datetime
from decimal import Decimal, localcontext
from typing import Any, Literal

from psycopg import Connection
from psycopg.rows import dict_row

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.catalog import catalog
from autoaxe.domain.equity_cache import confirmed_cache
from autoaxe.domain.equity_calendar import ReviewedCalendar, load_calendar
from autoaxe.domain.market import Candidate, Quality
from autoaxe.domain.stock_groups import (
    METRICS,
    Id,
    Model,
    Number,
    StockGroup,
    Time,
    calculate_metrics,
)
from autoaxe.domain.types import decimal_string
from autoaxe.domain.volume import NEW_YORK
from autoaxe.domain.workflow_core import Hash
from autoaxe.infrastructure.market_store import PermissionDenied, gate, verify_connection

# Never infer a venue from a ticker, or substitute a leveraged derivative.
MAPPING = {
    ("XNAS:NVDA:equity", "XNAS", "equity"): "NVDA",
    ("ARCX:QLD:etf", "ARCX", "etf"): "QLD",
}


class DailyBarRef(Model):
    series_id: Id
    observation_id: Id
    revision: int
    series_version: int
    permission_version: int
    mapping_version: int
    session_date: date
    scheduled_close_at: Time
    available_at: Time
    ingested_at: Time
    adjustment_generation: str
    calendar_version: str


class DailyPair(Model):
    current: DailyBarRef
    baseline: DailyBarRef
    current_close: Number
    baseline_close: Number
    return_pct: Number


class DailyGroupPreview(Model):
    mode: Literal["committed_daily_group_preview"] = "committed_daily_group_preview"
    execution_allowed: Literal[False] = False
    price_basis: Literal["provider_adjusted"] = "provider_adjusted"
    group_id: Id
    version: int
    group_checksum: Hash
    as_of: Time
    current_session: date
    baseline_session: date
    quality: Literal["historical_closed_bars", "UNKNOWN"]
    valid_count: int
    total_count: int
    excluded: dict[Id, str]
    pairs: dict[Id, DailyPair]
    metrics: dict[str, Number | None]
    snapshot_hash: Hash


def _read_bar(
    conn: Connection[Any],
    symbol: str,
    day: date,
    now: datetime,
    calendar: ReviewedCalendar,
    info: dict[str, Any],
) -> tuple[DailyBarRef, str] | None:
    sid = f"{symbol}_DAILY_OHLCV"
    today = now.astimezone(NEW_YORK).date()
    close = calendar.close(symbol, day, as_of=today)
    if close is None or close > now:
        return None
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            """SELECT observation_id,revision,series_version,permission_version,mapping_version,
                 source_event_at,received_at,available_at,ingested_at,value,quality,metadata
               FROM market.observations
               WHERE series_id=%s AND source_event_key=%s AND available_at<=%s AND ingested_at<=%s
               ORDER BY revision DESC LIMIT 1""",
            (sid, day.isoformat(), now, now),
        ).fetchone()
    if row is None or (
        row["permission_version"] != info["permission_version"]
        or row["mapping_version"] != info["mapping_version"]
        or row["quality"] != "unknown"
        or row["source_event_at"] is not None
        or not close <= row["received_at"] <= row["available_at"] <= now
        or row["value"] is None
    ):
        return None
    m = row["metadata"]
    generation = m.get("adjustment_generation")
    evidence = m.get("provider_final_evidence")
    if (
        not isinstance(generation, str)
        or not 1 <= len(generation.strip()) <= 128
        or not isinstance(evidence, str)
        or not 1 <= len(evidence.strip()) <= 512
        or m.get("capture_permission_version") != info["permission_version"]
        or m.get("historical_backfill_valid") is not False
    ):
        return None
    value = decimal_string(row["value"])
    candidate = Candidate(
        sid,
        day.isoformat(),
        value,
        None,
        row["received_at"],
        row["available_at"],
        Quality.UNKNOWN,
        m,
        row["mapping_version"],
    )
    if day not in confirmed_cache([candidate], symbol, now, calendar, generation):
        return None
    if not Decimal("1e-12") <= Decimal(value) <= Decimal("1e12"):
        return None
    return DailyBarRef(
        series_id=sid,
        observation_id=str(row["observation_id"]),
        revision=row["revision"],
        series_version=row["series_version"],
        permission_version=row["permission_version"],
        mapping_version=row["mapping_version"],
        session_date=day,
        scheduled_close_at=close,
        available_at=row["available_at"],
        ingested_at=row["ingested_at"],
        adjustment_generation=generation,
        calendar_version=m["calendar_version"],
    ), value


def preview(
    conn: Connection[Any],
    group: StockGroup,
    current: date,
    baseline: date,
) -> DailyGroupPreview:
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    conn.execute("SET LOCAL statement_timeout='5s'")
    conn.execute("SET LOCAL transaction_timeout='10s'")
    verify_connection(conn, write=False)
    if conn.execute("SELECT current_database()").fetchone() != ("autoaxe_market",):
        raise PermissionDenied("wrong market database")
    stamp = conn.execute("SELECT transaction_timestamp()").fetchone()
    assert stamp is not None
    now = stamp[0]
    today = now.astimezone(NEW_YORK).date()
    if not baseline < current <= today or (current - baseline).days > 366:
        raise ValueError("invalid closed-session comparison range")
    calendar = load_calendar(as_of=today)
    pairs = {}
    excluded = {}
    for member in group.members:
        ident = member.instrument_id
        symbol = MAPPING.get((ident, member.exchange, member.instrument_type))
        if symbol is None:
            excluded[ident] = "unsupported_instrument_mapping"
            continue
        sid = f"{symbol}_DAILY_OHLCV"
        series = catalog()[sid]
        try:
            info = gate(conn, sid, "storage")
            gate(conn, sid, "trading")
        except PermissionDenied:
            excluded[ident] = "source_permission_denied"
            continue
        if (
            info["source_id"] != series.source_id
            or info["mapping_version"] != series.mapping_version
            or info["unit"] != "USD"
            or info["ttl_seconds"] is not None
        ):
            excluded[ident] = "catalog_mapping_mismatch"
            continue
        try:
            a = _read_bar(conn, symbol, current, now, calendar, info)
            b = _read_bar(conn, symbol, baseline, now, calendar, info)
        except (ValueError, TypeError, KeyError, ArithmeticError):
            excluded[ident] = "unverified_bar_or_calendar"
            continue
        if a is None or b is None:
            excluded[ident] = "missing_or_unverified_closed_bar"
            continue
        if a[0].adjustment_generation != b[0].adjustment_generation:
            excluded[ident] = "adjustment_generation_mismatch"
            continue
        with localcontext() as ctx:
            ctx.prec = 28
            ret = decimal_string((Decimal(a[1]) / Decimal(b[1]) - 1) * 100)
        pairs[ident] = DailyPair(
            current=a[0], baseline=b[0], current_close=a[1], baseline_close=b[1], return_pct=ret
        )
    metrics: dict[str, str | None] = dict.fromkeys(METRICS)
    with localcontext() as ctx:
        ctx.prec = 28
        metrics["GROUP_COVERAGE"] = decimal_string(Decimal(len(pairs)) * 100 / len(group.members))
        complete = not excluded and len(pairs) == len(group.members)
        if complete and (
            len({p.current.scheduled_close_at for p in pairs.values()}) != 1
            or len({p.baseline.scheduled_close_at for p in pairs.values()}) != 1
            or len({p.current.adjustment_generation for p in pairs.values()}) != 1
        ):
            complete = False
            excluded = {k: "incomparable_group_session_or_adjustment" for k in pairs}
            pairs = {}
            metrics["GROUP_COVERAGE"] = "0"
        if complete:
            metrics.update(
                calculate_metrics(
                    {k: Decimal(p.return_pct) for k, p in pairs.items()},
                    {m.instrument_id: Decimal(m.weight) for m in group.members},
                    "0",
                    "0",
                    "GTE",
                )
            )
    body = dict(
        group_id=group.group_id,
        version=group.version,
        group_checksum=group.checksum(),
        as_of=now,
        current_session=current,
        baseline_session=baseline,
        quality="historical_closed_bars" if complete else "UNKNOWN",
        valid_count=len(pairs),
        total_count=len(group.members),
        excluded=excluded,
        pairs=pairs,
        metrics=metrics,
    )
    result = DailyGroupPreview(**body, snapshot_hash="0" * 64)
    return result.model_copy(
        update={
            "snapshot_hash": canonical_sha256(
                result.model_dump(mode="json", exclude={"snapshot_hash"})
            )
        }
    )

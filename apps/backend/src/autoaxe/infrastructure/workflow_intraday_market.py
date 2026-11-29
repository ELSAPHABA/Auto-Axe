"""Read-only committed regular-session price comparison, not executable input."""

from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from typing import Any, Literal

from psycopg import Connection
from psycopg.rows import dict_row

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.catalog import catalog
from autoaxe.domain.equity_calendar import ReviewedCalendar, load_calendar
from autoaxe.domain.equity_price import MAPPING, SOURCE, session, validate_candidate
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
from autoaxe.domain.types import decimal_string, utc_datetime, utc_string
from autoaxe.domain.volume import NEW_YORK
from autoaxe.domain.workflow_core import Hash
from autoaxe.infrastructure.market_store import PermissionDenied, gate, verify_connection

TTL = 10
MAX_SKEW = 5


class PriceRef(Model):
    series_id: Id
    observation_id: Id
    revision: int
    series_version: int
    permission_version: int
    mapping_version: int
    source_event_at: Time
    available_at: Time
    ingested_at: Time
    calendar_version: str


class PricePair(Model):
    current: PriceRef
    baseline: PriceRef
    current_price: Number
    baseline_price: Number
    return_pct: Number


class IntradayPreview(Model):
    mode: Literal["committed_intraday_group_preview"] = "committed_intraday_group_preview"
    execution_allowed: Literal[False] = False
    price_basis: Literal["unadjusted"] = "unadjusted"
    group_id: Id
    version: int
    group_checksum: Hash
    as_of: Time
    reference_at: Time
    quality: Literal["committed_regular_prices", "UNKNOWN"]
    valid_count: int
    total_count: int
    weight_coverage: Number
    excluded: dict[Id, str]
    pairs: dict[Id, PricePair]
    metrics: dict[str, Number | None]
    snapshot_hash: Hash


def read_price(
    conn: Connection[Any],
    symbol: str,
    cutoff: datetime,
    now: datetime,
    calendar: ReviewedCalendar,
    info: dict[str, Any],
    *,
    require_latest: bool = True,
) -> tuple[PriceRef, str] | None:
    sid = f"{symbol}_REGULAR_PRICE"
    # Pick the newest source timestamp first, then the latest revision
    # visible now. A late correction cannot silently restore the old baseline.
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            """SELECT observation_id,source_event_key,revision,series_version,permission_version,
               mapping_version,source_event_at,received_at,available_at,ingested_at,value,
               quality,metadata FROM market.observations
               WHERE series_id=%s AND partition_at BETWEEN %s AND %s
                 AND source_event_at BETWEEN %s AND %s
                 AND available_at<=%s AND ingested_at<=%s
               ORDER BY source_event_at DESC,revision DESC,series_version DESC LIMIT 1""",
            (
                sid,
                cutoff - timedelta(seconds=TTL),
                cutoff,
                cutoff - timedelta(seconds=TTL),
                cutoff,
                now,
                now,
            ),
        ).fetchone()
    if row is None or (
        row["permission_version"] != info["permission_version"]
        or row["mapping_version"] != info["mapping_version"]
        or row["quality"] != "valid"
        or row["value"] is None
        or not row["source_event_at"] <= row["received_at"] <= row["available_at"] <= cutoff
        or not row["available_at"] <= row["ingested_at"] <= cutoff
        or session(symbol, row["source_event_at"], calendar) != session(symbol, cutoff, calendar)
    ):
        return None
    value = decimal_string(row["value"])
    digest = conn.execute(
        """SELECT payload_hash FROM market.source_events
           WHERE series_id=%s AND source_event_key=%s AND revision=%s
             AND observation_id=%s AND partition_at=%s""",
        (
            sid,
            row["source_event_key"],
            row["revision"],
            row["observation_id"],
            row["source_event_at"],
        ),
    ).fetchone()
    if digest != (
        canonical_sha256(
            {
                "value": value,
                "source_event_at": utc_string(row["source_event_at"]),
                "quality": row["quality"],
                "metadata": row["metadata"],
                "mapping_version": row["mapping_version"],
            }
        ),
    ):
        return None
    validate_candidate(
        Candidate(
            sid,
            row["source_event_key"],
            value,
            row["source_event_at"],
            row["received_at"],
            row["available_at"],
            Quality.VALID,
            row["metadata"],
            row["mapping_version"],
        ),
        symbol,
    )
    # Current observation must match the ledger's latest pointer, including
    # invalidations. Baseline is selected by its own cutoff.
    if require_latest and cutoff == now:
        latest = conn.execute(
            "SELECT observation_id FROM market.latest_observations WHERE series_id=%s", (sid,)
        ).fetchone()
        if latest != (row["observation_id"],):
            return None
    return PriceRef(
        series_id=sid,
        observation_id=str(row["observation_id"]),
        revision=row["revision"],
        series_version=row["series_version"],
        permission_version=row["permission_version"],
        mapping_version=row["mapping_version"],
        source_event_at=row["source_event_at"],
        available_at=row["available_at"],
        ingested_at=row["ingested_at"],
        calendar_version=row["metadata"]["calendar_version"],
    ), value


def snapshot_now(conn: Connection[Any]) -> datetime:
    row = conn.execute("SELECT clock_timestamp()").fetchone()
    assert row is not None
    return utc_datetime(row[0])


def preview(
    conn: Connection[Any],
    group: StockGroup,
    reference_at: datetime,
) -> IntradayPreview:
    reference_at = utc_datetime(reference_at)
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    conn.execute("SET LOCAL statement_timeout='5s'")
    conn.execute("SET LOCAL transaction_timeout='10s'")
    verify_connection(conn, write=False)
    if conn.execute("SELECT current_database()").fetchone() != ("autoaxe_market",):
        raise PermissionDenied("wrong market database")
    now = snapshot_now(conn)
    return preview_at(conn, group, reference_at, now)


def preview_at(
    conn: Connection[Any], group: StockGroup, reference_at: datetime, now: datetime
) -> IntradayPreview:
    """Caller owns a verified read-only snapshot."""
    if not now - timedelta(days=1) <= reference_at < now:
        raise ValueError("reference must precede current snapshot within one day")
    calendar = load_calendar(as_of=now.astimezone(NEW_YORK).date())
    pairs: dict[str, PricePair] = {}
    excluded = {}
    for member in group.members:
        ident = member.instrument_id
        symbol = MAPPING.get((ident, member.exchange, member.instrument_type))
        if symbol is None:
            excluded[ident] = "unsupported_instrument_mapping"
            continue
        sid = f"{symbol}_REGULAR_PRICE"
        series = catalog()[sid]
        try:
            info = gate(conn, sid, "storage")
            gate(conn, sid, "fetch")
        except PermissionDenied:
            excluded[ident] = "source_permission_denied"
            continue
        if (info["source_id"], info["mapping_version"], info["unit"], info["ttl_seconds"]) != (
            SOURCE,
            series.mapping_version,
            "USD",
            TTL,
        ):
            excluded[ident] = "catalog_mapping_mismatch"
            continue
        try:
            bounds = session(symbol, now, calendar)
            if bounds is None or session(symbol, reference_at, calendar) != bounds:
                excluded[ident] = "outside_same_regular_session"
                continue
            health = conn.execute(
                "SELECT status,checked_at FROM ops.collector_health WHERE series_id=%s", (sid,)
            ).fetchone()
            if (
                not health
                or health[0] != "healthy"
                or not (health[1] and 0 <= (now - health[1]).total_seconds() <= TTL)
            ):
                excluded[ident] = "collector_health_unverified"
                continue
            current = read_price(conn, symbol, now, now, calendar, info)
            baseline = read_price(conn, symbol, reference_at, now, calendar, info)
        except (ValueError, TypeError, KeyError, ArithmeticError):
            excluded[ident] = "unverified_price_or_calendar"
            continue
        if current is None or baseline is None:
            excluded[ident] = "missing_or_unverified_price_pair"
            continue
        if current[0].source_event_at <= baseline[0].source_event_at:
            excluded[ident] = "no_new_price_since_baseline"
            continue
        with localcontext() as ctx:
            ctx.prec = 28
            ret = decimal_string((Decimal(current[1]) / Decimal(baseline[1]) - 1) * 100)
        pairs[ident] = PricePair(
            current=current[0],
            baseline=baseline[0],
            current_price=current[1],
            baseline_price=baseline[1],
            return_pct=ret,
        )
    metrics: dict[str, str | None] = dict.fromkeys(METRICS)
    weights = {m.instrument_id: Decimal(m.weight) for m in group.members}
    with localcontext() as ctx:
        ctx.prec = 28
        complete = len(pairs) == len(group.members)
        if complete and any(
            (max(times) - min(times)).total_seconds() > MAX_SKEW
            for times in (
                [p.current.source_event_at for p in pairs.values()],
                [p.baseline.source_event_at for p in pairs.values()],
            )
        ):
            complete = False
            excluded = {i: "observation_skew" for i in pairs}
            pairs = {}
        metrics["GROUP_COVERAGE"] = decimal_string(Decimal(len(pairs)) * 100 / len(group.members))
        weight_coverage = decimal_string(
            sum(weights[i] for i in pairs) * 100 / sum(weights.values())
        )
        if complete:
            metrics.update(
                calculate_metrics(
                    {i: Decimal(p.return_pct) for i, p in pairs.items()}, weights, "0", "0", "GTE"
                )
            )
    result = IntradayPreview(
        group_id=group.group_id,
        version=group.version,
        group_checksum=group.checksum(),
        as_of=now,
        reference_at=reference_at,
        quality="committed_regular_prices" if complete else "UNKNOWN",
        valid_count=len(pairs),
        total_count=len(group.members),
        weight_coverage=weight_coverage,
        excluded=excluded,
        pairs=pairs,
        metrics=metrics,
        snapshot_hash="0" * 64,
    )
    return result.model_copy(
        update={
            "snapshot_hash": canonical_sha256(
                result.model_dump(mode="json", exclude={"snapshot_hash"})
            )
        }
    )

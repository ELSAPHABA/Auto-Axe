"""Private review boundary for SEIBro TOP50; no network or scalar market signal."""

import re
from datetime import date, datetime
from decimal import Decimal, localcontext
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from autoaxe.application.scrape_broker import source_lock
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.types import decimal_string, utc_string
from autoaxe.infrastructure.market_store import PermissionDenied, verify_connection

URL = (
    "https://seibro.or.kr/websquare/control.jsp"
    "?w2xPath=/IPORTAL/user/ovsSec/BIP_CNTS10013V.xml&menuNo=921"
)
COUNTRIES = {"US": "미국", "HK": "홍콩", "CN": "중국", "JP": "일본", "VN": "베트남"}
SCOPE = (
    "country_code",
    "period_code",
    "rank_basis",
    "period_start",
    "period_end",
    "as_of_date_kst",
)
AMOUNTS = (
    "buy_settlement_usd",
    "sell_settlement_usd",
    "gross_settlement_usd",
    "net_buy_settlement_usd",
)
ROW_FIELDS = {"rank", "country_name", "isin", "security_name", *AMOUNTS}


def storage_permission(conn: Connection[Any], *, private_use: bool = True) -> int:
    """Manual storage/read approval never authorizes automatic source requests."""
    row = conn.execute(
        """SELECT permission_status,free_only,allow_storage,
                  verified_at<=clock_timestamp(),evidence_ref,
                  permission_version,allow_redistribution
           FROM catalog.source_registry WHERE source_id='seibro'"""
    ).fetchone()
    if (
        not row
        or row[:3] != ("approved", True, True)
        or row[3] is not True
        or not row[4]
        or not row[4].strip()
        or (not private_use and row[6] is not True)
    ):
        raise PermissionDenied("SEIBro manual storage not approved for this audience")
    return int(row[5])


def browser_permission(conn: Connection[Any]) -> int:
    """Separate explicit automatic-fetch grant, never implied by storage approval."""
    row = conn.execute(
        """SELECT permission_status,enabled,free_only,allow_fetch,allow_storage,
                  verified_at<=clock_timestamp(),evidence_ref,permission_version
           FROM catalog.source_registry WHERE source_id='seibro'"""
    ).fetchone()
    if (
        not row
        or tuple(row[:5]) != ("approved", True, True, True, True)
        or row[5] is not True
        or not row[6]
        or not row[6].strip()
    ):
        raise PermissionDenied("SEIBro automatic capture not approved")
    return int(row[7])


def trading_permission(conn: Connection[Any], version: int) -> bool:
    """New independently verified data may trade only under current explicit source grant."""
    return (
        conn.execute(
            """SELECT 1 FROM catalog.source_registry WHERE source_id='seibro'
           AND permission_version=%s AND permission_status='approved' AND enabled
           AND free_only AND allow_fetch AND allow_storage AND allow_trading
           AND verified_at<=clock_timestamp() AND evidence_ref ~ '[^[:space:]]'""",
            (version,),
        ).fetchone()
        is not None
    )


def _date(raw: Any) -> date:
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
        raise ValueError("explicit ISO date required")
    return date.fromisoformat(raw)


def _label(value: Any) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 256 or not value.isprintable():
        raise ValueError("invalid visible label")
    if not value.strip() or value != value.strip():
        raise ValueError("invalid visible label")
    return value


def _net_display_delta(
    buy: Decimal, sell: Decimal, net: Decimal, *, observed_browser_net: bool
) -> int:
    """Validate and retain the observed whole-dollar rounding difference."""
    with localcontext() as context:
        context.prec = 100
        delta = net - (buy - sell)
        if delta == 0:
            return 0
        if (
            observed_browser_net
            and abs(delta) == 1
            and all(v == v.to_integral_value() for v in (buy, sell, net))
        ):
            return int(delta)
    raise ValueError("settlement arithmetic mismatch")


def _row_net_display_delta(payload: dict[str, Any], row: dict[str, Any]) -> int:
    if payload.get("derived_amount") != "gross_settlement_usd":
        return 0
    return _net_display_delta(
        Decimal(row["buy_settlement_usd"]),
        Decimal(row["sell_settlement_usd"]),
        Decimal(row["net_buy_settlement_usd"]),
        observed_browser_net=(
            payload["capture_mode"] == "browser_capture" and payload["rank_basis"] == "4"
        ),
    )


def normalize_capture(data: Any) -> dict[str, Any]:
    fields = {
        *SCOPE,
        "retrieved_at_utc",
        "capture_mode",
        "currency",
        "settlement_type",
        "source_url",
        "top50_coverage",
        "rows",
    }
    if not isinstance(data, dict):
        raise ValueError("invalid capture envelope")
    browser = data.get("capture_mode") == "browser_capture"
    partial = browser and data.get("rank_basis") in ("1", "2")
    coverage = (
        ("buy_only" if data.get("rank_basis") == "1" else "sell_only") if partial else "complete"
    )
    if set(data) != fields | ({"derived_amount"} if browser else set()) | (
        {"amount_coverage"} if partial else set()
    ):
        raise ValueError("invalid capture envelope")
    country = data["country_code"]
    if (
        country not in (*COUNTRIES, "ALL")
        or data["period_code"] not in ("1", "2", "3", "4", "5")
        or data["rank_basis"] not in ("1", "2", "3", "4")
        or data["currency"] != "USD"
        or data["settlement_type"] != "2"
        or data["source_url"] != URL
        or data["top50_coverage"] is not True
        or data["capture_mode"] not in ("manual_capture", "offline_fixture", "browser_capture")
    ):
        raise ValueError("invalid settlement scope")
    as_of = _date(data["as_of_date_kst"])
    start, end = data["period_start"], data["period_end"]
    if (start is None) != (end is None) or (
        start is not None and not _date(start) <= _date(end) <= as_of
    ):
        raise ValueError("invalid or incomplete displayed period")
    raw_time = data["retrieved_at_utc"]
    if not isinstance(raw_time, str) or len(raw_time) > 64:
        raise ValueError("invalid retrieval timestamp")
    stamp = datetime.fromisoformat(raw_time)
    if stamp.utcoffset() is None or as_of > stamp.astimezone(ZoneInfo("Asia/Seoul")).date():
        raise ValueError("invalid retrieval timestamp or future settlement date")
    rows = data["rows"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 50:
        raise ValueError("expected 1 to 50 ranked rows")
    if browser and (
        len(rows) != 50
        or start is None
        or end != data["as_of_date_kst"]
        or data["derived_amount"]
        != {
            "1": None,
            "2": None,
            "3": "net_buy_settlement_usd",
            "4": "gross_settlement_usd",
        }[data["rank_basis"]]
        or (partial and data["amount_coverage"] != coverage)
    ):
        raise ValueError("invalid browser capture provenance")
    normalized = []
    seen = set()
    last = None
    for rank, row in enumerate(rows, 1):
        if (
            not isinstance(row, dict)
            or set(row) != ROW_FIELDS
            or type(row["rank"]) is not int
            or row["rank"] != rank
        ):
            raise ValueError("noncontiguous or invalid rank")
        isin = row["isin"]
        if (
            not isinstance(isin, str)
            or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin)
            or isin in seen
        ):
            raise ValueError("invalid or duplicate ISIN")
        seen.add(isin)
        name, nation = _label(row["security_name"]), _label(row["country_name"])
        if country != "ALL" and nation != COUNTRIES[country]:
            raise ValueError("country does not match capture scope")
        values: list[Decimal | None] = []
        for field in AMOUNTS:
            raw = row[field]
            if partial and field != AMOUNTS[int(data["rank_basis"]) - 1]:
                if raw is not None:
                    raise ValueError("unobserved settlement amount must be null")
                values.append(None)
                continue
            if (
                not isinstance(raw, str)
                or len(raw) > 40
                or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", raw)
            ):
                raise ValueError("invalid settlement amount")
            values.append(Decimal(raw))
        buy, sell, gross, net = values
        # Exact derived arithmetic; preserve the live provider's observed
        # integer net with at most one USD display-rounding difference.
        if partial:
            observed = buy if coverage == "buy_only" else sell
            if observed is None or observed < 0:
                raise ValueError("invalid observed settlement amount")
        else:
            assert buy is not None and sell is not None and gross is not None and net is not None
            with localcontext() as context:
                context.prec = 100
                if buy < 0 or sell < 0 or gross != buy + sell:
                    raise ValueError("settlement arithmetic mismatch")
                _net_display_delta(
                    buy,
                    sell,
                    net,
                    observed_browser_net=browser and data["rank_basis"] == "4",
                )
        metric = values[int(data["rank_basis"]) - 1]
        assert metric is not None
        if last is not None and metric > last:
            raise ValueError("rows do not follow declared ranking basis")
        last = metric
        normalized.append(
            {
                "rank": rank,
                "isin": isin,
                "country_name": nation,
                "security_name": name,
                **dict(
                    zip(
                        AMOUNTS,
                        (decimal_string(v) if v is not None else None for v in values),
                        strict=True,
                    )
                ),
            }
        )
    return {**data, "retrieved_at_utc": utc_string(stamp), "rows": normalized}


def stage_capture(
    conn: Connection[Any],
    data: Any,
    *,
    expected_browser_version: int | None = None,
) -> tuple[str, str]:
    """Stage normalized, permission-scoped candidates, never raw HTML or fixtures."""
    verify_connection(conn, write=True)
    payload = normalize_capture(data)
    if payload["capture_mode"] == "offline_fixture":
        raise PermissionDenied("fixture cannot enter reviewed ledger")
    source_lock(conn, "seibro")
    if payload["capture_mode"] == "browser_capture":
        if expected_browser_version is None:
            raise PermissionDenied("browser capture requires private approved launcher")
        version = browser_permission(conn)
        if version != expected_browser_version:
            raise PermissionDenied("browser capture grant changed")
    else:
        if expected_browser_version is not None:
            raise PermissionDenied("browser result cannot masquerade as manual capture")
        version = storage_permission(conn)
    clock = conn.execute("SELECT clock_timestamp()").fetchone()
    assert clock is not None
    if datetime.fromisoformat(payload["retrieved_at_utc"]) > clock[0]:
        raise ValueError("future retrieval timestamp")
    digest = canonical_sha256(payload)
    capture_id = str(uuid4())
    row = conn.execute(
        """INSERT INTO ops.seibro_captures(id,permission_version,capture_hash,payload)
        VALUES (%s,%s,%s,%s) ON CONFLICT(permission_version,capture_hash)
        DO NOTHING RETURNING id""",
        (capture_id, version, digest, Jsonb(payload)),
    ).fetchone()
    if not row:
        row = conn.execute(
            "SELECT id FROM ops.seibro_captures WHERE permission_version=%s AND capture_hash=%s",
            (version, digest),
        ).fetchone()
    assert row is not None
    return str(row[0]), digest


def promote_capture(conn: Connection[Any], capture_id: str) -> tuple[str, str | None]:
    """Independent administrator review required; atomic append-only typed ledger."""
    verify_connection(conn, write=True)
    source_lock(conn, "seibro")
    version = storage_permission(conn)
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            """SELECT c.*,r.capture_hash AS reviewed_hash,r.decision,r.reviewed_at
            FROM ops.seibro_captures c JOIN ops.seibro_reviews r ON r.capture_id=c.id
            WHERE c.id=%s""",
            (capture_id,),
        ).fetchone()
    if not row or row["permission_version"] != version:
        raise PermissionDenied("independent current-version review required")
    payload = normalize_capture(row["payload"])
    if payload["capture_mode"] not in ("manual_capture", "browser_capture") or not (
        row["capture_hash"] == row["reviewed_hash"] == canonical_sha256(payload)
    ):
        raise PermissionDenied("reviewed capture hash mismatch")
    clock = conn.execute("SELECT clock_timestamp()").fetchone()
    assert clock is not None
    now = clock[0]
    if not row["first_seen_at"] <= row["reviewed_at"] <= now:
        raise PermissionDenied("invalid review time")
    receipt = conn.execute(
        "SELECT snapshot_id,decision FROM ops.seibro_promotions WHERE capture_id=%s", (capture_id,)
    ).fetchone()
    if receipt:
        if receipt[1] != row["decision"]:
            raise PermissionDenied("review decision changed")
        return "duplicate", str(receipt[0]) if receipt[0] else None
    if conn.execute(
        "SELECT 1 FROM ops.seibro_validated_promotions WHERE capture_id=%s", (capture_id,)
    ).fetchone():
        raise PermissionDenied("capture already belongs to validated daily ledger")
    snapshot_id = None
    state = "rejected"
    if row["decision"] == "checked":
        state, snapshot_id = insert_snapshot(
            conn,
            payload,
            capture_id,
            version,
            row["first_seen_at"],
            now,
            trading=trading_permission(conn, version),
        )
    conn.execute(
        "INSERT INTO ops.seibro_promotions(capture_id,snapshot_id,decision) VALUES (%s,%s,%s)",
        (capture_id, snapshot_id, row["decision"]),
    )
    return state, snapshot_id


def insert_snapshot(
    conn: Connection[Any],
    payload: dict[str, Any],
    capture_id: str,
    version: int,
    first_seen_at: datetime,
    now: datetime,
    *,
    quality: str = "manual_checked",
    trading: bool = False,
) -> tuple[str, str]:
    """Write one normalized snapshot while holding the source transaction lock."""
    scope = {key: payload[key] for key in SCOPE}
    scope_hash = canonical_sha256(scope)
    content_hash = canonical_sha256({"scope": scope, "rows": payload["rows"]})
    if payload["capture_mode"] == "browser_capture":
        content_hash = canonical_sha256(
            {
                "scope": scope,
                "rows": payload["rows"],
                "capture_mode": "browser_capture",
                "derived_amount": payload["derived_amount"],
                **(
                    {"amount_coverage": payload["amount_coverage"]}
                    if "amount_coverage" in payload
                    else {}
                ),
            }
        )
    old = conn.execute(
        """SELECT id,revision,content_hash,permission_version,quality,automated_trading_allowed
        FROM indicators.seibro_top50_snapshots WHERE scope_hash=%s
        ORDER BY revision DESC LIMIT 1""",
        (scope_hash,),
    ).fetchone()
    if old and tuple(old[2:]) == (content_hash, version, quality, trading):
        snapshot_id, state = str(old[0]), "duplicate"
    else:
        snapshot_id, state = str(uuid4()), "promoted"
        conn.execute(
            """INSERT INTO indicators.seibro_top50_snapshots
            (id,capture_id,permission_version,scope_hash,content_hash,revision,country_code,
            period_code,rank_basis,period_start,period_end,as_of_date_kst,retrieved_at,
            first_seen_at,available_at,row_count,capture_mode,derived_amount,amount_coverage,
            quality,automated_trading_allowed)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                snapshot_id,
                capture_id,
                version,
                scope_hash,
                content_hash,
                old[1] + 1 if old else 1,
                *(scope[key] for key in SCOPE),
                payload["retrieved_at_utc"],
                first_seen_at,
                now,
                len(payload["rows"]),
                payload["capture_mode"],
                payload.get("derived_amount"),
                payload.get("amount_coverage", "complete"),
                quality,
                trading,
            ),
        )
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO indicators.seibro_top50_rows
                (snapshot_id,rank,country_name,isin,security_name,buy_settlement_usd,
                 sell_settlement_usd,gross_settlement_usd,net_buy_settlement_usd,amount_coverage,
                 net_display_rounding_usd)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                [
                    (
                        snapshot_id,
                        item["rank"],
                        item["country_name"],
                        item["isin"],
                        item["security_name"],
                        *(Decimal(item[key]) if item[key] is not None else None for key in AMOUNTS),
                        payload.get("amount_coverage", "complete"),
                        _row_net_display_delta(payload, item),
                    )
                    for item in payload["rows"]
                ],
            )
    return state, snapshot_id

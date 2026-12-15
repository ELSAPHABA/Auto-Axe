"""Read-only, permission-filtered market observations for authenticated BFF use.

This is separate from the public Phase 1 fixture API. Approved source storage
and current rights are checked for every request. Single-user private viewing
is not a grant to distribute data to third parties.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row

from autoaxe.domain.catalog import catalog
from autoaxe.domain.history_paging import (
    HistoryCursor,
    HistoryFilter,
    TimeBasis,
    history_time_basis,
)
from autoaxe.domain.market import Series
from autoaxe.domain.owner_access import PRIVATE_MARKET_SOURCES
from autoaxe.domain.types import utc_datetime
from autoaxe.infrastructure.market_store import (
    PermissionDenied,
    current_series_version,
    verify_connection,
)


def _read_authority(
    conn: Connection[Any],
    *,
    series_id: str,
    private_use: bool,
) -> tuple[Series, int]:
    verify_connection(conn, write=False)
    series = catalog().get(series_id)
    if series is None:
        raise ValueError("unknown market series")
    row = conn.execute(
        """SELECT s.source_id,s.mapping_version,r.permission_status,r.enabled,
           r.free_only,r.allow_storage,r.allow_redistribution,
           r.verified_at<=clock_timestamp(),
           r.evidence_ref,r.permission_version
           FROM catalog.series s JOIN catalog.source_registry r USING (source_id)
           WHERE s.series_id=%s""",
        (series_id,),
    ).fetchone()
    if (
        not row
        or row[0] != series.source_id
        or row[1] != series.mapping_version
        or row[2] != "approved"
        or row[3] is not True
        or row[4] is not True
        or row[5] is not True
        or (row[6] is not True and not private_use)
        or (series.source_id in PRIVATE_MARKET_SOURCES and not private_use)
        or row[7] is not True
        or not isinstance(row[8], str)
        or not row[8].strip()
    ):
        raise PermissionDenied("source not approved for this audience")
    return series, int(row[9])


def _current_grant_only(series: Series) -> bool:
    return series.source_id in PRIVATE_MARKET_SOURCES or series.id in {
        "VIX_YAHOO_WS",
        "VIX_YAHOO_HISTORY",
        "WTI_YAHOO_FUTURES_WS",
        "BRENT_YAHOO_FUTURES_WS",
        "WTI_YAHOO_FUTURES_HISTORY",
        "BRENT_YAHOO_FUTURES_HISTORY",
    }


def authorized_observations(
    conn: Connection[Any],
    *,
    series_id: str,
    cutoff: datetime,
    limit: int = 200,
    private_use: bool = False,
) -> list[dict[str, Any]]:
    utc_datetime(cutoff)
    if not 1 <= limit <= 200:
        raise ValueError("out-of-range observation limit")
    series, permission_version = _read_authority(conn, series_id=series_id, private_use=private_use)
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """WITH visible AS (
                 SELECT DISTINCT ON(o.source_event_key)
                    o.source_event_key,o.revision,o.value,o.source_event_at,
                    o.received_at,o.available_at,o.ingested_at,o.quality,
                    o.metadata,o.mapping_version,o.permission_version,
                    o.partition_at,o.observation_id,o.series_version
                 FROM market.observations o
                 WHERE o.series_id=%s
                   AND o.available_at<=%s AND o.ingested_at<=%s AND o.mapping_version=%s
                   AND (NOT %s OR o.permission_version=%s)
                 ORDER BY o.source_event_key,o.revision DESC
               )
               SELECT * FROM visible ORDER BY
                  CASE WHEN %s THEN
                    COALESCE((metadata->'fedwatch'->>'captured_at')::timestamptz, received_at)
                  END DESC NULLS LAST,
                  CASE WHEN %s THEN source_event_key END DESC NULLS LAST, partition_at DESC,
                  series_version DESC,observation_id DESC LIMIT %s""",
            (
                series_id,
                cutoff,
                cutoff,
                series.mapping_version,
                _current_grant_only(series),
                permission_version,
                series_id == "US_FED_RATE_PROBABILITY",
                series_id
                in {"NVDA_DAILY_OHLCV", "QLD_DAILY_OHLCV", "US_FED_RATE_PROBABILITY_ARCHIVE"},
                limit,
            ),
        ).fetchall()


@dataclass(frozen=True)
class HistoryWindow:
    rows: list[dict[str, Any]]
    cutoff: datetime
    version: int
    scope: str
    start: datetime | None
    end: datetime | None
    time_basis: TimeBasis

    def continuation(self, consumed: int) -> str | None:
        if consumed == len(self.rows):
            return None
        if not 1 <= consumed < len(self.rows):
            raise ValueError("invalid history continuation")
        anchor = self.rows[consumed - 1]
        return HistoryCursor(
            self.scope,
            self.cutoff,
            self.version,
            anchor["series_version"],
            anchor["observation_id"],
        ).encode()


def authorized_history_window(
    conn: Connection[Any],
    *,
    series_id: str,
    now: datetime,
    as_of: datetime | None,
    filters: HistoryFilter,
    cursor: str | None,
    private_use: bool,
) -> HistoryWindow:
    """Caller owns a repeatable-read, read-only transaction and statement timeout.

    Select the latest eligible revision before applying period/keyset predicates.
    A bounded candidate window allows the adapter to apply the exact displayed
    quality (including the Python daily-bar validator), without SQL approximation.
    """
    series, permission_version = _read_authority(conn, series_id=series_id, private_use=private_use)
    prior = HistoryCursor.decode(cursor) if cursor is not None else None
    cutoff = prior.cutoff if prior else (as_of or now)
    if cutoff > now or (prior is not None and as_of is not None and as_of != cutoff):
        raise ValueError("invalid history cutoff")
    current_version = current_series_version(conn, series_id)
    version = prior.version if prior else current_version
    if version > current_version:
        raise ValueError("future history version")
    scope = filters.scope(
        series,
        cutoff=cutoff,
        version=version,
        permission_version=permission_version,
        private_use=private_use,
    )
    if prior is not None and prior.scope != scope:
        raise ValueError("history cursor scope mismatch")
    start, end = filters.bounds(cutoff)
    basis = history_time_basis(series_id)
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            """WITH visible AS (
                 SELECT DISTINCT ON(o.source_event_key)
                    o.source_event_key,o.revision,o.value,o.source_event_at,
                    o.received_at,o.available_at,o.ingested_at,o.quality,
                    o.metadata,o.mapping_version,o.permission_version,
                    o.partition_at,o.observation_id,o.series_version
                 FROM market.observations o
                 WHERE o.series_id=%s AND o.available_at<=%s AND o.ingested_at<=%s
                   AND o.mapping_version=%s AND o.series_version<=%s
                   AND (NOT %s OR o.permission_version=%s)
                 ORDER BY o.source_event_key,o.revision DESC
               ), ordered AS (
                 SELECT *,
                   CASE WHEN %s THEN
                     COALESCE((metadata->'fedwatch'->>'captured_at')::timestamptz,received_at)
                   ELSE '1970-01-01T00:00:00Z'::timestamptz END AS sort_capture,
                   CASE WHEN %s THEN source_event_key ELSE '' END AS sort_key,
                   CASE WHEN %s THEN
                     CASE WHEN source_event_key ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
                       AND pg_input_is_valid(source_event_key,'date')
                       THEN source_event_key::date::timestamp AT TIME ZONE 'UTC'
                     END
                   WHEN %s THEN received_at ELSE source_event_at END AS period_stamp
                 FROM visible
               ), eligible AS (
                 SELECT * FROM ordered
                 WHERE (%s::timestamptz IS NULL OR period_stamp >= %s)
                   AND (%s::timestamptz IS NULL OR period_stamp < %s)
               ), anchor AS (
                 SELECT * FROM eligible WHERE series_version=%s AND observation_id=%s
               ), page AS (
                 SELECT e.* FROM eligible e
                 WHERE NOT %s OR EXISTS (
                   SELECT 1 FROM anchor a
                   WHERE (e.sort_capture,e.sort_key,e.partition_at,
                          e.series_version,e.observation_id)
                       < (a.sort_capture,a.sort_key,a.partition_at,
                          a.series_version,a.observation_id)
                 )
                 ORDER BY sort_capture DESC,sort_key DESC,partition_at DESC,
                          series_version DESC,observation_id DESC
                 LIMIT %s
               )
               SELECT p.*, (NOT %s OR EXISTS(SELECT 1 FROM anchor)) AS anchor_found
               FROM (SELECT 1) AS sentinel LEFT JOIN page p ON true
               ORDER BY p.sort_capture DESC,p.sort_key DESC,p.partition_at DESC,
                        p.series_version DESC,p.observation_id DESC""",
            (
                series_id,
                cutoff,
                cutoff,
                series.mapping_version,
                version,
                _current_grant_only(series),
                permission_version,
                series_id == "US_FED_RATE_PROBABILITY",
                series_id
                in {"NVDA_DAILY_OHLCV", "QLD_DAILY_OHLCV", "US_FED_RATE_PROBABILITY_ARCHIVE"},
                basis == "session_date",
                basis == "received_at",
                start,
                start,
                end,
                end,
                prior.anchor_version if prior else None,
                prior.anchor_id if prior else None,
                prior is not None,
                filters.scan_limit + 1,
                prior is not None,
            ),
        ).fetchall()
    if not rows or rows[0]["anchor_found"] is not True:
        raise ValueError("invalid history cursor anchor")
    if rows[0]["observation_id"] is None:
        rows = []
    return HistoryWindow(rows, cutoff, version, scope, start, end, basis)

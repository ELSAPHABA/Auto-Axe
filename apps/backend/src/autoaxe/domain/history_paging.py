"""Bounded authorized History query and untrusted continuation token.

The token is a position, not an authority credential or a signed snapshot.
The read-side transaction must independently validate the current grants,
series version, cutoff and anchor on every request.
"""

import base64
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.market import Quality, Series
from autoaxe.domain.types import utc_datetime, utc_string

MAX_RANGE_DAYS = 3650
MAX_SCAN = 1000
MAX_CURSOR_LENGTH = 2048
MAX_VERSION = 2**63 - 1
TimeBasis = Literal["source_event_at", "received_at", "session_date"]


def history_time_basis(series_id: str) -> TimeBasis:
    if series_id in {"NVDA_DAILY_OHLCV", "QLD_DAILY_OHLCV"}:
        return "session_date"
    if series_id.startswith("US_STOCK_DAILY_CUM_VOLUME_1S_"):
        return "received_at"
    return "source_event_at"


def stamp(value: datetime | None) -> str | None:
    return utc_string(value) if value is not None else None


@dataclass(frozen=True)
class HistoryFilter:
    limit: int
    range_days: int | None = None
    start: datetime | None = None
    end: datetime | None = None
    quality: Quality | None = None

    def __post_init__(self) -> None:
        if not 1 <= self.limit <= 200:
            raise ValueError("invalid history page limit")
        if self.range_days is not None:
            if not 1 <= self.range_days <= MAX_RANGE_DAYS:
                raise ValueError("invalid history period")
            if self.start is not None or self.end is not None:
                raise ValueError("relative and absolute history periods are exclusive")
        for bound in (self.start, self.end):
            if bound is not None:
                utc_datetime(bound)
        if self.start is not None and self.end is not None:
            if not timedelta(0) < self.end - self.start <= timedelta(days=MAX_RANGE_DAYS):
                raise ValueError("invalid history date range")

    def bounds(self, cutoff: datetime) -> tuple[datetime | None, datetime | None]:
        cutoff = utc_datetime(cutoff)
        if self.range_days is not None:
            try:
                return cutoff - timedelta(days=self.range_days), cutoff
            except OverflowError as exc:
                raise ValueError("invalid history period") from exc
        if any(bound is not None and bound > cutoff for bound in (self.start, self.end)):
            raise ValueError("history period exceeds snapshot cutoff")
        return self.start, self.end

    @property
    def scan_limit(self) -> int:
        return MAX_SCAN if self.quality is not None else self.limit

    def scope(
        self,
        series: Series,
        *,
        cutoff: datetime,
        version: int,
        permission_version: int,
        private_use: bool,
    ) -> str:
        # All ordering/filter parameters and the current grant are bound.
        # Never include a subject ID, credential or session identifier.
        return canonical_sha256(
            [
                "authorized-history-v1",
                series.id,
                series.source_id,
                series.mapping_version,
                permission_version,
                private_use,
                self.limit,
                self.range_days,
                stamp(self.start),
                stamp(self.end),
                self.quality,
                history_time_basis(series.id),
                utc_string(cutoff),
                version,
            ]
        )


@dataclass(frozen=True)
class HistoryCursor:
    scope: str
    cutoff: datetime
    version: int
    anchor_version: int
    anchor_id: UUID

    def encode(self) -> str:
        return base64.urlsafe_b64encode(
            json.dumps(
                [
                    self.scope,
                    utc_string(self.cutoff),
                    self.version,
                    self.anchor_version,
                    str(self.anchor_id),
                ],
                separators=(",", ":"),
            ).encode()
        ).decode()

    @classmethod
    def decode(cls, value: str) -> "HistoryCursor":
        try:
            if not value or len(value) > MAX_CURSOR_LENGTH:
                raise ValueError
            data = json.loads(base64.b64decode(value, altchars=b"-_", validate=True))
            if not isinstance(data, list) or len(data) != 5:
                raise ValueError
            scope, cutoff, version, anchor_version, anchor_id = data
            if (
                not isinstance(scope, str)
                or len(scope) != 64
                or any(c not in "0123456789abcdef" for c in scope)
                or not isinstance(cutoff, str)
                or type(version) is not int
                or type(anchor_version) is not int
                or not 1 <= anchor_version <= version <= MAX_VERSION
                or not isinstance(anchor_id, str)
            ):
                raise ValueError
            return cls(
                scope,
                utc_datetime(datetime.fromisoformat(cutoff)),
                version,
                anchor_version,
                UUID(anchor_id),
            )
        except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError) as exc:
            raise ValueError("invalid history cursor") from exc

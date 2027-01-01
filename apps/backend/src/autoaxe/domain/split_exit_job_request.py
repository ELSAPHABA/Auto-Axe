"""Canonical raw fixture input for exactly one fixed S75 synthetic split-exit job.

The full bounded executable tapes (including future supplied rows) are pinned,
not a provider archive. Unused signal metadata is deliberately excluded. Intake
validates structure only; no decision, hypothetical fill or evaluator runs.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from itertools import pairwise

from autoaxe.domain.calendars import EventRevision
from autoaxe.domain.replay_job_request import MAX_REQUEST_BYTES, _id
from autoaxe.domain.synthetic_bar_admission import _utc
from autoaxe.domain.synthetic_condition_ledger import (
    _EVENT,
    _MIDPOINT,
    _SIGNAL,
    _SOURCE,
)
from autoaxe.domain.synthetic_split_exit_ledger import (
    FORMAT_VERSION as LEDGER_FORMAT,
)
from autoaxe.domain.synthetic_split_exit_ledger import (
    SyntheticSplitExitLedger,
    build_synthetic_split_exit_ledger,
)
from autoaxe.domain.types import decimal_string, utc_string
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.domain.workflow_calendar import NY, XNYS_VERSION, Cycle, advance, bounds
from autoaxe.domain.workflow_replay import MAX_REPLAY_ROWS

FORMAT = "synthetic-split-exit-job-v1"
_MAX_REVISION = 2**53 - 1


@dataclass(frozen=True)
class SplitExitJobRequest:
    schedule: tuple[datetime, ...]
    signals: tuple[EventRevision, ...]
    prices: tuple[PriceFix, ...]

    def ledger(self, through: int) -> SyntheticSplitExitLedger:
        """Rebuild the actual fixed S75 prefix; never accept caller result/state."""
        return build_synthetic_split_exit_ledger(
            schedule=self.schedule, signals=self.signals, prices=self.prices, through=through
        )


def _policy() -> dict[str, str]:
    return {
        "signal_series": _SIGNAL,
        "source": _SOURCE,
        "event_key": _EVENT,
        "midpoint_series": _MIDPOINT,
        "calendar": XNYS_VERSION,
        "ledger_format": LEDGER_FORMAT,
    }


def _native_id(value: object) -> str:
    if type(value) is not str:
        raise ValueError("native synthetic job identifier required")
    return _id(value)


def _revision(value: int) -> int:
    if type(value) is not int or not 1 <= value <= _MAX_REVISION:
        raise ValueError("invalid synthetic job revision")
    return value


def _cuts(schedule: tuple[datetime, ...]) -> tuple[datetime, ...]:
    if type(schedule) is not tuple or len(schedule) != 4:
        raise ValueError("declare exactly four synthetic job cuts")
    cuts = tuple(_utc(cut) for cut in schedule)
    if any(left >= right for left, right in pairwise(cuts)):
        raise ValueError("synthetic job cuts must be strictly increasing")
    # Only review coverage and the fixed one-session reset clock are checked
    # here, not replay results. Closed or pre/post-session cuts are preserved.
    cycle: Cycle | None = None
    epoch = 0
    for cut in cuts:
        bounds(cut.astimezone(NY).date(), XNYS_VERSION)
        cycle, epoch, _ = advance(cycle, epoch, cut, 1, XNYS_VERSION)
    return cuts


def _signal(row: EventRevision) -> dict[str, object]:
    if (
        not isinstance(row, EventRevision)
        or _native_id(row.source_id) != _SOURCE
        or _native_id(row.event_key) != _EVENT
    ):
        raise ValueError("synthetic job signal must use the fixed family")
    revision, unit = _revision(row.revision), _native_id(row.unit)
    first, available = _utc(row.first_seen_at), _utc(row.available_at)
    if available < first:
        raise ValueError("signal availability precedes first observation")
    release = None if row.released_at is None else _utc(row.released_at)
    actual = None
    if row.actual is not None:
        if type(row.actual) is not str:
            raise ValueError("native synthetic signal decimal text required")
        actual = decimal_string(row.actual)
        if len(actual) > 128:
            raise ValueError("canonical synthetic signal exceeds decimal input limit")
    return {
        "revision": revision,
        "unit": unit,
        "actual": actual,
        "first_seen_at": utc_string(first),
        "available_at": utc_string(available),
        "released_at": utc_string(release) if release is not None else None,
    }


def _price_text(value: Decimal) -> str:
    if type(value) is not Decimal or not value.is_finite() or value <= 0:
        raise ValueError("native positive synthetic midpoint required")
    decimal_string(value)
    # Value-preserving compact representation, independent of caller
    # precision/rounding. Flattening 1E+128 or 1E-128 would exceed S75's
    # input length even though the original valid native price does not.
    sign, digits, exponent = value.as_tuple()
    assert isinstance(exponent, int)
    end = len(digits)
    while digits[end - 1] == 0:
        end -= 1
        exponent += 1
    canonical = str(Decimal((sign, digits[:end], exponent))).upper()
    decimal_string(canonical)
    return canonical


def _midpoint(row: PriceFix) -> tuple[tuple[datetime, int], dict[str, object]]:
    if not isinstance(row, PriceFix) or _native_id(row.series_id) != _MIDPOINT:
        raise ValueError("synthetic job price must use the fixed midpoint series")
    revision = _revision(row.revision)
    if type(row.final) is not bool:
        raise ValueError("native synthetic midpoint final flag required")
    event, available, ingested = (
        _utc(row.event_at),
        _utc(row.available_at),
        _utc(row.ingested_at),
    )
    if event > min(available, ingested):
        raise ValueError("midpoint known before its event")
    return (event, revision), {
        "ref": _native_id(row.ref),
        "revision": revision,
        "event_at": utc_string(event),
        "available_at": utc_string(available),
        "ingested_at": utc_string(ingested),
        "price": _price_text(row.price),
        "currency": _native_id(row.currency),
        "adjustment": _native_id(row.adjustment),
        "generation": _native_id(row.generation),
        "final": row.final,
    }


def _json(wire: dict[str, object]) -> bytes:
    return json.dumps(
        wire, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def encode_split_exit_job_request(
    *,
    schedule: tuple[datetime, ...],
    signals: tuple[EventRevision, ...],
    prices: tuple[PriceFix, ...],
) -> bytes:
    """Pin all supplied valid fixture rows without selecting/evaluating any cut."""
    cuts = _cuts(schedule)
    if (
        type(signals) is not tuple
        or len(signals) > MAX_REPLAY_ROWS
        or type(prices) is not tuple
        or len(prices) > MAX_REPLAY_ROWS
    ):
        raise ValueError("invalid bounded synthetic split-exit job tapes")
    signal_rows: dict[int, dict[str, object]] = {}
    for row in signals:
        item = _signal(row)
        if row.revision in signal_rows:
            raise ValueError("duplicate synthetic job signal revision")
        signal_rows[row.revision] = item
    price_rows: dict[tuple[datetime, int], dict[str, object]] = {}
    for price in prices:
        key, item = _midpoint(price)
        if key in price_rows:
            raise ValueError("duplicate synthetic job midpoint revision")
        price_rows[key] = item
    body = _json(
        {
            "format_version": FORMAT,
            "policy": _policy(),
            "schedule": [utc_string(cut) for cut in cuts],
            "signals": [signal_rows[k] for k in sorted(signal_rows)],
            "prices": [price_rows[k] for k in sorted(price_rows)],
        }
    )
    if len(body) > MAX_REQUEST_BYTES:
        raise ValueError("synthetic split-exit job exceeds byte limit")
    return body


def _time(value: object) -> datetime:
    if type(value) is not str or len(value) > 64:
        raise ValueError("invalid synthetic job timestamp text")
    return _utc(datetime.fromisoformat(value))


def _price(value: object) -> Decimal:
    if type(value) is not str or not 1 <= len(value) <= 128:
        raise ValueError("invalid synthetic midpoint decimal text")
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("invalid synthetic midpoint decimal") from exc


def decode_split_exit_job_request(body: bytes, trusted_sha256: str) -> SplitExitJobRequest:
    """Verify size and external pin before parsing; require exact canonical re-encoding."""
    if (
        type(body) is not bytes
        or not 1 <= len(body) <= MAX_REQUEST_BYTES
        or type(trusted_sha256) is not str
        or not re.fullmatch(r"[0-9a-f]{64}", trusted_sha256)
        or sha256(body).hexdigest() != trusted_sha256
    ):
        raise ValueError("invalid synthetic split-exit job request size or pin")
    try:
        wire = json.loads(body.decode("utf-8"))
        if (
            not isinstance(wire, dict)
            or wire["format_version"] != FORMAT
            or wire["policy"] != _policy()
        ):
            raise ValueError("invalid synthetic split-exit job policy or format")
        schedule, signals, prices = wire["schedule"], wire["signals"], wire["prices"]
        if (
            not isinstance(schedule, list)
            or len(schedule) != 4
            or not isinstance(signals, list)
            or len(signals) > MAX_REPLAY_ROWS
            or not isinstance(prices, list)
            or len(prices) > MAX_REPLAY_ROWS
        ):
            raise ValueError("invalid bounded synthetic job wire tapes")
        request = SplitExitJobRequest(
            schedule=tuple(_time(cut) for cut in schedule),
            signals=tuple(
                EventRevision(
                    event_key=_EVENT,
                    source_id=_SOURCE,
                    scheduled_at=None,
                    released_at=None if row["released_at"] is None else _time(row["released_at"]),
                    first_seen_at=_time(row["first_seen_at"]),
                    available_at=_time(row["available_at"]),
                    actual=row["actual"],
                    forecast=None,
                    previous=None,
                    unit=_native_id(row["unit"]),
                    revision=_revision(row["revision"]),
                    source_url="https://fixture.invalid/replay",
                )
                for row in signals
            ),
            prices=tuple(
                PriceFix(
                    series_id=_MIDPOINT,
                    ref=_native_id(row["ref"]),
                    revision=_revision(row["revision"]),
                    event_at=_time(row["event_at"]),
                    available_at=_time(row["available_at"]),
                    ingested_at=_time(row["ingested_at"]),
                    price=_price(row["price"]),
                    currency=_native_id(row["currency"]),
                    adjustment=_native_id(row["adjustment"]),
                    generation=_native_id(row["generation"]),
                    final=row["final"],
                )
                for row in prices
            ),
        )
        if body != encode_split_exit_job_request(
            schedule=request.schedule, signals=request.signals, prices=request.prices
        ):
            raise ValueError("noncanonical synthetic split-exit job request")
    except (AttributeError, IndexError, KeyError, OverflowError, RecursionError, TypeError) as exc:
        raise ValueError("invalid synthetic split-exit job request") from exc
    return request

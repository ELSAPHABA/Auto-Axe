"""Cutoff admission of one pinned supplied synthetic OHLC bar, with no source I/O."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from itertools import islice
from typing import Literal

from autoaxe.domain.synthetic_bar_touch import BarTouchStatus, _price, classify_synthetic_bar_touch
from autoaxe.domain.types import utc_datetime

MAX_BAR_REVISIONS = 1024
_MAX_REVISION = 9_007_199_254_740_991

BarRevisionStatus = Literal["FINAL", "PROVISIONAL", "INVALIDATED"]
BarAdmissionStatus = Literal["ADMITTED", "NO_ELIGIBLE_REVISION", "PROVISIONAL", "INVALIDATED"]
_Prices = tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]


@dataclass(frozen=True)
class SyntheticBarRevision:
    """Fixture assertion; metadata and OHLC are checked when relevant to the cut."""

    source_id: str
    series_id: str
    start_at: datetime
    end_at: datetime
    revision: int
    status: BarRevisionStatus
    available_at: datetime
    ingested_at: datetime
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    close: Decimal | None = None


@dataclass(frozen=True)
class SyntheticBarAdmission:
    """An absent touch is distinct from a final bar's NO_TOUCH classification."""

    status: BarAdmissionStatus
    revision: int | None
    touch: BarTouchStatus | None


@dataclass(frozen=True)
class _Eligible:
    status: BarRevisionStatus
    available_at: datetime
    ingested_at: datetime
    prices: _Prices


@dataclass(frozen=True)
class _FinalBarEvidence:
    source_id: str
    series_id: str
    start_at: datetime
    end_at: datetime
    cutoff: datetime
    prices: tuple[Decimal, Decimal, Decimal, Decimal]
    lower: Decimal
    upper: Decimal


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("timezone-aware synthetic bar datetime required")
    if type(value) is not datetime:
        value = datetime.combine(datetime.date(value), datetime.timetz(value))
    try:
        return utc_datetime(value)
    except OverflowError as exc:
        raise ValueError("synthetic bar timestamp outside UTC datetime range") from exc


def _pin(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value):
        raise ValueError("invalid synthetic bar source or series pin")
    return str.__str__(value)


def _same_price(left: Decimal | None, right: Decimal | None) -> bool:
    if left is None or right is None:
        return left is right
    if not isinstance(left, Decimal) or not isinstance(right, Decimal):
        return False
    a, b = Decimal(left), Decimal(right)
    if a.as_tuple() == b.as_tuple():
        return True
    if not a.is_finite() or not b.is_finite() or a != b:
        return False
    # Numeric aliases are equivalent only if neither spelling would invalidate
    # an otherwise admitted bar. Do not let row order mask a malformed duplicate.
    try:
        _price(a, "bar value")
        _price(b, "bar value")
    except ValueError:
        return False
    return True


def _same_revision(a: _Eligible, b: _Eligible) -> bool:
    return (
        a.status == b.status
        and a.available_at == b.available_at
        and a.ingested_at == b.ingested_at
        and all(_same_price(x, y) for x, y in zip(a.prices, b.prices, strict=True))
    )


def classify_synthetic_bar_at_cut(
    *,
    source_id: str,
    series_id: str,
    start_at: datetime,
    end_at: datetime,
    cutoff: datetime,
    revisions: Sequence[SyntheticBarRevision],
    lower: Decimal,
    upper: Decimal,
) -> SyntheticBarAdmission:
    """Use the highest known revision after the bar end and both asserted clocks.

    Each of the three clocks is inclusive and independent. A latest visible
    provisional or invalidated revision withholds the result; a previously
    final revision is not a fallback. This is synthetic fixture admission,
    not proof of actual provider finality or evidence authentication.
    """
    result, _ = _classify_bar_at_cut(
        source_id=source_id,
        series_id=series_id,
        start_at=start_at,
        end_at=end_at,
        cutoff=cutoff,
        revisions=revisions,
        lower=lower,
        upper=upper,
    )
    return result


def _classify_bar_at_cut(
    *,
    source_id: str,
    series_id: str,
    start_at: datetime,
    end_at: datetime,
    cutoff: datetime,
    revisions: Sequence[SyntheticBarRevision],
    lower: Decimal,
    upper: Decimal,
) -> tuple[SyntheticBarAdmission, _FinalBarEvidence | None]:
    """Return the exact validated FINAL evidence without a second tape traversal."""
    source, series = _pin(source_id), _pin(series_id)
    start, end, cut = _utc(start_at), _utc(end_at), _utc(cutoff)
    if start >= end:
        raise ValueError("synthetic bar start must precede end")
    lower, upper = _price(lower, "lower"), _price(upper, "upper")
    if lower >= upper:
        raise ValueError("lower boundary must be strictly below upper boundary")
    if not isinstance(revisions, Sequence) or isinstance(revisions, str | bytes | bytearray):
        raise ValueError("synthetic bar revisions must be an ordered sequence")
    tape = tuple(islice(revisions, MAX_BAR_REVISIONS + 1))
    if len(tape) > MAX_BAR_REVISIONS:
        raise ValueError("synthetic bar revision tape exceeds fixture bound")
    if cut < end:
        return SyntheticBarAdmission("NO_ELIGIBLE_REVISION", None, None), None

    known: dict[int, _Eligible] = {}
    for row in tape:
        if not isinstance(row, SyntheticBarRevision):
            raise ValueError("synthetic bar revision record required")
        if (
            not isinstance(row.source_id, str)
            or not isinstance(row.series_id, str)
            or (str.__str__(row.source_id), str.__str__(row.series_id)) != (source, series)
        ):
            continue
        if _utc(row.start_at) != start or _utc(row.end_at) != end:
            continue
        available = _utc(row.available_at)
        if available > cut:
            continue
        ingested = _utc(row.ingested_at)
        if ingested > cut:
            continue
        if type(row.revision) is not int or not 1 <= row.revision <= _MAX_REVISION:
            raise ValueError("invalid eligible synthetic bar revision")
        if type(row.status) is not str or row.status not in ("FINAL", "PROVISIONAL", "INVALIDATED"):
            raise ValueError("invalid eligible synthetic bar status")
        item = _Eligible(row.status, available, ingested, (row.open, row.high, row.low, row.close))
        prior = known.get(row.revision)
        if prior is None:
            known[row.revision] = item
        elif not _same_revision(prior, item):
            raise ValueError("conflicting eligible synthetic bar revision")
    if not known:
        return SyntheticBarAdmission("NO_ELIGIBLE_REVISION", None, None), None
    version = max(known)
    chosen = known[version]
    if chosen.status != "FINAL":
        return SyntheticBarAdmission(chosen.status, version, None), None

    opening, high, low, close = chosen.prices
    if opening is None or high is None or low is None or close is None:
        raise ValueError("final synthetic bar requires complete OHLC")
    touch = classify_synthetic_bar_touch(
        open=opening, high=high, low=low, close=close, lower=lower, upper=upper
    )
    evidence = _FinalBarEvidence(
        source,
        series,
        start,
        end,
        cut,
        (Decimal(opening), Decimal(high), Decimal(low), Decimal(close)),
        lower,
        upper,
    )
    return SyntheticBarAdmission("ADMITTED", version, touch), evidence

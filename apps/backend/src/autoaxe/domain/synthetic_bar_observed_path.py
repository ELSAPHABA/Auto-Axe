"""Check supplied chronological synthetic samples against one OHLC bar."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from itertools import islice

from autoaxe.domain.synthetic_bar_touch import BarTouchStatus, _price, classify_synthetic_bar_touch
from autoaxe.domain.types import utc_datetime

MAX_BAR_OBSERVATIONS = 1024


@dataclass(frozen=True)
class SyntheticBarPathObservation:
    """A fixture sample's timestamp and price, without availability or fill evidence."""

    at: datetime
    price: Decimal


@dataclass(frozen=True)
class SyntheticBarPathResult:
    """The side and optional zero-based index on the supplied, declared-complete path."""

    status: BarTouchStatus
    observation_index: int | None


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("timezone-aware synthetic path datetime required")
    if type(value) is not datetime:
        value = datetime.combine(datetime.date(value), datetime.timetz(value))
    try:
        return utc_datetime(value)
    except OverflowError as exc:
        raise ValueError("synthetic path timestamp outside UTC datetime range") from exc


def classify_synthetic_bar_observed_path(
    *,
    start_at: datetime,
    end_at: datetime,
    open: Decimal,
    high: Decimal,
    low: Decimal,
    close: Decimal,
    lower: Decimal,
    upper: Decimal,
    observations: Sequence[SyntheticBarPathObservation],
    complete: bool,
) -> SyntheticBarPathResult:
    """Use a declared sample set in the start-inclusive, end-exclusive UTC window.

    Completeness is a fixture assertion checked against the bar, not a source
    or point-in-time admission proof. A partial path cannot promote the
    bar-only answer or report the first index. There is no interpolation,
    execution price or fill between observations.
    """
    if type(complete) is not bool:
        raise ValueError("synthetic path completeness must be an explicit bool")
    start, end = _utc(start_at), _utc(end_at)
    if start >= end:
        raise ValueError("synthetic path start must precede end")
    bar_status = classify_synthetic_bar_touch(
        open=open, high=high, low=low, close=close, lower=lower, upper=upper
    )
    # Detach scalar subclasses for the path comparisons, as in bar validation.
    opening, maximum, minimum, ending, lower, upper = map(
        Decimal, (open, high, low, close, lower, upper)
    )
    if not isinstance(observations, Sequence) or isinstance(observations, str | bytes | bytearray):
        raise ValueError("synthetic path samples must be an ordered sequence")

    previous: datetime | None = None
    first: Decimal | None = None
    last: Decimal | None = None
    observed_min, observed_max = maximum, minimum
    status: BarTouchStatus = "NO_TOUCH"
    touch_index: int | None = None
    for index, observation in enumerate(islice(observations, MAX_BAR_OBSERVATIONS + 1)):
        if index == MAX_BAR_OBSERVATIONS:
            raise ValueError("synthetic path exceeds observation cap")
        if not isinstance(observation, SyntheticBarPathObservation):
            raise ValueError("synthetic path requires timestamped observation records")
        at = _utc(observation.at)
        if not start <= at < end:
            raise ValueError(
                "synthetic path observation outside start-inclusive, end-exclusive window"
            )
        if previous is not None and at <= previous:
            raise ValueError("synthetic path observation times must strictly increase")
        previous = at
        value = _price(observation.price, "observation price")
        if not minimum <= value <= maximum:
            raise ValueError("synthetic path observation outside bar envelope")
        if complete:
            if first is None:
                first = value
            last = value
            observed_min, observed_max = min(observed_min, value), max(observed_max, value)
            if touch_index is None:
                if value <= lower:
                    status, touch_index = "LOWER_FIRST", index
                elif value >= upper:
                    status, touch_index = "UPPER_FIRST", index

    if not complete:
        return SyntheticBarPathResult(bar_status, None)
    if first is None:
        raise ValueError("complete synthetic path requires at least one observation")
    if (first, last, observed_min, observed_max) != (opening, ending, minimum, maximum):
        raise ValueError("complete synthetic path does not match the bar OHLC")
    return SyntheticBarPathResult(status, touch_index)

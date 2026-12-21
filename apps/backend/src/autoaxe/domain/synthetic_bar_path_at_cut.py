"""Refine a synthetic bar at a cutoff only with its matching complete fixture path."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from autoaxe.domain.synthetic_bar_admission import (
    BarAdmissionStatus,
    SyntheticBarRevision,
    _classify_bar_at_cut,
    _utc,
)
from autoaxe.domain.synthetic_bar_observed_path import (
    SyntheticBarPathObservation,
    classify_synthetic_bar_observed_path,
)
from autoaxe.domain.synthetic_bar_touch import BarTouchStatus


@dataclass(frozen=True)
class SyntheticBarPathReceipt:
    """Fixture path scope and two asserted clocks, not provider authentication."""

    source_id: str
    series_id: str
    start_at: datetime
    end_at: datetime
    revision: int
    available_at: datetime
    ingested_at: datetime
    observations: Sequence[SyntheticBarPathObservation]
    complete: bool


@dataclass(frozen=True)
class SyntheticBarPathAtCutResult:
    """Coarse admission plus an optional zero-based observed index, never a fill."""

    status: BarAdmissionStatus
    revision: int | None
    touch: BarTouchStatus | None
    observation_index: int | None
    path_used: bool


def classify_synthetic_bar_path_at_cut(
    *,
    source_id: str,
    series_id: str,
    start_at: datetime,
    end_at: datetime,
    cutoff: datetime,
    revisions: Sequence[SyntheticBarRevision],
    lower: Decimal,
    upper: Decimal,
    path: SyntheticBarPathReceipt | None = None,
) -> SyntheticBarPathAtCutResult:
    """Use only the selected FINAL bar and an exact, already known complete path.

    A different source, series, window or revision cannot refine the coarse
    result, even if its prices match. The two path clocks independently gate
    access to its observations. A matching visible complete path must reconcile
    with the bar, not fall back when contradictory. This is fixture reasoning
    over supplied samples, not source verification or simulated execution.
    """
    admission, evidence = _classify_bar_at_cut(
        source_id=source_id,
        series_id=series_id,
        start_at=start_at,
        end_at=end_at,
        cutoff=cutoff,
        revisions=revisions,
        lower=lower,
        upper=upper,
    )
    coarse = SyntheticBarPathAtCutResult(
        admission.status, admission.revision, admission.touch, None, False
    )
    if evidence is None or path is None:
        return coarse
    if not isinstance(path, SyntheticBarPathReceipt):
        raise ValueError("synthetic path receipt required")
    if path.complete is False:
        return coarse
    if (
        not isinstance(path.source_id, str)
        or not isinstance(path.series_id, str)
        or (str.__str__(path.source_id), str.__str__(path.series_id))
        != (evidence.source_id, evidence.series_id)
        or type(path.revision) is not int
        or path.revision != admission.revision
    ):
        return coarse
    if _utc(path.start_at) != evidence.start_at or _utc(path.end_at) != evidence.end_at:
        return coarse
    if _utc(path.available_at) > evidence.cutoff or _utc(path.ingested_at) > evidence.cutoff:
        return coarse
    if type(path.complete) is not bool:
        raise ValueError("synthetic path receipt completeness must be an explicit bool")

    opening, high, low, close = evidence.prices
    selected = classify_synthetic_bar_observed_path(
        start_at=evidence.start_at,
        end_at=evidence.end_at,
        open=opening,
        high=high,
        low=low,
        close=close,
        lower=evidence.lower,
        upper=evidence.upper,
        observations=path.observations,
        complete=True,
    )
    return SyntheticBarPathAtCutResult(
        admission.status, admission.revision, selected.status, selected.observation_index, True
    )

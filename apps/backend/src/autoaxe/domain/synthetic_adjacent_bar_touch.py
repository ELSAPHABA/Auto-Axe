"""Earliest synthetic boundary touch across two supplied, adjacent half-open bars."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from autoaxe.domain.synthetic_bar_admission import SyntheticBarRevision, _utc
from autoaxe.domain.synthetic_bar_path_at_cut import (
    SyntheticBarPathAtCutResult,
    SyntheticBarPathReceipt,
    classify_synthetic_bar_path_at_cut,
)
from autoaxe.domain.synthetic_bar_touch import BarTouchStatus


@dataclass(frozen=True)
class SyntheticBarWindow:
    """Requested window and its raw fixture evidence, not a preclassified answer."""

    start_at: datetime
    end_at: datetime
    revisions: Sequence[SyntheticBarRevision]
    path: SyntheticBarPathReceipt | None = None


@dataclass(frozen=True)
class SyntheticAdjacentBarTouchResult:
    """Zero-based deciding/blocking window; only a proven two-bar NO_TOUCH has no index."""

    status: BarTouchStatus | Literal["UNAVAILABLE"]
    window_index: int | None
    evidence: tuple[SyntheticBarPathAtCutResult, ...]


def classify_synthetic_adjacent_bar_touch(
    *,
    source_id: str,
    series_id: str,
    cutoff: datetime,
    first: SyntheticBarWindow,
    second: SyntheticBarWindow,
    lower: Decimal,
    upper: Decimal,
) -> SyntheticAdjacentBarTouchResult:
    """Advance past a window only when S40 proves NO_TOUCH at the common cutoff.

    Bar geometry is always checked; a later revision tape or path is not read
    once the earlier window decides or blocks the answer. Evidence retains the
    admission reason, selected revision and any window-local observation index.
    No interpolation, execution, or fill is inferred from a boundary touch.
    """
    if not isinstance(first, SyntheticBarWindow) or not isinstance(second, SyntheticBarWindow):
        raise ValueError("two explicit synthetic bar windows required")
    a, b = _utc(first.start_at), _utc(first.end_at)
    c, d = _utc(second.start_at), _utc(second.end_at)
    if not (a < b == c < d):
        raise ValueError("synthetic windows must be nonempty, chronological and exactly adjacent")
    cut = _utc(cutoff)

    evidence: tuple[SyntheticBarPathAtCutResult, ...] = ()
    for index, (window, start, end) in enumerate(((first, a, b), (second, c, d))):
        bar = classify_synthetic_bar_path_at_cut(
            source_id=source_id,
            series_id=series_id,
            start_at=start,
            end_at=end,
            cutoff=cut,
            revisions=window.revisions,
            lower=lower,
            upper=upper,
            path=window.path,
        )
        evidence += (bar,)
        if bar.status != "ADMITTED" or bar.touch is None:
            return SyntheticAdjacentBarTouchResult("UNAVAILABLE", index, evidence)
        if bar.touch != "NO_TOUCH":
            return SyntheticAdjacentBarTouchResult(bar.touch, index, evidence)
    return SyntheticAdjacentBarTouchResult("NO_TOUCH", None, evidence)

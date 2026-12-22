"""Exact five-day feature vectors for one offline synthetic development fold."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction
from typing import Literal, get_args

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_cumulative_return import _admit
from autoaxe.domain.weekly_daily_returns import build_weekly_daily_returns
from autoaxe.domain.weekly_dataset import MAX_DATASET_ANCHORS, MAX_DATASET_ROWS, _bounded
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_research import PriceFix, ResearchLabel, Target, _label
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

type Basis = tuple[str, str, str, str]  # series, currency, adjustment, generation
type Split = Literal["TRAIN", "VALIDATION"]
type LabelDrop = Literal["label_unavailable_at_fit", "label_basis_mismatch"]


@dataclass(frozen=True)
class WeeklyDailyTrainRow:
    anchor: WeeklyAnchor
    x: tuple[Fraction, ...]  # five in Mon–Fri order
    feature_fixes: tuple[PriceFix, ...]  # preceding week's last close, then Mon–Fri
    label: ResearchLabel


@dataclass(frozen=True)
class WeeklyDailyValidationRow:
    anchor: WeeklyAnchor
    x: tuple[Fraction, ...]
    feature_fixes: tuple[PriceFix, ...]


@dataclass(frozen=True)
class WeeklyDailyDroppedRow:
    anchor: WeeklyAnchor
    split: Split
    reason: Literal["incomplete_features", "label_unavailable_at_fit", "label_basis_mismatch"]
    day_reasons: tuple[tuple[date, str], ...]


@dataclass(frozen=True)
class WeeklyDailyFeatureFold:
    series_id: str
    target: Target
    window: BaselineWindow
    holdout_start: datetime
    basis: Basis | None
    train: tuple[WeeklyDailyTrainRow, ...]
    validation: tuple[WeeklyDailyValidationRow, ...]
    dropped: tuple[WeeklyDailyDroppedRow, ...]


def _basis(fix: PriceFix) -> Basis:
    return fix.series_id, fix.currency, fix.adjustment, fix.generation


def _target(
    anchor: WeeklyAnchor,
    friday_fix: PriceFix,
    target: Target,
    fit_at: datetime,
    by_event: dict[datetime, list[PriceFix]],
) -> ResearchLabel | LabelDrop:
    # Called only for a complete TRAIN row. Query only this target's price event(s).
    monday = bounds(anchor.friday + timedelta(days=3), XNYS_VERSION)
    if monday is None:
        raise ValueError("complete daily feature row has no reviewed Monday session")
    opening, closing = monday
    cut = fit_at - datetime.resolution

    def pick(at: datetime) -> PriceFix | None:
        return _admit(by_event, at, friday_fix.series_id, cut) if at in by_event else None

    if target == "MONDAY_INTRADAY":
        start, end = pick(opening), pick(closing)
    else:
        start = friday_fix  # Never revise Friday's frozen feature at fit time.
        end = pick(opening if target == "MONDAY_GAP" else closing)
    if start is None or end is None:
        return "label_unavailable_at_fit"
    if _basis(start) != _basis(friday_fix) or _basis(end) != _basis(friday_fix):
        return "label_basis_mismatch"
    label = _label(target, start, end)
    if label is None or label.known_at >= fit_at:
        raise ValueError("inconsistent selected daily training label")
    return label


def build_weekly_daily_feature_fold(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: Sequence[WeeklyAnchor],
    rows: Sequence[PriceFix],
) -> WeeklyDailyFeatureFold:
    """Admit only complete raw-origin vectors. Never look up validation outcome prices.

    Monday close can legitimately be a historical *feature* for another Friday.
    No label, score or fitted statistic is attached to any validation row.
    """
    if type(series_id) is not str or not 1 <= len(series_id) <= 256 or not series_id.strip():
        raise ValueError("invalid daily feature series")
    series_id.encode("utf-8")
    if type(target) is not str or target not in get_args(Target):
        raise ValueError("invalid daily feature target")
    if (
        not isinstance(plan, DevelopmentPlan)
        or type(plan.windows) is not tuple
        or len(plan.windows) != 1
    ):
        raise ValueError("daily feature fold requires one development window")
    window = plan.windows[0]
    if (
        not isinstance(window, BaselineWindow)
        or not window.fit_at < window.validation_end <= plan.holdout_start
    ):
        raise ValueError("daily feature window must precede the holdout")

    requested = _bounded(anchors, MAX_DATASET_ANCHORS, "anchors")
    if any(not isinstance(a, WeeklyAnchor) for a in requested):
        raise ValueError("daily feature fold requires weekly anchors")
    candidates = tuple(a for a in requested if a.cutoff < window.validation_end)
    if len({a.friday for a in candidates}) != len(candidates):
        raise ValueError("duplicate in-scope daily feature Friday")
    raw = _bounded(rows, MAX_DATASET_ROWS, "price rows")
    if any(not isinstance(row, PriceFix) for row in raw):
        raise ValueError("daily feature fold requires price fixes")
    tape = tuple(
        r
        for r in raw
        if r.series_id == series_id
        and r.available_at < window.validation_end
        and r.ingested_at < window.validation_end
    )
    by_event: dict[datetime, list[PriceFix]] = {}
    for r in tape:
        by_event.setdefault(r.event_at, []).append(r)

    basis: Basis | None = None
    train: list[WeeklyDailyTrainRow] = []
    validation: list[WeeklyDailyValidationRow] = []
    dropped: list[WeeklyDailyDroppedRow] = []
    for candidate in sorted(candidates, key=lambda a: a.cutoff):
        # Physically withhold both future receipts and this anchor's Monday outcomes.
        visible = tuple(
            r
            for r in tape
            if r.available_at <= candidate.cutoff and r.ingested_at <= candidate.cutoff
        )
        daily = build_weekly_daily_returns(series_id=series_id, anchor=candidate, rows=visible)
        anchor = daily.weekly.anchor
        split: Split = "TRAIN" if anchor.cutoff < window.fit_at else "VALIDATION"
        missing = tuple((d.day, d.reason) for d in daily.days if d.reason is not None)
        if missing:
            dropped.append(WeeklyDailyDroppedRow(anchor, split, "incomplete_features", missing))
            continue
        x = tuple(d.return_exact for d in daily.days if d.return_exact is not None)
        selected = (daily.weekly.prior_fix, *(d.current_fix for d in daily.days))
        fixes = tuple(p for p in selected if p is not None)
        if len(x) != 5 or len(fixes) != 6:
            raise ValueError("inconsistent complete five-day feature evidence")
        if split == "TRAIN":
            label = _target(anchor, fixes[-1], target, window.fit_at, by_event)
            if isinstance(label, str):
                dropped.append(WeeklyDailyDroppedRow(anchor, split, label, ()))
                continue
            train.append(WeeklyDailyTrainRow(anchor, x, fixes, label))
        else:
            validation.append(WeeklyDailyValidationRow(anchor, x, fixes))
        effective_basis = _basis(fixes[-1])
        if basis is not None and effective_basis != basis:
            raise ValueError("mixed price basis across admitted daily feature rows")
        basis = effective_basis
    return WeeklyDailyFeatureFold(
        series_id,
        target,
        window,
        plan.holdout_start,
        basis,
        tuple(train),
        tuple(validation),
        tuple(dropped),
    )

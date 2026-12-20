"""Point-in-time, target-specific chronological fold for offline weekly research."""

from dataclasses import dataclass
from datetime import date, datetime

from autoaxe.domain.types import utc_datetime
from autoaxe.domain.weekly_research import PriceFix, ResearchLabel, Target, resolve_weekly_inputs
from autoaxe.domain.workflow_calendar import NY


@dataclass(frozen=True)
class WeeklyAnchor:
    friday: date
    cutoff: datetime

    def __post_init__(self) -> None:
        cut = utc_datetime(self.cutoff)
        if self.friday.weekday() != 4 or cut.astimezone(NY).date() != self.friday:
            raise ValueError("invalid weekly anchor")
        object.__setattr__(self, "cutoff", cut)


@dataclass(frozen=True)
class TrainWeek:
    anchor: WeeklyAnchor
    feature: PriceFix
    label: ResearchLabel


@dataclass(frozen=True)
class ValidationWeek:
    anchor: WeeklyAnchor
    feature: PriceFix


@dataclass(frozen=True)
class WeeklyFold:
    train: tuple[TrainWeek, ...]
    validation: tuple[ValidationWeek, ...]


def build_weekly_fold(
    series_id: str,
    target: Target,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
    fit_at: datetime,
    validation_end: datetime,
) -> WeeklyFold:
    """Freeze each Friday feature; admit only labels known strictly before fitting."""
    fit = utc_datetime(fit_at)
    end = utc_datetime(validation_end)
    if fit >= end or not series_id:
        raise ValueError("invalid weekly fold")
    if len({anchor.friday for anchor in anchors}) != len(anchors):
        raise ValueError("duplicate weekly anchor")

    train: list[TrainWeek] = []
    validation: list[ValidationWeek] = []
    for anchor in sorted(anchors, key=lambda item: item.cutoff):
        if anchor.cutoff >= end:
            break
        training = anchor.cutoff < fit
        # The selector is inclusive. Move the cutoff one representable unit
        # back BEFORE selecting revisions, not after a future revision wins.
        label_cutoff = fit - datetime.resolution if training else anchor.cutoff
        selected = resolve_weekly_inputs(
            anchor.friday, series_id, anchor.cutoff, label_cutoff, rows
        )
        if selected.excluded_reason is not None or selected.friday_close is None:
            continue
        if not training:
            validation.append(ValidationWeek(anchor, selected.friday_close))
            continue
        for label in selected.research().labels:
            if label.target_id == target:
                train.append(TrainWeek(anchor, selected.friday_close, label))
    return WeeklyFold(tuple(train), tuple(validation))

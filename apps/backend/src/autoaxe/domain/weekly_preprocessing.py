"""Train-only Friday-close scaling for synthetic offline research folds."""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Literal

from autoaxe.domain.types import utc_datetime
from autoaxe.domain.weekly_fold import TrainWeek, ValidationWeek, WeeklyAnchor
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

PREPROCESSING_VERSION = "weekly-friday-close-population-scaler-v1"
PriceBasis = tuple[str, str, str, str]


@dataclass(frozen=True)
class WeeklyPreprocessing:
    fit_at: datetime
    basis: PriceBasis | None
    train_refs: tuple[str, ...]
    mean: Decimal | None
    stddev: Decimal | None
    scale: Decimal | None
    abstention: Literal["no_training_rows"] | None
    version: str = PREPROCESSING_VERSION


@dataclass(frozen=True)
class ScaledValidationWeek:
    anchor: WeeklyAnchor
    feature_ref: str
    scaled_close: Decimal | None


def _basis(feature: PriceFix) -> PriceBasis:
    return feature.series_id, feature.currency, feature.adjustment, feature.generation


def _require_frozen_feature(anchor: WeeklyAnchor, feature: PriceFix) -> None:
    session = bounds(anchor.friday, XNYS_VERSION)
    if (
        session is None
        or feature.event_at != session[1]
        or not feature.final
        or max(feature.available_at, feature.ingested_at) > anchor.cutoff
    ):
        raise ValueError("weekly preprocessing requires a frozen Friday feature")


def fit_weekly_preprocessing(train: tuple[TrainWeek, ...], fit_at: datetime) -> WeeklyPreprocessing:
    """Use only admitted training rows and never label values or validation rows."""
    cut = utc_datetime(fit_at)
    if not train:
        return WeeklyPreprocessing(cut, None, (), None, None, None, "no_training_rows")
    if len({week.anchor.friday for week in train}) != len(train):
        raise ValueError("duplicate training week")

    ordered = sorted(train, key=lambda week: week.anchor.cutoff)
    basis = _basis(ordered[0].feature)
    for week in ordered:
        if week.anchor.cutoff >= cut or utc_datetime(week.label.known_at) >= cut:
            raise ValueError("training feature and label must be known before fitting")
        _require_frozen_feature(week.anchor, week.feature)
        if _basis(week.feature) != basis:
            raise ValueError("mixed training price basis")

    prices = tuple(week.feature.price for week in ordered)
    origin = prices[0]
    if all(price == origin for price in prices):
        # Preserve the exact constant; summing it could round it before dividing.
        mean, stddev, scale = origin, Decimal(0), Decimal(1)
    else:
        with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
            offsets = tuple(price - origin for price in prices)
            average_offset = sum(offsets, Decimal(0)) / len(offsets)
            variance = sum(((x - average_offset) ** 2 for x in offsets), Decimal(0)) / len(offsets)
            mean = origin + average_offset
            stddev = variance.sqrt()
            if not stddev:
                raise ValueError("nonconstant training scale exceeds Decimal limits")
            scale = stddev
    return WeeklyPreprocessing(
        cut, basis, tuple(week.feature.ref for week in ordered), mean, stddev, scale, None
    )


def _validated_fit_cut(fitted: WeeklyPreprocessing) -> datetime:
    if fitted.version != PREPROCESSING_VERSION:
        raise ValueError("unsupported weekly preprocessing version")
    cut = utc_datetime(fitted.fit_at)
    mean, stddev, scale = fitted.mean, fitted.stddev, fitted.scale
    if fitted.abstention == "no_training_rows":
        valid = fitted.basis is None and not fitted.train_refs and mean is stddev is scale is None
    else:
        valid = (
            fitted.abstention is None
            and fitted.basis is not None
            and len(fitted.basis) == 4
            and all(fitted.basis)
            and bool(fitted.train_refs)
            and all(fitted.train_refs)
            and isinstance(mean, Decimal)
            and isinstance(stddev, Decimal)
            and isinstance(scale, Decimal)
            and all(value.is_finite() for value in (mean, stddev, scale))
            and mean > 0
            and stddev >= 0
            and scale == (stddev or Decimal(1))
        )
    if not valid:
        raise ValueError("invalid weekly preprocessing fit")
    return cut


def transform_weekly_validation(
    fitted: WeeklyPreprocessing, validation: tuple[ValidationWeek, ...]
) -> tuple[ScaledValidationWeek, ...]:
    """Apply an already-frozen fit to held-out features, never refitting."""
    cut = _validated_fit_cut(fitted)
    if len({week.anchor.friday for week in validation}) != len(validation):
        raise ValueError("duplicate validation week")

    mean, scale = fitted.mean, fitted.scale
    result: list[ScaledValidationWeek] = []
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        for week in sorted(validation, key=lambda week: week.anchor.cutoff):
            if week.anchor.cutoff < cut:
                raise ValueError("validation feature must not precede fitting")
            feature = week.feature
            _require_frozen_feature(week.anchor, feature)
            scaled = None
            if mean is not None and scale is not None:
                if _basis(feature) != fitted.basis:
                    raise ValueError("validation price basis differs from training")
                scaled = (feature.price - mean) / scale
            result.append(ScaledValidationWeek(week.anchor, feature.ref, scaled))
    return tuple(result)

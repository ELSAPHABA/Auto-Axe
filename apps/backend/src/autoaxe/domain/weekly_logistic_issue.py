"""Issue frozen synthetic validation-only logistic probabilities, without scoring.

S78 fits the training-only fold once. S49 selects the exact point-in-time
Friday features and applies that frozen scaler. No Monday labels, holdout
features, parameter selection, order decisions, persistence, or network.
"""

from dataclasses import dataclass
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)
from math import exp, isfinite
from typing import Literal

from autoaxe.domain.weekly_dataset import MAX_DATASET_ANCHORS, MAX_DATASET_ROWS
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_fit import WeeklyLogisticFitResult, fit_development_logistic
from autoaxe.domain.weekly_logistic_inputs import _validation_features, _validation_projection
from autoaxe.domain.weekly_preprocessing import _basis
from autoaxe.domain.weekly_research import PriceFix, Target

LogisticIssueReason = Literal[
    "fit_abstained",
    "feature_unavailable",
    "unsupported_projection",
    "nonfinite_logit",
    "probability_saturated",
]


@dataclass(frozen=True)
class WeeklyLogisticPrediction:
    """A predeclared validation anchor and, when known, its frozen Friday fact."""

    anchor: WeeklyAnchor
    feature: PriceFix | None
    x: float | None
    probability: float | None
    reason: LogisticIssueReason | None

    @property
    def feature_ref(self) -> str | None:
        return self.feature.ref if self.feature is not None else None


@dataclass(frozen=True)
class WeeklyLogisticIssue:
    """Exactly one training fit and all predeclared in-window validation rows."""

    fit: WeeklyLogisticFitResult
    n_validation: int
    predictions: tuple[WeeklyLogisticPrediction, ...]


def _prediction(
    anchor: WeeklyAnchor,
    feature: PriceFix,
    x: float | None,
    b: float,
    w: float,
) -> WeeklyLogisticPrediction:
    if x is None:
        return WeeklyLogisticPrediction(anchor, feature, None, None, "unsupported_projection")
    z = b + w * x
    if not isfinite(z):
        return WeeklyLogisticPrediction(anchor, feature, x, None, "nonfinite_logit")
    if z < -746.0:
        # Even exp(z) is below half the least positive binary64 value.
        # There is no representable interior probability in this tail.
        return WeeklyLogisticPrediction(anchor, feature, x, None, "probability_saturated")
    if z < -708.0:
        # Some platform libm implementations flush representable subnormal
        # exp results to zero early. Bound a deterministic fallback to the
        # negative normal/subnormal transition and round only on projection.
        # The 400-digit context covers 1 + exp(z) throughout this short range.
        with localcontext(
            Context(
                prec=400,
                rounding=ROUND_HALF_EVEN,
                Emin=-999_999,
                Emax=999_999,
                clamp=0,
                flags=[],
                traps=[DivisionByZero, InvalidOperation, Overflow],
            )
        ):
            q_exact = Decimal.from_float(z).exp()
            probability = float(q_exact / (1 + q_exact))
    else:
        # Compute the small tail first. For large positive z, 1 / (1 + q)
        # would round to 1 prematurely even where the complement is representable.
        q = exp(-abs(z))
        tail = q / (1.0 + q)
        probability = 1.0 - tail if z >= 0.0 else tail
    if not 0.0 < probability < 1.0:
        return WeeklyLogisticPrediction(anchor, feature, x, None, "probability_saturated")
    return WeeklyLogisticPrediction(anchor, feature, x, probability, None)


def issue_development_logistic(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
) -> WeeklyLogisticIssue:
    """Recompute the single fixed S78 fit and issue against frozen Friday features."""
    if (
        type(anchors) is not tuple
        or len(anchors) > MAX_DATASET_ANCHORS
        or any(not isinstance(anchor, WeeklyAnchor) for anchor in anchors)
    ):
        raise ValueError("invalid bounded logistic issue anchors")
    if (
        type(rows) is not tuple
        or len(rows) > MAX_DATASET_ROWS
        or any(not isinstance(row, PriceFix) for row in rows)
    ):
        raise ValueError("invalid bounded logistic issue price rows")
    fit = fit_development_logistic(
        series_id=series_id, target=target, plan=plan, anchors=anchors, rows=rows
    )
    validation = tuple(
        sorted(
            (a for a in anchors if fit.window.fit_at <= a.cutoff < fit.window.validation_end),
            key=lambda a: a.cutoff,
        )
    )
    if len({anchor.friday for anchor in validation}) != len(validation):
        raise ValueError("duplicate validation week")
    # A withheld fit never selects or projects a validation price, even if
    # there is a visible conflict at one of these future anchors.
    if fit.reason is not None:
        return WeeklyLogisticIssue(
            fit,
            len(validation),
            tuple(
                WeeklyLogisticPrediction(anchor, None, None, None, "fit_abstained")
                for anchor in validation
            ),
        )
    fitted, b, w = fit.preprocessing, fit.intercept, fit.coefficient
    if fitted is None or b is None or w is None:
        raise ValueError("invalid successful logistic fit")
    features = {
        candidate.anchor: candidate
        for candidate in _validation_features(series_id, target, fit.window, validation, rows)
    }
    if any(_basis(candidate.feature) != fitted.basis for candidate in features.values()):
        raise ValueError("validation price basis differs from training")
    predictions: list[WeeklyLogisticPrediction] = []
    for anchor in validation:
        candidate = features.get(anchor)
        if candidate is None:
            predictions.append(
                WeeklyLogisticPrediction(anchor, None, None, None, "feature_unavailable")
            )
        else:
            predictions.append(
                _prediction(
                    anchor, candidate.feature, _validation_projection(fitted, candidate), b, w
                )
            )
    return WeeklyLogisticIssue(fit, len(validation), tuple(predictions))

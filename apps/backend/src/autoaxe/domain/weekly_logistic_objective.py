"""Check a fixed synthetic L2 logistic objective at caller-supplied coefficients; never fit."""

from dataclasses import dataclass
from datetime import datetime
from math import exp, fsum, isfinite, log1p, tanh
from typing import Literal

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_inputs import (
    LogisticInputReason,
    WeeklyLogisticInputs,
    WeeklyLogisticTrainRow,
    prepare_development_logistic_inputs,
)
from autoaxe.domain.weekly_research import PriceFix, Target

STATIONARITY_TOLERANCE = 1e-6


@dataclass(frozen=True)
class WeeklyLogisticDiagnostics:
    data_loss: float
    penalty: float
    objective: float
    grad_intercept: float
    grad_coefficient: float
    residual_inf: float
    within_tolerance: bool


@dataclass(frozen=True)
class WeeklyLogisticObjectiveResult:
    series_id: str
    target: Target
    window: BaselineWindow
    holdout_start: datetime
    n_train: int
    intercept: float
    coefficient: float
    diagnostics: WeeklyLogisticDiagnostics | None
    reason: LogisticInputReason | Literal["unsupported_arithmetic"] | None


def _parameter(value: int | float) -> float:
    if type(value) not in (int, float):
        raise ValueError(
            "logistic parameters must be native binary64 or exactly representable integers"
        )
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError("logistic parameter outside binary64 range") from exc
    if not isfinite(number) or (type(value) is int and number != value):
        raise ValueError("logistic parameter is not finite and exactly representable")
    return number


def _diagnostics(
    train: tuple[WeeklyLogisticTrainRow, ...], intercept: float, coefficient: float
) -> WeeklyLogisticDiagnostics | None:
    # C=1: only the slope is penalized; neither likelihood nor penalty is divided by n.
    penalty = (0.5 * coefficient) * coefficient
    if not isfinite(penalty):
        return None
    losses: list[float] = []
    residuals: list[float] = []
    slope_terms = [coefficient]
    for row in train:
        z = intercept + coefficient * row.x
        if not isfinite(z):
            return None
        sign = 1 - 2 * row.y
        q = sign * z
        small = exp(-abs(q))
        losses.append(max(0.0, q) + log1p(small))
        if abs(z) <= 1.0:
            # Near zero, sum the class baseline and the small displacement
            # separately so balanced labels cannot erase a near-tolerance gradient.
            center, shift = 0.5 * sign, 0.5 * tanh(0.5 * z)
            residuals.extend((center, shift))
            slope_terms.extend((row.x * center, row.x * shift))
            continue
        # Keep the tiny part separate when +/-1 terms from saturated, wrong
        # labels cancel. Forming each residual as one float would lose it.
        tail = sign * (small / (1.0 + small))
        if q >= 0.0:
            residuals.extend((float(sign), -tail))
            slope_terms.extend((sign * row.x, -row.x * tail))
        else:
            residuals.append(tail)
            slope_terms.append(row.x * tail)
    try:
        data_loss, gb, gw = fsum(losses), fsum(residuals), fsum(slope_terms)
        objective = fsum((data_loss, penalty))
    except OverflowError:
        return None
    if not all(map(isfinite, (data_loss, gb, gw, objective))):
        return None
    magnitude = max(abs(gb), abs(gw))
    return WeeklyLogisticDiagnostics(
        data_loss, penalty, objective, gb, gw, magnitude, magnitude <= STATIONARITY_TOLERANCE
    )


def _training_inputs(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
) -> WeeklyLogisticInputs:
    """Reuse the exact S50 training-only boundary without offering validation features."""
    if not isinstance(plan, DevelopmentPlan) or len(plan.windows) != 1:
        raise ValueError("logistic objective requires exactly one development window")
    window = plan.windows[0]
    if not isinstance(window, BaselineWindow):
        raise ValueError("invalid logistic objective development window")
    fit = window.fit_at
    inputs = prepare_development_logistic_inputs(
        series_id=series_id,
        target=target,
        plan=plan,
        anchors=tuple(a for a in anchors if a.cutoff < fit),
        rows=tuple(
            r
            for r in rows
            if r.series_id == series_id and r.available_at < fit and r.ingested_at < fit
        ),
    )
    if inputs.n_train > 1024:
        raise ValueError("logistic objective exceeds synthetic training cohort bound")
    return inputs


def check_development_logistic_objective(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
    intercept: int | float,
    coefficient: int | float,
) -> WeeklyLogisticObjectiveResult:
    """Evaluate just the training sum, gradient and fixture tolerance at one supplied point."""
    b, w = _parameter(intercept), _parameter(coefficient)
    inputs = _training_inputs(
        series_id=series_id, target=target, plan=plan, anchors=anchors, rows=rows
    )
    diagnostics = None
    reason: LogisticInputReason | Literal["unsupported_arithmetic"] | None = inputs.reason
    if reason is None:
        diagnostics = _diagnostics(inputs.train, b, w)
        if diagnostics is None:
            reason = "unsupported_arithmetic"
    return WeeklyLogisticObjectiveResult(
        inputs.series_id,
        inputs.target,
        inputs.window,
        inputs.holdout_start,
        inputs.n_train,
        b,
        w,
        diagnostics,
        reason,
    )

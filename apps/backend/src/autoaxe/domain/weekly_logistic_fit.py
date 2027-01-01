"""Bounded one-feature synthetic L2 logistic fit, using only frozen training data.

This is a fixed mathematical development fixture. No estimator selection,
validation predictions, holdout scoring, external data, or execution.
"""

from dataclasses import dataclass
from datetime import datetime
from math import exp, fsum, isfinite, log
from typing import Literal

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_inputs import LogisticInputReason, WeeklyLogisticTrainRow
from autoaxe.domain.weekly_logistic_objective import (
    WeeklyLogisticDiagnostics,
    _diagnostics,
    _training_inputs,
)
from autoaxe.domain.weekly_preprocessing import WeeklyPreprocessing
from autoaxe.domain.weekly_research import PriceFix, Target

MODEL_VERSION = "weekly-logistic-l2-c1-v1"
MAX_FIT_ITERATIONS = 64
MAX_LINE_SEARCH_STEPS = 32
_ARMIJO = 1e-4

LogisticFitReason = LogisticInputReason | Literal["unsupported_arithmetic", "not_converged"]


@dataclass(frozen=True)
class WeeklyLogisticFitResult:
    """The fixed optimizer's stationary result, or an explicit withheld fit."""

    series_id: str
    target: Target
    window: BaselineWindow
    holdout_start: datetime
    n_train: int
    preprocessing: WeeklyPreprocessing | None
    intercept: float | None
    coefficient: float | None
    diagnostics: WeeklyLogisticDiagnostics | None
    iterations: int
    reason: LogisticFitReason | None
    model_version: str = MODEL_VERSION


def _newton_step(
    train: tuple[WeeklyLogisticTrainRow, ...],
    b: float,
    w: float,
    diagnostics: WeeklyLogisticDiagnostics,
) -> tuple[float, float] | None:
    # Stable logistic Hessian weights. The centered Schur complement avoids
    # subtracting two large nearly equal second moments; C=1 adds exactly one
    # to slope curvature and never penalizes the intercept.
    weights: list[float] = []
    for row in train:
        z = b + w * row.x
        if not isfinite(z):
            return None
        tail = exp(-abs(z))
        weights.append(tail / ((1.0 + tail) * (1.0 + tail)))
    try:
        mass = fsum(weights)
        if mass <= 0.0 or not isfinite(mass):
            return None
        center = fsum(h * row.x for h, row in zip(weights, train, strict=True)) / mass
        schur = fsum(
            (1.0, *(h * (row.x - center) ** 2 for h, row in zip(weights, train, strict=True)))
        )
        if not isfinite(schur) or schur < 1.0:
            return None
        step_w = (diagnostics.grad_coefficient - center * diagnostics.grad_intercept) / schur
        step_b = diagnostics.grad_intercept / mass - center * step_w
    except (ArithmeticError, ValueError):
        return None
    return (step_b, step_w) if isfinite(step_b) and isfinite(step_w) else None


def fit_development_logistic(
    *,
    series_id: str,
    target: Target,
    plan: DevelopmentPlan,
    anchors: tuple[WeeklyAnchor, ...],
    rows: tuple[PriceFix, ...],
) -> WeeklyLogisticFitResult:
    """Fit fixed C=1 by damped Newton; disclose only an S50-stationary point."""
    inputs = _training_inputs(
        series_id=series_id, target=target, plan=plan, anchors=anchors, rows=rows
    )

    def withheld(reason: LogisticFitReason, iterations: int = 0) -> WeeklyLogisticFitResult:
        return WeeklyLogisticFitResult(
            inputs.series_id,
            inputs.target,
            inputs.window,
            inputs.holdout_start,
            inputs.n_train,
            None,
            None,
            None,
            None,
            iterations,
            reason,
        )

    if inputs.reason is not None:
        return withheld(inputs.reason)
    train = inputs.train
    positive = sum(row.y for row in train)
    negative = len(train) - positive
    if inputs.preprocessing is None or positive <= 0 or negative <= 0:
        return withheld("unsupported_arithmetic")
    b, w = log(positive / negative), 0.0
    diagnostics = _diagnostics(train, b, w)
    if diagnostics is None:
        return withheld("unsupported_arithmetic")

    # Iterations count accepted Newton updates, not attempted halvings.
    for iterations in range(MAX_FIT_ITERATIONS + 1):
        if diagnostics.within_tolerance:
            return WeeklyLogisticFitResult(
                inputs.series_id,
                inputs.target,
                inputs.window,
                inputs.holdout_start,
                inputs.n_train,
                inputs.preprocessing,
                b,
                w,
                diagnostics,
                iterations,
                None,
            )
        if iterations == MAX_FIT_ITERATIONS:
            return withheld("not_converged", iterations)
        step = _newton_step(train, b, w, diagnostics)
        if step is None:
            return withheld("unsupported_arithmetic", iterations)
        step_b, step_w = step
        try:
            descent = fsum(
                (diagnostics.grad_intercept * step_b, diagnostics.grad_coefficient * step_w)
            )
        except (OverflowError, ValueError):
            return withheld("unsupported_arithmetic", iterations)
        if not isfinite(descent) or descent <= 0.0:
            return withheld("unsupported_arithmetic", iterations)
        step_scale = 1.0
        finite_trial = False
        for _ in range(MAX_LINE_SEARCH_STEPS):
            next_b, next_w = b - step_scale * step_b, w - step_scale * step_w
            if isfinite(next_b) and isfinite(next_w):
                if (next_b, next_w) == (b, w):
                    return withheld("not_converged", iterations)
                trial = _diagnostics(train, next_b, next_w)
                if trial is not None:
                    finite_trial = True
                    # Near the optimum, the objective difference can round to
                    # zero before the gradient reaches tolerance. Accept a
                    # finite stationary point even when Armijo rounds poorly.
                    if trial.within_tolerance or (
                        trial.objective <= diagnostics.objective - _ARMIJO * step_scale * descent
                    ):
                        b, w, diagnostics = next_b, next_w, trial
                        break
            step_scale *= 0.5
        else:
            return withheld(
                "not_converged" if finite_trial else "unsupported_arithmetic", iterations
            )
    # Defensive fallback; the fixed iteration boundary above already returns.
    return withheld("not_converged", MAX_FIT_ITERATIONS)

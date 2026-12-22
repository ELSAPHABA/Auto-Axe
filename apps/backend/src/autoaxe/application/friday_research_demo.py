"""Fixed synthetic Friday fixture shared with the Session 62 worked example."""

from datetime import date, datetime, timedelta
from decimal import Decimal

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_daily_comparison import issue_weekly_daily_comparison
from autoaxe.domain.weekly_daily_issue_artifact import freeze_weekly_daily_issue
from autoaxe.domain.weekly_daily_pooled_score import (
    PinnedWeeklyDailyIssue,
    WeeklyDailyPooledScore,
    score_pooled_weekly_daily_issues,
)
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds


def _session(day: date) -> tuple[datetime, datetime]:
    session = bounds(day, XNYS_VERSION)
    if session is None:
        raise ValueError("fixed research fixture requires a reviewed session")
    return session


def _fix(at: datetime, ref: str, value: int) -> PriceFix:
    return PriceFix("DEMO", ref, 1, at, at, at, Decimal(value), "USD", "raw", "v1", True)


def friday_demo_score() -> WeeklyDailyPooledScore:
    """Score three training weeks and one later validation outcome, with no external inputs."""
    training: list[PriceFix] = []
    anchors: list[WeeklyAnchor] = []
    days = (date(2025, 3, 7), date(2025, 3, 21), date(2025, 4, 4), date(2025, 5, 2))
    for i, friday in enumerate(days):
        anchors.append(WeeklyAnchor(friday, _session(friday)[1]))
        for lag in (7, 4, 3, 2, 1, 0):
            close = _session(friday - timedelta(days=lag))[1]
            training.append(_fix(close, f"week{i}-close{lag}", 100))
        if i < 3:
            opening = _session(friday + timedelta(days=3))[0]
            training.append(_fix(opening, f"week{i}-open", (101, 99, 101)[i]))
    fit = anchors[-1].cutoff
    plan = DevelopmentPlan(
        fit + timedelta(days=10), (BaselineWindow(fit, fit + timedelta(days=1)),)
    )
    issue = issue_weekly_daily_comparison(
        series_id="DEMO", target="MONDAY_GAP", plan=plan, anchors=anchors, rows=training
    )
    artifact = freeze_weekly_daily_issue(issue=issue)
    score_at = _session(days[-1] + timedelta(days=3))[0]
    return score_pooled_weekly_daily_issues(
        issues=(PinnedWeeklyDailyIssue(artifact.payload, artifact.sha256),),
        score_at=score_at,
        rows=(_fix(score_at, "validation-open", 101),),
    )

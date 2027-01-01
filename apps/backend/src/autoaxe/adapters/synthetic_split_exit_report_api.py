"""Owner-authorized registry-only disclosed synthetic split-exit aggregate."""

import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, field_validator, model_validator
from starlette.concurrency import run_in_threadpool

from autoaxe.adapters.contracts import Contract, ErrorEnvelope, Meta
from autoaxe.adapters.friday_research_api import Sid, _owner, _reject_inputs
from autoaxe.domain.synthetic_ledger_realized_report import MAX_COHORT_MEMBERS
from autoaxe.domain.synthetic_split_exit_report import validate_completed_split_exit_report
from autoaxe.domain.weekly_realized_returns import MAX_WEEKS
from autoaxe.infrastructure.synthetic_split_exit_report_registry import (
    read_approved_completed_split_exit_report,
)

router = APIRouter(prefix="/api/v1/dashboard/authorized", tags=["dashboard-authorized"])
_ENV_PREFIX = "AUTOAXE_SYNTHETIC_SPLIT_EXIT_REPORT_"
_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorEnvelope} for code in (400, 401, 403, 404, 503)
}
_STATUSES = (
    "CLOSED",
    "NO_SIGNAL",
    "INDETERMINATE",
    "ENTRY_UNFILLED",
    "OPEN_UNVALUED",
    "PARTIALLY_CLOSED",
)

JobCount = Annotated[int, Field(strict=True, ge=0, le=MAX_COHORT_MEMBERS)]
Flag = Annotated[bool, Field(strict=True)]
DecimalText = Annotated[
    str,
    Field(
        strict=True,
        min_length=1,
        max_length=1024,
        pattern=r"^-?(0|[1-9][0-9]*)(\.[0-9]+)?(e-?(0|[1-9][0-9]*))?$",
    ),
]
UtcMicrosecondText = Annotated[
    str,
    Field(
        strict=True,
        min_length=27,
        max_length=27,
        pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z$",
    ),
]


class SplitExitJobStatusCounts(Contract):
    CLOSED: JobCount
    NO_SIGNAL: JobCount
    INDETERMINATE: JobCount
    ENTRY_UNFILLED: JobCount
    OPEN_UNVALUED: JobCount
    PARTIALLY_CLOSED: JobCount


class SplitExitReportWeek(Contract):
    start_at: UtcMicrosecondText
    end_at: UtcMicrosecondText
    supplied_complete: Flag
    effective_complete: Flag
    activity_status: Literal["ACTIVE", "CONFIRMED_IDLE", "UNKNOWN"]
    trade_count: JobCount | None
    net: DecimalText | None
    opening_balance: DecimalText | None
    ending_balance: DecimalText | None
    return_fraction: DecimalText | None


class SplitExitReportClose(Contract):
    closed_at: UtcMicrosecondText
    net: DecimalText


class SplitExitReportEquity(Contract):
    ending_balance: DecimalText
    max_absolute_drawdown_amount: DecimalText
    max_relative_drawdown_fraction: DecimalText


class SplitExitReportPayoff(Contract):
    win_count: JobCount
    loss_count: JobCount
    zero_count: JobCount
    net: DecimalText
    payoff_ratio: DecimalText | None


class SplitExitReportSharpe(Contract):
    status: Literal[
        "OK", "INCOMPLETE_COVERAGE", "NONPOSITIVE_OPENING", "INSUFFICIENT_WEEKS", "ZERO_VARIANCE"
    ]
    weekly_risk_free: DecimalText
    periods_per_year: Annotated[int, Field(strict=True, ge=1, le=366)]
    weekly_sharpe: DecimalText | None
    annualized_sharpe: DecimalText | None


def _zero(value: str) -> bool:
    return not any(c in "123456789" for c in value.split("e", 1)[0])


def _positive(value: str) -> bool:
    # Source validation already establishes exact canonical decimal values.
    # Determine sign/zero lexically, never round to browser/native floats.
    return not value.startswith("-") and not _zero(value)


class ApprovedSyntheticSplitExitData(Contract):
    format_version: Literal["synthetic-split-exit-job-report-v1"]
    scope: Literal["HYPOTHETICAL_SYNTHETIC_REPLAY"]
    external_order_allowed: Literal[False]
    currency: Literal["USD"]
    coverage_status: Literal["COMPLETE", "INCOMPLETE_COVERAGE"]
    start_at: UtcMicrosecondText
    end_at: UtcMicrosecondText
    opening_balance: DecimalText
    job_count: Annotated[int, Field(strict=True, ge=1, le=MAX_COHORT_MEMBERS)]
    job_status_counts: SplitExitJobStatusCounts
    weeks: Annotated[list[SplitExitReportWeek], Field(min_length=1, max_length=MAX_WEEKS)]
    trade_log: Annotated[list[SplitExitReportClose], Field(max_length=MAX_COHORT_MEMBERS)]
    equity: SplitExitReportEquity | None
    payoff: SplitExitReportPayoff | None
    sharpe: SplitExitReportSharpe

    @field_validator("external_order_allowed", mode="before")
    @classmethod
    def literal_false(cls, value: object) -> object:
        if value is not False:
            raise ValueError("synthetic split-exit report cannot permit external orders")
        return value

    @model_validator(mode="after")
    def consistent_disclosure(self) -> Self:
        # The S90 registry validator replays exact disclosed mathematics.
        # This separate transport guard enforces the public shape, support
        # partitions, chronology and absence of data beyond a coverage gap.
        if (
            sum(self.job_status_counts.model_dump().values()) != self.job_count
            or len(self.trade_log) > self.job_status_counts.CLOSED
            or not _positive(self.opening_balance)
        ):
            raise ValueError("invalid synthetic split-exit job or close partition")
        complete = all(week.effective_complete for week in self.weeks)
        if (
            complete != (self.coverage_status == "COMPLETE")
            or complete != (self.equity is not None)
            or complete != (self.payoff is not None)
            or complete == (self.sharpe.status == "INCOMPLETE_COVERAGE")
            or (self.sharpe.status == "OK") != (self.sharpe.weekly_sharpe is not None)
            or (self.sharpe.status == "OK") != (self.sharpe.annualized_sharpe is not None)
            or (complete and len(self.trade_log) != self.job_status_counts.CLOSED)
            or (
                complete
                and self.job_count
                != self.job_status_counts.CLOSED + self.job_status_counts.NO_SIGNAL
            )
        ):
            raise ValueError("invalid synthetic split-exit coverage or metric support")

        previous_end = self.start_at
        previous_balance: str | None = self.opening_balance
        close_index = 0
        prior_close = self.start_at
        for week in self.weeks:
            if (
                week.start_at != previous_end
                or datetime.fromisoformat(week.end_at) - datetime.fromisoformat(week.start_at)
                != timedelta(days=7)
                or (week.effective_complete and not week.supplied_complete)
            ):
                raise ValueError("invalid synthetic split-exit week coverage")
            close_count = 0
            while (
                close_index < len(self.trade_log)
                and self.trade_log[close_index].closed_at <= week.end_at
            ):
                closed_at = self.trade_log[close_index].closed_at
                datetime.fromisoformat(closed_at)
                if closed_at <= max(prior_close, week.start_at) or not week.effective_complete:
                    raise ValueError("synthetic split-exit hidden or unordered close")
                prior_close = closed_at
                close_index += 1
                close_count += 1
            if not week.effective_complete:
                if week.activity_status != "UNKNOWN" or any(
                    value is not None
                    for value in (
                        week.trade_count,
                        week.net,
                        week.opening_balance,
                        week.ending_balance,
                        week.return_fraction,
                    )
                ):
                    raise ValueError("incomplete week must not disclose realized values")
                previous_balance = None
            else:
                if (
                    week.trade_count != close_count
                    or week.net is None
                    or (close_count == 0 and not _zero(week.net))
                    or week.activity_status != ("ACTIVE" if close_count else "CONFIRMED_IDLE")
                    or week.opening_balance != previous_balance
                    or (week.ending_balance is None) != (previous_balance is None)
                    or (week.return_fraction is not None)
                    != (previous_balance is not None and _positive(previous_balance))
                ):
                    raise ValueError("invalid complete week or balance support")
                previous_balance = week.ending_balance
            previous_end = week.end_at
        if previous_end != self.end_at or close_index != len(self.trade_log):
            raise ValueError("synthetic split-exit report horizon mismatch")
        if self.equity is not None and (
            self.equity.ending_balance != previous_balance
            or any(
                value.startswith("-") and not _zero(value)
                for value in (
                    self.equity.max_absolute_drawdown_amount,
                    self.equity.max_relative_drawdown_fraction,
                )
            )
        ):
            raise ValueError("synthetic split-exit equity disclosure mismatch")
        if self.payoff is not None:
            payoff = self.payoff
            zero = sum(_zero(row.net) for row in self.trade_log)
            wins = sum(_positive(row.net) for row in self.trade_log)
            if (
                (payoff.win_count, payoff.loss_count, payoff.zero_count)
                != (wins, len(self.trade_log) - wins - zero, zero)
                or (payoff.payoff_ratio is not None) != bool(payoff.win_count and payoff.loss_count)
                or (payoff.payoff_ratio is not None and not _positive(payoff.payoff_ratio))
            ):
                raise ValueError("invalid synthetic split-exit payoff support")
        return self


class ApprovedSyntheticSplitExitMeta(Meta):
    report_kind: Literal["approved_registry"] = "approved_registry"

    @field_validator("schema_version", mode="before")
    @classmethod
    def native_schema_version(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("native synthetic report schema version required")
        return value


class ApprovedSyntheticSplitExitResponse(Contract):
    data: ApprovedSyntheticSplitExitData
    meta: ApprovedSyntheticSplitExitMeta


def _project(wire: dict[str, Any]) -> ApprovedSyntheticSplitExitData:
    # The caller is the S90 verifier. Select explicit public fields, never
    # forward owner/job/member IDs, individual schedules, digests or raw facts.
    cohort, artifact = wire["cohort"], wire["artifact"]
    counts = dict.fromkeys(_STATUSES, 0)
    for member in cohort["members"]:
        counts[member["status"]] += 1
    weeks = [
        {
            "start_at": week["start_at"],
            "end_at": week["end_at"],
            "supplied_complete": covered["supplied_complete"],
            "effective_complete": covered["effective_complete"],
            "activity_status": activity["status"],
            **{
                key: week[key]
                for key in (
                    "trade_count",
                    "net",
                    "opening_balance",
                    "ending_balance",
                    "return_fraction",
                )
            },
        }
        for week, covered, activity in zip(
            artifact["weekly_returns"],
            cohort["coverage"],
            artifact["close_activity"]["weeks"],
            strict=True,
        )
    ]
    equity = artifact["equity"]
    payoff = artifact["payoff"]
    fields = {
        "format_version": wire["format_version"],
        "scope": wire["scope"],
        "external_order_allowed": wire["external_order_allowed"],
        "currency": artifact["currency"],
        "coverage_status": artifact["status"],
        "start_at": artifact["start_at"],
        "end_at": artifact["end_at"],
        "opening_balance": artifact["opening_balance"],
        "job_count": len(wire["jobs"]),
        "job_status_counts": counts,
        "weeks": weeks,
        "trade_log": [
            {"closed_at": row["closed_at"], "net": row["net"]} for row in artifact["trade_log"]
        ],
        "equity": None
        if equity is None
        else {
            "ending_balance": equity["points"][-1]["balance"],
            "max_absolute_drawdown_amount": equity["max_absolute_drawdown"]["amount"],
            "max_relative_drawdown_fraction": equity["max_relative_drawdown"]["fraction"],
        },
        "payoff": None
        if payoff is None
        else {
            key: payoff[key]
            for key in ("win_count", "loss_count", "zero_count", "net", "payoff_ratio")
        },
        "sharpe": {
            key: artifact["weekly_sharpe"][key]
            for key in (
                "status",
                "weekly_risk_free",
                "periods_per_year",
                "weekly_sharpe",
                "annualized_sharpe",
            )
        },
    }
    return ApprovedSyntheticSplitExitData.model_validate(fields, strict=True)


def _selected_report(owner: str) -> ApprovedSyntheticSplitExitData:
    root = os.getenv(_ENV_PREFIX + "REGISTRY_ROOT")
    selected = os.getenv(_ENV_PREFIX + "REPORT_ID")
    report_pin = os.getenv(_ENV_PREFIX + "REPORT_SHA256")
    approval_pin = os.getenv(_ENV_PREFIX + "APPROVAL_SHA256")
    if all(value is None for value in (root, selected, report_pin, approval_pin)):
        raise HTTPException(404, "no approved synthetic split-exit report configured")
    if (
        not root
        or not selected
        or not report_pin
        or not approval_pin
        or not Path(root).is_absolute()
    ):
        raise ValueError("incomplete local split-exit registry selection")
    body = read_approved_completed_split_exit_report(
        registry_root=Path(root),
        owner_subject_ref=owner,
        report_id=selected,
        report_sha256=report_pin,
        approval_sha256=approval_pin,
    )
    return _project(validate_completed_split_exit_report(body, report_pin, owner=owner))


@router.get(
    "/synthetic-split-exit-report/approved",
    operation_id="getAuthorizedApprovedSyntheticSplitExitReport",
    response_model=ApprovedSyntheticSplitExitResponse,
    responses=_ERRORS,
)
async def approved_synthetic_split_exit_report(
    request: Request, sid: Sid = None
) -> ApprovedSyntheticSplitExitResponse:
    """Owner-only realized synthetic results from the immutable approved local registry."""
    owner = await run_in_threadpool(_owner, request, sid, require_workflow_scope=True)
    await _reject_inputs(request)
    try:
        data = await run_in_threadpool(_selected_report, owner)
    except (OSError, ValueError, ArithmeticError, RecursionError):
        raise HTTPException(503, "approved synthetic split-exit report unavailable") from None
    return ApprovedSyntheticSplitExitResponse(
        data=data, meta=ApprovedSyntheticSplitExitMeta(request_id=request.state.request_id)
    )

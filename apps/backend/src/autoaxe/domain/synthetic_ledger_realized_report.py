"""Offline realized analytics from a bounded cohort of recomputed ledger fixtures.

Coverage remains an independent fixture assertion. Unresolved hypothetical
positions only weaken it; no balances are reconstructed across missing weeks.
A pinned checksum identifies bytes, not an actual account or source authority.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from itertools import pairwise

from autoaxe.domain.calendars import EventRevision
from autoaxe.domain.realized_equity import RealizedTrade
from autoaxe.domain.synthetic_condition_ledger import FORMAT_VERSION as ONE_SHOT_FORMAT
from autoaxe.domain.synthetic_condition_ledger import (
    SCOPE,
    SyntheticConditionLedger,
    build_synthetic_condition_ledger,
)
from autoaxe.domain.synthetic_realized_artifact import (
    SyntheticRealizedArtifact,
    build_synthetic_realized_artifact,
)
from autoaxe.domain.synthetic_split_exit_ledger import FORMAT_VERSION as SPLIT_EXIT_FORMAT
from autoaxe.domain.synthetic_split_exit_ledger import (
    SyntheticSplitExitLedger,
    build_synthetic_split_exit_ledger,
)
from autoaxe.domain.types import utc_datetime, utc_string
from autoaxe.domain.weekly_realized_returns import MAX_WEEKS, WeekCoverage
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.domain.workflow_replay import MAX_REPLAY_ROWS

FORMAT_VERSION = "synthetic-ledger-realized-report-v1"
MAX_COHORT_MEMBERS = 32
MAX_COHORT_ROWS = 8192
_UNRESOLVED = frozenset({"INDETERMINATE", "ENTRY_UNFILLED", "OPEN_UNVALUED", "PARTIALLY_CLOSED"})


@dataclass(frozen=True)
class LedgerCohortMember:
    """Predeclared schedule, raw synthetic tapes and independently retained full pin."""

    schedule: tuple[datetime, ...]
    signals: tuple[EventRevision, ...]
    prices: tuple[PriceFix, ...]
    trusted_sha256: str


@dataclass(frozen=True)
class SyntheticLedgerRealizedReport:
    """A cohort identity envelope and its actual S26 disclosed analytics artifact."""

    canonical_json: bytes
    sha256: str
    artifact: SyntheticRealizedArtifact


def _time(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("cohort timestamps must be timezone-aware datetimes")
    try:
        return utc_datetime(value)
    except OverflowError as exc:
        raise ValueError("cohort timestamp outside UTC datetime range") from exc


def _coverage(start: datetime, coverage: tuple[WeekCoverage, ...]) -> tuple[WeekCoverage, ...]:
    if type(coverage) is not tuple or not 1 <= len(coverage) <= MAX_WEEKS:
        raise ValueError(f"cohort coverage requires a tuple of 1 to {MAX_WEEKS} weeks")
    result: list[WeekCoverage] = []
    left = start
    for row in coverage:
        if not isinstance(row, WeekCoverage) or type(row.complete) is not bool:
            raise ValueError("each cohort week requires explicit coverage")
        end = _time(row.end_at)
        if end - left != timedelta(days=7):
            raise ValueError("cohort coverage must be contiguous seven-day UTC intervals")
        result.append(WeekCoverage(end, row.complete))
        left = end
    return tuple(result)


def _members(
    members: tuple[LedgerCohortMember, ...], start: datetime, end: datetime
) -> tuple[tuple[datetime, ...], ...]:
    """Preflight every member and the aggregate bound before running any replay."""
    if type(members) is not tuple or not 1 <= len(members) <= MAX_COHORT_MEMBERS:
        raise ValueError(f"cohort requires a tuple of 1 to {MAX_COHORT_MEMBERS} members")
    schedules: list[tuple[datetime, ...]] = []
    previous = start
    row_count = 0
    for member in members:
        if (
            type(member) is not LedgerCohortMember
            or type(member.trusted_sha256) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", member.trusted_sha256)
        ):
            raise ValueError("cohort member requires an independent lowercase SHA-256 pin")
        if type(member.schedule) is not tuple or len(member.schedule) not in (3, 4):
            raise ValueError("cohort member must declare exactly three or four cuts")
        cuts = tuple(_time(cut) for cut in member.schedule)
        if (
            cuts[0] <= previous
            or cuts[-1] > end
            or any(left >= right for left, right in pairwise(cuts))
        ):
            raise ValueError("cohort schedules must be ordered, disjoint and inside coverage")
        previous = cuts[-1]
        if (
            type(member.signals) is not tuple
            or type(member.prices) is not tuple
            or len(member.signals) > MAX_REPLAY_ROWS
            or len(member.prices) > MAX_REPLAY_ROWS
        ):
            raise ValueError("cohort member exceeds bounded fixture tape")
        row_count += len(member.signals) + len(member.prices)
        if row_count > MAX_COHORT_ROWS:
            raise ValueError("cohort exceeds aggregate fixture row cap")
        schedules.append(cuts)
    return tuple(schedules)


def _verified(
    member: LedgerCohortMember, cuts: tuple[datetime, ...]
) -> tuple[str, str, RealizedTrade | None]:
    # Only freshly generated bounded JSON from the two fixed builders is read.
    # Never trust a caller's receipt body, net, checkpoint state, or fill list.
    receipt: SyntheticConditionLedger | SyntheticSplitExitLedger
    if len(cuts) == 3:
        version = ONE_SHOT_FORMAT
        receipt = build_synthetic_condition_ledger(
            schedule=cuts, signals=member.signals, prices=member.prices
        )
    else:
        version = SPLIT_EXIT_FORMAT
        receipt = build_synthetic_split_exit_ledger(
            schedule=cuts, signals=member.signals, prices=member.prices
        )
    if (
        receipt.sha256 != member.trusted_sha256
        or receipt.completed_cuts != len(cuts)
        or receipt.checkpoint.cutoffs != cuts
    ):
        raise ValueError("recomputed full ledger differs from pinned cohort member")
    body = json.loads(receipt.canonical_json)
    status, cost = body["status"], body["cost"]
    if body["format_version"] != version:
        raise ValueError("unexpected recomputed ledger version")
    trade = None
    if status == "CLOSED":
        if not isinstance(cost, dict) or type(cost.get("net")) is not str:
            raise ValueError("closed ledger requires exact net")
        try:
            # A valid derived S18/S19 value may be wider than the individual
            # decimal_string input bound. S20 supplies its own exact limit.
            net = Decimal(cost["net"])
        except InvalidOperation as exc:
            raise ValueError("closed ledger has invalid net") from exc
        trade = RealizedTrade(cuts[-1], "USD", net)
    elif (
        not isinstance(status, str)
        or (status != "NO_SIGNAL" and status not in _UNRESOLVED)
        or cost is not None
    ):
        raise ValueError("unsupported terminal ledger status or cost")
    return version, status, trade


def build_synthetic_ledger_realized_report(
    *,
    members: tuple[LedgerCohortMember, ...],
    start_at: datetime,
    opening_balance: Decimal,
    coverage: tuple[WeekCoverage, ...],
    weekly_risk_free: Decimal,
    periods_per_year: int,
) -> SyntheticLedgerRealizedReport:
    """Reproduce each pinned ledger and delegate disclosed analytics to S26/S25."""
    start = _time(start_at)
    weeks = _coverage(start, coverage)
    schedules = _members(members, start, weeks[-1].end_at)
    effective = [row.complete for row in weeks]
    records: list[dict[str, object]] = []
    trades: list[RealizedTrade] = []
    for member, cuts in zip(members, schedules, strict=True):
        version, status, trade = _verified(member, cuts)
        incomplete_week_ends: list[str] = []
        if status in _UNRESOLVED:
            left = start
            for i, week in enumerate(weeks):
                # Scheduled interval is closed at both ends. Reporting weeks
                # are left-exclusive / right-inclusive, including the cutoff.
                if cuts[0] <= week.end_at and cuts[-1] > left:
                    effective[i] = False
                    incomplete_week_ends.append(utc_string(week.end_at))
                left = week.end_at
        if trade is not None:
            trades.append(trade)
        records.append(
            {
                "format_version": version,
                "schedule": [utc_string(cut) for cut in cuts],
                "sha256": member.trusted_sha256,
                "status": status,
                "incomplete_week_ends": incomplete_week_ends,
            }
        )
    artifact = build_synthetic_realized_artifact(
        start_at=start,
        opening_balance=opening_balance,
        currency="USD",
        coverage=tuple(
            WeekCoverage(row.end_at, complete)
            for row, complete in zip(weeks, effective, strict=True)
        ),
        trades=tuple(trades),
        weekly_risk_free=weekly_risk_free,
        periods_per_year=periods_per_year,
    )
    body = json.dumps(
        {
            "format_version": FORMAT_VERSION,
            "scope": SCOPE,
            "external_order_allowed": False,
            "currency": "USD",
            "start_at": utc_string(start),
            "coverage": [
                {
                    "end_at": utc_string(row.end_at),
                    "supplied_complete": row.complete,
                    "effective_complete": complete,
                }
                for row, complete in zip(weeks, effective, strict=True)
            ],
            "members": records,
            "artifact_sha256": artifact.sha256,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return SyntheticLedgerRealizedReport(body, sha256(body).hexdigest(), artifact)

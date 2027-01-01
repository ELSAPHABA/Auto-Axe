"""Canonical disclosed report from completed fixed synthetic split-exit jobs.

The externally pinned envelope binds job identities and both existing S76/S26
artifacts. Local validation checks the disclosed arithmetic and coverage, not
the historical database, source authenticity, or an authenticated approval.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from itertools import pairwise
from uuid import UUID

from autoaxe.domain.realized_equity import RealizedTrade
from autoaxe.domain.synthetic_bar_admission import _utc
from autoaxe.domain.synthetic_condition_ledger import SCOPE
from autoaxe.domain.synthetic_ledger_realized_report import (
    FORMAT_VERSION as COHORT_FORMAT,
)
from autoaxe.domain.synthetic_ledger_realized_report import (
    MAX_COHORT_MEMBERS,
    SyntheticLedgerRealizedReport,
    _coverage,
)
from autoaxe.domain.synthetic_realized_artifact import build_synthetic_realized_artifact
from autoaxe.domain.synthetic_replay_report import (
    _canonical,
    _count,
    _decode_canonical,
    _fields,
    _pin,
)
from autoaxe.domain.synthetic_split_exit_ledger import FORMAT_VERSION as LEDGER_FORMAT
from autoaxe.domain.types import utc_string
from autoaxe.domain.weekly_realized_returns import MAX_WEEKS, WeekCoverage

FORMAT = "synthetic-split-exit-job-report-v1"
MAX_REPORT_BYTES = 4 * 1024 * 1024
_UNRESOLVED = frozenset({"INDETERMINATE", "ENTRY_UNFILLED", "OPEN_UNVALUED", "PARTIALLY_CLOSED"})


@dataclass(frozen=True)
class SplitExitJobRef:
    job_id: str
    request_sha256: str
    ledger_sha256: str


@dataclass(frozen=True)
class CompletedSplitExitReport:
    canonical_json: bytes
    sha256: str
    cohort: SyntheticLedgerRealizedReport


def _owner_sha256(owner: str) -> str:
    if type(owner) is not str or not 1 <= len(owner) <= 128 or not owner.strip() or "\x00" in owner:
        raise ValueError("invalid split-exit report owner")
    return sha256(owner.encode("utf-8")).hexdigest()


def _uuid(value: object) -> str:
    if type(value) is not str or str(UUID(value)) != value:
        raise ValueError("invalid split-exit report job ID")
    return value


def _refs(jobs: tuple[SplitExitJobRef, ...]) -> tuple[SplitExitJobRef, ...]:
    if type(jobs) is not tuple or not 1 <= len(jobs) <= MAX_COHORT_MEMBERS:
        raise ValueError("invalid bounded split-exit report job refs")
    seen: set[str] = set()
    for ref in jobs:
        if type(ref) is not SplitExitJobRef:
            raise ValueError("split-exit report requires exact job refs")
        job_id = _uuid(ref.job_id)
        _pin(ref.request_sha256)
        _pin(ref.ledger_sha256)
        if job_id in seen:
            raise ValueError("duplicate split-exit report job")
        seen.add(job_id)
    return jobs


def _items(value: object, low: int, high: int) -> list[object]:
    if type(value) is not list or not low <= len(value) <= high:
        raise ValueError("invalid bounded split-exit report list")
    return value


def _time(value: object, *, cohort: bool = False) -> datetime:
    if type(value) is not str or len(value) > 64:
        raise ValueError("invalid split-exit report timestamp text")
    stamp = _utc(datetime.fromisoformat(value))
    if cohort and utc_string(stamp) != value:
        raise ValueError("noncanonical split-exit cohort timestamp")
    return stamp


def _decimal(value: object) -> Decimal:
    if type(value) is not str or not 1 <= len(value) <= 1024:
        raise ValueError("invalid split-exit disclosed decimal")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("invalid split-exit disclosed decimal") from exc
    if not result.is_finite():
        raise ValueError("nonfinite split-exit disclosed decimal")
    return result


def _bool(value: object) -> bool:
    if type(value) is not bool:
        raise ValueError("explicit split-exit coverage required")
    return value


def validate_completed_split_exit_report(
    body: bytes, report_sha256: str, *, owner: str
) -> dict[str, object]:
    """Validate exact canonical envelope and reproduce only disclosed S26 evidence.

    The external pin is the whole envelope. The nested pins must bind the exact
    canonical S76/S26 bytes. Original job facts are verified by the DB export,
    not by this local detached check; no missing-week net can be reconstructed.
    """
    expected_owner = _owner_sha256(owner)
    pin = _pin(report_sha256)
    if (
        type(body) is not bytes
        or not 1 <= len(body) <= MAX_REPORT_BYTES
        or sha256(body).hexdigest() != pin
    ):
        raise ValueError("invalid split-exit report bytes or external pin")
    wire = _fields(
        _decode_canonical(body, MAX_REPORT_BYTES),
        "format_version scope external_order_allowed owner_sha256 jobs cohort_sha256 cohort "
        "artifact_sha256 artifact",
    )
    if (
        wire["format_version"] != FORMAT
        or wire["scope"] != SCOPE
        or wire["external_order_allowed"] is not False
        or wire["owner_sha256"] != expected_owner
    ):
        raise ValueError("invalid split-exit report scope or owner")
    job_refs = []
    for value in _items(wire["jobs"], 1, MAX_COHORT_MEMBERS):
        item = _fields(value, "job_id request_sha256 ledger_sha256")
        job_refs.append(
            SplitExitJobRef(
                _uuid(item["job_id"]), _pin(item["request_sha256"]), _pin(item["ledger_sha256"])
            )
        )
    refs = _refs(tuple(job_refs))
    cohort = _fields(
        wire["cohort"],
        "format_version scope external_order_allowed currency start_at coverage "
        "members artifact_sha256",
    )
    cohort_bytes = _canonical(cohort)
    artifact = _fields(
        wire["artifact"],
        "format_version currency start_at end_at opening_balance status gaps trade_log "
        "weekly_returns weekly_sharpe close_activity equity payoff",
    )
    artifact_bytes = _canonical(artifact)
    artifact_sha = _pin(wire["artifact_sha256"])
    if (
        _pin(wire["cohort_sha256"]) != sha256(cohort_bytes).hexdigest()
        or artifact_sha != sha256(artifact_bytes).hexdigest()
        or cohort["artifact_sha256"] != artifact_sha
        or cohort["format_version"] != COHORT_FORMAT
        or cohort["scope"] != SCOPE
        or cohort["external_order_allowed"] is not False
        or cohort["currency"] != "USD"
    ):
        raise ValueError("invalid split-exit nested identity or scope")
    start = _time(cohort["start_at"], cohort=True)
    supplied = []
    effective_claim = []
    for value in _items(cohort["coverage"], 1, MAX_WEEKS):
        item = _fields(value, "end_at supplied_complete effective_complete")
        supplied.append(
            WeekCoverage(_time(item["end_at"], cohort=True), _bool(item["supplied_complete"]))
        )
        effective_claim.append(_bool(item["effective_complete"]))
    weeks = _coverage(start, tuple(supplied))
    effective = [week.complete for week in weeks]
    prior = start
    closed: list[datetime] = []
    for ref, value in zip(refs, _items(cohort["members"], len(refs), len(refs)), strict=True):
        item = _fields(value, "format_version schedule sha256 status incomplete_week_ends")
        cuts = tuple(_time(cut, cohort=True) for cut in _items(item["schedule"], 4, 4))
        status = item["status"]
        if (
            item["format_version"] != LEDGER_FORMAT
            or item["sha256"] != ref.ledger_sha256
            or type(status) is not str
            or status not in _UNRESOLVED | {"CLOSED", "NO_SIGNAL"}
            or cuts[0] <= prior
            or cuts[-1] > weeks[-1].end_at
            or any(left >= right for left, right in pairwise(cuts))
        ):
            raise ValueError("invalid split-exit cohort member or schedule")
        prior = cuts[-1]
        masked = []
        if status in _UNRESOLVED:
            left = start
            for i, week in enumerate(weeks):
                if cuts[0] <= week.end_at and cuts[-1] > left:
                    effective[i] = False
                    masked.append(utc_string(week.end_at))
                left = week.end_at
        elif status == "CLOSED":
            closed.append(cuts[-1])
        if item["incomplete_week_ends"] != masked:
            raise ValueError("invalid split-exit cohort member coverage")
    if effective != effective_claim:
        raise ValueError("split-exit effective coverage differs")
    allowed_closes = []
    for close in closed:
        index = next(i for i, week in enumerate(weeks) if close <= week.end_at)
        if effective[index]:
            allowed_closes.append(close)
    # The only disclosed net values admitted for the detached S26
    # reconstruction are the actual published complete-week trade rows.
    trades = []
    for value in _items(artifact["trade_log"], len(allowed_closes), len(allowed_closes)):
        item = _fields(value, "closed_at net")
        trades.append(RealizedTrade(_time(item["closed_at"]), "USD", _decimal(item["net"])))
    if [trade.closed_at for trade in trades] != allowed_closes:
        raise ValueError("split-exit artifact disclosed a hidden or mismatched close")
    sharpe = _fields(
        artifact["weekly_sharpe"],
        "week_count weekly_risk_free periods_per_year status mean_excess_return sample_variance "
        "weekly_sharpe annualized_sharpe",
    )
    rebuilt = build_synthetic_realized_artifact(
        start_at=start,
        opening_balance=_decimal(artifact["opening_balance"]),
        currency="USD",
        coverage=tuple(
            WeekCoverage(week.end_at, ok) for week, ok in zip(weeks, effective, strict=True)
        ),
        trades=tuple(trades),
        weekly_risk_free=_decimal(sharpe["weekly_risk_free"]),
        periods_per_year=_count(sharpe["periods_per_year"], 1, 366),
    )
    if rebuilt.canonical_json != artifact_bytes or rebuilt.sha256 != artifact_sha:
        raise ValueError("invalid split-exit disclosed realized artifact")
    return wire

"""Offline one-shot condition-to-fill ledger for one predeclared synthetic strategy.

The first of three predeclared cuts decides eligibility; later signals never change
that decision. Exact eligible fixture midpoints at cuts two and three determine
hypothetical fills only. No order interface, account, file, network or database.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    Inexact,
    InvalidOperation,
    Overflow,
    localcontext,
)
from hashlib import sha256
from itertools import pairwise
from typing import Literal

from autoaxe.domain.calendars import EventRevision
from autoaxe.domain.replay_job_request import (
    ReplayJobRequest,
    decode_replay_job_request,
    encode_replay_job_request,
)
from autoaxe.domain.round_trip_cost import RoundTripCost, SyntheticFill, account_round_trip
from autoaxe.domain.split_exit_cost import SplitExitCost
from autoaxe.domain.types import decimal_string, utc_datetime, utc_string
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Graph, Truth
from autoaxe.domain.workflow_replay import (
    MAX_REPLAY_ROWS,
    WorkflowReplayCheckpoint,
    WorkflowReplayFrame,
    replay_workflow_conditions,
    resume_workflow_replay_conditions,
)

FORMAT_VERSION = "synthetic-one-shot-ledger-v1"
SCOPE = "HYPOTHETICAL_SYNTHETIC_REPLAY"
_SIGNAL, _SOURCE, _EVENT = "fixture-signal", "fixture-designated", "fixture-release"
_MIDPOINT = "fixture-midpoint"
_QTY, _HALF_SPREAD, _SLIPPAGE, _FEE = map(Decimal, ("1", "0.02", "0.01", "0.01"))
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


@dataclass(frozen=True)
class SyntheticConditionLedger:
    """Canonical facts through the prefix, plus the actual S17 evaluator receipt."""

    completed_cuts: int
    canonical_json: str
    sha256: str
    checkpoint: WorkflowReplayCheckpoint


def _strategy() -> Graph:
    return Graph.model_validate(
        {
            "workflow_id": "synthetic-one-shot-v1",
            "workflow_version": 1,
            "name": "Synthetic one-shot condition",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                {
                    "node_id": "signal",
                    "node_type": "indicator",
                    "config": {
                        "series_id": _SIGNAL,
                        "unit": "index",
                        "operator": "GTE",
                        "threshold": "10",
                        "freshness_seconds": 60,
                        "trigger": "level",
                    },
                },
                {"node_id": "out", "node_type": "condition_result", "config": {}},
            ],
            "edges": [
                {
                    "edge_id": "signal-out",
                    "source_node_id": "signal",
                    "source_port": "result",
                    "target_node_id": "out",
                    "target_port": "condition",
                }
            ],
        }
    )


def _request(
    schedule: tuple[datetime, ...],
    signals: tuple[EventRevision, ...],
    prices: tuple[PriceFix, ...],
    through: int,
    *,
    expected_cuts: Literal[3, 4] = 3,
) -> tuple[tuple[datetime, ...], ReplayJobRequest]:
    label = "three" if expected_cuts == 3 else "four"
    if (
        type(schedule) is not tuple
        or len(schedule) != expected_cuts
        or any(not isinstance(t, datetime) for t in schedule)
    ):
        raise ValueError(f"declare exactly {label} fixture cuts")
    cuts = tuple(utc_datetime(t) for t in schedule)
    if (
        any(left >= right for left, right in pairwise(cuts))
        or type(through) is not int
        or not 1 <= through <= expected_cuts
    ):
        raise ValueError(f"invalid {label}-cut schedule or prefix")
    if (
        type(signals) is not tuple
        or len(signals) > MAX_REPLAY_ROWS
        or any(not isinstance(r, EventRevision) for r in signals)
    ):
        raise ValueError("invalid bounded signal tape")
    if (
        type(prices) is not tuple
        or len(prices) > MAX_REPLAY_ROWS
        or any(not isinstance(r, PriceFix) for r in prices)
    ):
        raise ValueError("invalid bounded midpoint tape")
    # Do not pass future signal payloads to the codec: only facts knowable
    # by this prefix may affect its receipt. Its full schedule *is* predeclared.
    horizon = cuts[through - 1]
    rows = tuple(
        r
        for r in signals
        if (r.source_id, r.event_key) == (_SOURCE, _EVENT)
        and utc_datetime(r.available_at) <= horizon
        and (r.released_at is None or utc_datetime(r.released_at) <= horizon)
    )
    body = encode_replay_job_request(
        _strategy(),
        series_id=_SIGNAL,
        source_id=_SOURCE,
        event_key=_EVENT,
        rows=rows,
        cutoffs=cuts[:through],
    )
    return cuts, decode_replay_job_request(body, sha256(body).hexdigest())


def _frames(request: ReplayJobRequest) -> tuple[WorkflowReplayFrame, ...]:
    return replay_workflow_conditions(
        request.graph,
        series_id=request.series_id,
        source_id=request.source_id,
        event_key=request.event_key,
        rows=request.rows,
        cutoffs=request.cutoffs,
    )


def _leg(
    side: Literal["BUY", "SELL"],
    cut: datetime,
    prices: tuple[PriceFix, ...],
    *,
    quantity: Decimal = _QTY,
) -> tuple[SyntheticFill | None, dict[str, object] | None, str | None]:
    if not in_regular_session(cut, XNYS_VERSION):
        return None, None, "outside_regular_session"
    visible: dict[int, PriceFix] = {}
    for row in prices:
        if (
            row.series_id != _MIDPOINT
            or row.event_at != cut
            or max(row.available_at, row.ingested_at) > cut
        ):
            continue
        if (
            type(row.revision) is not int
            or not 1 <= row.revision <= 9_007_199_254_740_991
            or type(row.final) is not bool
        ):
            raise ValueError("invalid visible midpoint revision or final flag")
        if type(row.price) is not Decimal or not row.price.is_finite() or row.price <= 0:
            raise ValueError("invalid visible midpoint price")
        decimal_string(row.price)
        if any(
            type(s) is not str or not _ID.fullmatch(s)
            for s in (row.ref, row.currency, row.adjustment, row.generation)
        ):
            raise ValueError("invalid visible midpoint identity")
        prior = visible.get(row.revision)
        if prior is not None and row != prior:
            raise ValueError("conflicting visible midpoint revisions")
        visible[row.revision] = row
    if not visible:
        return None, None, "no_exact_visible_midpoint"
    fix = visible[max(visible)]
    evidence: dict[str, object] = {
        "side": side,
        "ref": fix.ref,
        "revision": fix.revision,
        "reference_at": utc_string(cut),
        "available_at": utc_string(fix.available_at),
        "ingested_at": utc_string(fix.ingested_at),
        "reference_price": decimal_string(fix.price),
        "final": fix.final,
        "currency": fix.currency,
        "adjustment": fix.adjustment,
        "generation": fix.generation,
    }
    if not fix.final:
        return None, evidence, "not_final"
    if (fix.currency, fix.adjustment, fix.generation) != ("USD", "raw", "fixture-v1"):
        return None, evidence, "price_basis_mismatch"
    # An observed eligible midpoint can still lack a representable S18 leg.
    # Compute and normalize exactly, independent of global precision and input
    # trailing zeros; never round a hypothetical price to make it fit.
    with localcontext(
        Context(prec=1024, rounding=ROUND_HALF_EVEN, traps=[Inexact, InvalidOperation, Overflow])
    ) as ctx:
        adverse = _HALF_SPREAD + _SLIPPAGE
        if fix.price <= adverse:
            return None, evidence, "unsupported_two_sided_midpoint"
        executed = (fix.price + adverse if side == "BUY" else fix.price - adverse).normalize(ctx)
    try:
        decimal_string(executed)
    except ValueError:
        return None, evidence, "unsupported_fill_precision"
    fill = SyntheticFill(
        _MIDPOINT, "USD", side, cut, cut, quantity, fix.price, executed, _HALF_SPREAD, _FEE
    )
    return fill, evidence, None


def _derived_amount(value: Decimal) -> str:
    # S18 returns exact bounded amounts; subtracting two individually valid
    # prices at different scales may exceed the 128-character *input* limit.
    if value.is_zero():
        return "0"
    fixed = format(value, "f")
    return fixed.rstrip("0").rstrip(".") if "." in fixed else fixed


def _amounts(cost: RoundTripCost | SplitExitCost) -> dict[str, str]:
    return {
        name: _derived_amount(getattr(cost, name))
        for name in (
            "reference_gross",
            "execution_gross",
            "fee_cost",
            "spread_cost",
            "slippage_cost",
            "total_cost",
            "net",
        )
    }


def _ledger(
    schedule: tuple[datetime, ...],
    frames: tuple[WorkflowReplayFrame, ...],
    prices: tuple[PriceFix, ...],
    checkpoint: WorkflowReplayCheckpoint,
) -> SyntheticConditionLedger:
    through = len(frames)
    truth = frames[0].result.nodes["out"].effective
    status = "NO_SIGNAL" if truth is Truth.FALSE else "INDETERMINATE"
    fills: list[dict[str, object]] = []
    observations: list[dict[str, object]] = []
    completed: list[SyntheticFill] = []
    reason: str | None = None
    if truth is Truth.TRUE:
        status = "WAIT_ENTRY"
        sides: tuple[Literal["BUY", "SELL"], ...] = ("BUY", "SELL")
        for i, side in enumerate(sides[: through - 1], start=1):
            fill, evidence, reason = _leg(side, frames[i].cutoff, prices)
            if evidence is not None:
                observations.append(evidence)
            if fill is None:
                status = "ENTRY_UNFILLED" if side == "BUY" else "OPEN_UNVALUED"
                break  # A missing exact entry is never retried at the exit cut.
            assert evidence is not None
            completed.append(fill)
            fills.append(
                {
                    "side": side,
                    "ref": evidence["ref"],
                    "revision": evidence["revision"],
                    "reference_at": utc_string(fill.reference_at),
                    "filled_at": utc_string(fill.filled_at),
                    "reference_price": decimal_string(fill.reference_price),
                    "execution_price": decimal_string(fill.execution_price),
                    "quantity": decimal_string(_QTY),
                    "half_spread": decimal_string(fill.half_spread),
                    "fee": decimal_string(fill.fee),
                }
            )
            status = "WAIT_EXIT" if side == "BUY" else "CLOSED"
    cost = _amounts(account_round_trip(completed[0], completed[1])) if len(completed) == 2 else None
    body = json.dumps(
        {
            "format_version": FORMAT_VERSION,
            "scope": SCOPE,
            "external_order_allowed": False,
            "policy": {
                "signal_series": _SIGNAL,
                "source": _SOURCE,
                "event_key": _EVENT,
                "midpoint_series": _MIDPOINT,
                "currency": "USD",
                "adjustment": "raw",
                "generation": "fixture-v1",
                "quantity": decimal_string(_QTY),
                "half_spread": decimal_string(_HALF_SPREAD),
                "adverse_slippage": decimal_string(_SLIPPAGE),
                "fee_per_leg": decimal_string(_FEE),
                "calendar": XNYS_VERSION,
            },
            "schedule": [utc_string(c) for c in schedule],
            "completed_cuts": through,
            "checkpoint_sha256": checkpoint.sha256,
            "decision_truth": truth.value,
            "status": status,
            "reason": reason,
            "selected_midpoints": observations,
            "fills": fills,
            "cost": cost,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return SyntheticConditionLedger(through, body, sha256(body.encode()).hexdigest(), checkpoint)


def build_synthetic_condition_ledger(
    *,
    schedule: tuple[datetime, ...],
    signals: tuple[EventRevision, ...],
    prices: tuple[PriceFix, ...],
    through: int = 3,
) -> SyntheticConditionLedger:
    """Evaluate from scratch; an incomplete horizon never realizes hypothetical P&L."""
    cuts, request = _request(schedule, signals, prices, through)
    return _ledger(cuts, _frames(request), prices, request.checkpoint(through))


def resume_synthetic_condition_ledger(
    prefix: SyntheticConditionLedger,
    *,
    trusted_sha256: str,
    schedule: tuple[datetime, ...],
    signals: tuple[EventRevision, ...],
    prices: tuple[PriceFix, ...],
    through: int = 3,
) -> SyntheticConditionLedger:
    """Rebuild ledger facts and S17 prefix; never deserialize supplied state or fills."""
    if (
        not isinstance(prefix, SyntheticConditionLedger)
        or type(trusted_sha256) is not str
        or not re.fullmatch(r"[0-9a-f]{64}", trusted_sha256)
        or prefix.sha256 != trusted_sha256
    ):
        raise ValueError("invalid synthetic ledger prefix pin")
    n = prefix.completed_cuts
    if type(n) is not int or type(through) is not int or not 1 <= n < through <= 3:
        raise ValueError("resume requires a nonempty verified prefix and suffix")
    cuts, before = _request(schedule, signals, prices, n)
    prior = _frames(before)
    rebuilt = _ledger(cuts, prior, prices, before.checkpoint(n))
    if rebuilt != prefix:
        raise ValueError("synthetic ledger prefix differs from pinned facts")
    _, request = _request(schedule, signals, prices, through)
    suffix = resume_workflow_replay_conditions(
        request.graph,
        rebuilt.checkpoint,
        trusted_sha256=rebuilt.checkpoint.sha256,
        series_id=request.series_id,
        source_id=request.source_id,
        event_key=request.event_key,
        rows=request.rows,
        cutoffs=request.cutoffs[n:],
    )
    return _ledger(cuts, prior + suffix, prices, request.checkpoint(through))

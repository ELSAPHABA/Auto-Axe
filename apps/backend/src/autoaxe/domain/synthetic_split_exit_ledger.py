"""Four-cut hypothetical two-unit ledger with two independent fixed exits.

Reuse S73's pinned condition replay and exact midpoint admission. No orders,
account, external data, or runtime integration: each slot is a fixture fact.
An unfilled slot is never retried, enlarged, or moved to a later cut.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from typing import Literal

from autoaxe.domain.calendars import EventRevision
from autoaxe.domain.round_trip_cost import SyntheticFill
from autoaxe.domain.split_exit_cost import account_split_exit
from autoaxe.domain.synthetic_condition_ledger import (
    _EVENT,
    _FEE,
    _HALF_SPREAD,
    _MIDPOINT,
    _QTY,
    _SIGNAL,
    _SLIPPAGE,
    _SOURCE,
    SCOPE,
    _amounts,
    _frames,
    _leg,
    _request,
)
from autoaxe.domain.types import decimal_string, utc_string
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import Truth
from autoaxe.domain.workflow_replay import (
    WorkflowReplayCheckpoint,
    WorkflowReplayFrame,
    resume_workflow_replay_conditions,
)

FORMAT_VERSION = "synthetic-split-exit-ledger-v1"
_ENTRY_QTY = Decimal("2")
_LEGS: tuple[tuple[str, Literal["BUY", "SELL"], Decimal], ...] = (
    ("ENTRY", "BUY", _ENTRY_QTY),
    ("EXIT_1", "SELL", _QTY),
    ("EXIT_2", "SELL", _QTY),
)


@dataclass(frozen=True)
class SyntheticSplitExitLedger:
    """Canonical synthetic facts and independently reproducible S17 checkpoint."""

    completed_cuts: int
    canonical_json: str
    sha256: str
    checkpoint: WorkflowReplayCheckpoint


def _ledger(
    schedule: tuple[datetime, ...],
    frames: tuple[WorkflowReplayFrame, ...],
    prices: tuple[PriceFix, ...],
    checkpoint: WorkflowReplayCheckpoint,
) -> SyntheticSplitExitLedger:
    through = len(frames)
    truth = frames[0].result.nodes["out"].effective
    status = "NO_SIGNAL" if truth is Truth.FALSE else "INDETERMINATE"
    attempts: list[dict[str, object]] = []
    observations: list[dict[str, object]] = []
    fills: list[dict[str, object]] = []
    completed: list[SyntheticFill] = []
    remaining = 0
    if truth is Truth.TRUE:
        status = "WAIT_ENTRY"
        for i, (leg, side, quantity) in enumerate(_LEGS[: through - 1], start=1):
            cut = frames[i].cutoff
            fill, evidence, reason = _leg(side, cut, prices, quantity=quantity)
            attempts.append(
                {
                    "leg": leg,
                    "cut": utc_string(cut),
                    "side": side,
                    "quantity": decimal_string(quantity),
                    "status": "FILLED" if fill is not None else "UNFILLED",
                    "reason": reason,
                }
            )
            if evidence is not None:
                observations.append({"leg": leg, **evidence})
            if fill is None:
                if side == "BUY":
                    status = "ENTRY_UNFILLED"
                    break
                # This exact exit opportunity was missed. A later exit still
                # has its own fixed one-unit quantity; no carry or retry.
                continue
            assert evidence is not None
            completed.append(fill)
            fills.append(
                {
                    "leg": leg,
                    "side": side,
                    "ref": evidence["ref"],
                    "revision": evidence["revision"],
                    "reference_at": utc_string(fill.reference_at),
                    "filled_at": utc_string(fill.filled_at),
                    "reference_price": decimal_string(fill.reference_price),
                    "execution_price": decimal_string(fill.execution_price),
                    "quantity": decimal_string(fill.quantity),
                    "half_spread": decimal_string(fill.half_spread),
                    "fee": decimal_string(fill.fee),
                }
            )
        if completed:
            # Every completed set contains its two-unit entry and only the
            # scheduled one-unit exits. No Decimal context is needed here.
            remaining = 3 - len(completed)
            status = (
                "CLOSED"
                if remaining == 0
                else "PARTIALLY_CLOSED"
                if remaining == 1
                else "WAIT_EXIT"
                if through < 4
                else "OPEN_UNVALUED"
            )
    cost = (
        _amounts(account_split_exit(completed[0], completed[1:])) if len(completed) == 3 else None
    )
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
                "entry_quantity": decimal_string(_ENTRY_QTY),
                "exit_quantity": decimal_string(_QTY),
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
            "remaining_quantity": str(remaining),
            "attempts": attempts,
            "selected_midpoints": observations,
            "fills": fills,
            "cost": cost,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return SyntheticSplitExitLedger(through, body, sha256(body.encode()).hexdigest(), checkpoint)


def build_synthetic_split_exit_ledger(
    *,
    schedule: tuple[datetime, ...],
    signals: tuple[EventRevision, ...],
    prices: tuple[PriceFix, ...],
    through: int = 4,
) -> SyntheticSplitExitLedger:
    """Only the fully closed synthetic two-unit position has realized costs."""
    cuts, request = _request(schedule, signals, prices, through, expected_cuts=4)
    return _ledger(cuts, _frames(request), prices, request.checkpoint(through))


def resume_synthetic_split_exit_ledger(
    prefix: SyntheticSplitExitLedger,
    *,
    trusted_sha256: str,
    schedule: tuple[datetime, ...],
    signals: tuple[EventRevision, ...],
    prices: tuple[PriceFix, ...],
    through: int = 4,
) -> SyntheticSplitExitLedger:
    """Rebuild the pinned ledger prefix and use actual S17 replay for its suffix."""
    if (
        not isinstance(prefix, SyntheticSplitExitLedger)
        or type(trusted_sha256) is not str
        or not re.fullmatch(r"[0-9a-f]{64}", trusted_sha256)
        or prefix.sha256 != trusted_sha256
    ):
        raise ValueError("invalid synthetic split-exit ledger prefix pin")
    n = prefix.completed_cuts
    if type(n) is not int or type(through) is not int or not 1 <= n < through <= 4:
        raise ValueError("resume requires a nonempty verified prefix and suffix")
    cuts, before = _request(schedule, signals, prices, n, expected_cuts=4)
    prior = _frames(before)
    rebuilt = _ledger(cuts, prior, prices, before.checkpoint(n))
    if rebuilt != prefix:
        raise ValueError("synthetic split-exit ledger prefix differs from pinned facts")
    _, request = _request(schedule, signals, prices, through, expected_cuts=4)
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

"""Exact source-bound classification of policy-rate event identities.

A daily observation date is not a decision date or proof of an effective
change date. No cross-source pairing or inferred publication time.
"""

from dataclasses import dataclass
from datetime import date
from typing import Literal

from autoaxe.domain.calendars import EventRevision

RateKind = Literal["target_lower", "target_upper", "policy_rate", "market_effective_rate"]
DateRole = Literal["decision_date", "observation_date"]

CONTRACTS: dict[tuple[str, str], tuple[RateKind, DateRole, str]] = {
    ("fred", "FED_TARGET_LOWER"): ("target_lower", "observation_date", "percent"),
    ("fred", "FED_TARGET_UPPER"): ("target_upper", "observation_date", "percent"),
    ("fed", "FED_DECISION_TARGET_LOWER"): ("target_lower", "decision_date", "percent"),
    ("fed", "FED_DECISION_TARGET_UPPER"): ("target_upper", "decision_date", "percent"),
    ("boe", "BOE_DECISION_BANK_RATE"): ("policy_rate", "decision_date", "percent"),
    ("ecb", "ECB_DECISION_DFR"): ("policy_rate", "decision_date", "percent"),
    ("boj", "BOJ_POLICY_TARGET_LOWER"): ("target_lower", "decision_date", "percent"),
    ("boj", "BOJ_POLICY_TARGET_UPPER"): ("target_upper", "decision_date", "percent"),
    ("boj", "BOJ_EFFECTIVE_CALL_RATE"): (
        "market_effective_rate",
        "observation_date",
        "percent_per_annum",
    ),
    ("boe", "BOE_BANK_RATE"): ("policy_rate", "observation_date", "percent"),
    ("ecb", "ECB_DFR"): ("policy_rate", "observation_date", "percent"),
}


@dataclass(frozen=True)
class RateIdentity:
    kind: RateKind
    date_role: DateRole
    reference_date: date


def rate_identity(event: EventRevision) -> RateIdentity | None:
    metric, sep, raw_date = event.event_key.partition(":")
    contract = CONTRACTS.get((event.source_id, metric))
    if not sep or contract is None or event.calendar is not None or event.unit != contract[2]:
        return None
    try:
        day = date.fromisoformat(raw_date)
    except ValueError:
        return None
    if day.isoformat() != raw_date or day > event.first_seen_at.date():
        return None
    return RateIdentity(contract[0], contract[1], day)

"""Managed mixed poll evidence, recorded under the same mode run lock."""

from datetime import datetime
from typing import Any, Literal

from psycopg import Connection

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.infrastructure.workflow_ingress_readiness import RECENT_SECONDS
from autoaxe.infrastructure.workflow_mixed_preview import MixedPreviewInput

Kind = Literal["clock", "event"]


class ClockRecoveryPending(ValueError):
    """A stale clock cannot publish a fresh poll before market time advances."""


class ClockPollPending(ValueError):
    """Event admission requires a recent clock and completed time transition."""


def policy_hash(body: MixedPreviewInput) -> str:
    return canonical_sha256(
        sorted((p.group_id, p.version, p.policy.checksum()) for p in body.policies)
    )


def clock_recent(mode: Connection[Any], run_id: str, now: datetime) -> bool:
    row = mode.execute(
        "SELECT checked_at,result,continuity_since FROM workflow.committed_mixed_polls "
        "WHERE run_id=%s AND kind='clock'",
        (run_id,),
    ).fetchone()
    return bool(
        row
        and row[1] in ("idle", "clocked")
        and row[2] is not None
        and row[2] <= row[0] <= now
        and (now - row[0]).total_seconds() <= RECENT_SECONDS
    )


def record(mode: Connection[Any], run_id: str, kind: Kind, result: str, at: datetime) -> None:
    # Record the admission timestamp, not the later commit timestamp. A slow
    # replay must not make a poll appear fresher than its actual admission.
    success = result in ("idle", "clocked", "evaluated")
    mode.execute(
        """INSERT INTO workflow.committed_mixed_polls
             (run_id,kind,checked_at,result,continuity_since)
           VALUES (%s,%s,%s,%s,CASE WHEN %s THEN %s ELSE NULL END)
           ON CONFLICT(run_id,kind) DO UPDATE SET
             checked_at=excluded.checked_at,result=excluded.result,
             continuity_since=CASE
               WHEN excluded.continuity_since IS NULL THEN NULL
               WHEN committed_mixed_polls.continuity_since IS NOT NULL
                AND committed_mixed_polls.checked_at<=excluded.checked_at
                AND excluded.checked_at-committed_mixed_polls.checked_at
                    <=make_interval(secs=>%s)
               THEN committed_mixed_polls.continuity_since
               ELSE excluded.checked_at END""",
        (run_id, kind, at, result, success, at, RECENT_SECONDS),
    )

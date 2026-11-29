"""Group worker poll evidence under the mode run lock."""

from datetime import datetime
from typing import Any, Literal

from psycopg import Connection

from autoaxe.infrastructure.workflow_ingress_readiness import RECENT_SECONDS

Kind = Literal["clock", "event"]


class ClockRecoveryPending(ValueError):
    """A stale clock cannot publish a fresh poll before time can advance."""


def clock_recent(mode: Connection[Any], run_id: str, now: datetime) -> bool:
    row = mode.execute(
        "SELECT checked_at,result,continuity_since FROM workflow.committed_group_polls "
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


def record(mode: Connection[Any], run_id: str, kind: Kind, result: str) -> None:
    success = result in ("idle", "clocked", "evaluated")
    mode.execute(
        """WITH stamp AS (SELECT clock_timestamp() AS t)
           INSERT INTO workflow.committed_group_polls
             (run_id,kind,checked_at,result,continuity_since)
           SELECT %s,%s,t,%s,CASE WHEN %s THEN t END FROM stamp
           ON CONFLICT(run_id,kind) DO UPDATE SET
             checked_at=excluded.checked_at,result=excluded.result,
             continuity_since=CASE
               WHEN excluded.continuity_since IS NULL THEN NULL
               WHEN committed_group_polls.continuity_since IS NOT NULL
                AND committed_group_polls.checked_at<=excluded.checked_at
                AND excluded.checked_at-committed_group_polls.checked_at
                    <= make_interval(secs=>%s)
               THEN committed_group_polls.continuity_since
               ELSE excluded.checked_at END""",
        (run_id, kind, result, success, RECENT_SECONDS),
    )

"""Mode-local worker continuity evidence, not order execution authorization."""

from datetime import datetime
from typing import Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb

PollKind = Literal["ingress", "event", "clock"]
RECENT_SECONDS = 120
SUCCESS = {
    "ingress": ("idle", "received"),
    "clock": ("idle", "clocked"),
    "event": ("idle", "evaluated"),
}
WAITING = {
    "waiting_ingress_poll",
    "waiting_clock_poll",
    "waiting_clock_recovery",
    "waiting_ingress_snapshot",
    "waiting_refresh",
}


def recent(row: tuple[Any, ...] | None, kind: PollKind, now: datetime) -> bool:
    return bool(
        row
        and row[1] in SUCCESS[kind]
        and row[3] is not None
        and row[3] <= row[0] <= now
        and (now - row[0]).total_seconds() <= RECENT_SECONDS
    )


def polls(mode: Connection[Any], run_id: str) -> dict[str, tuple[Any, ...]]:
    return {
        r[0]: r[1:]
        for r in mode.execute(
            "SELECT kind,checked_at,result,source_heads,continuity_since "
            "FROM workflow.market_ingress_polls WHERE run_id=%s",
            (run_id,),
        ).fetchall()
    }


def barrier(
    evidence: dict[str, tuple[Any, ...]], now: datetime, received: dict[str, int]
) -> str | None:
    ingress = evidence.get("ingress")
    clock = evidence.get("clock")
    if not recent(ingress, "ingress", now):
        return "waiting_ingress_poll"
    if not recent(clock, "clock", now):
        return "waiting_clock_poll"
    assert ingress is not None and clock is not None
    if clock[0] < ingress[3]:
        return "waiting_clock_recovery"
    if ingress[2] != received:
        return "waiting_ingress_snapshot"
    return None


def continuity_lost(evidence: dict[str, tuple[Any, ...]], now: datetime) -> bool:
    """A clock poll must process a gap before publishing fresh clock evidence."""
    ingress = evidence.get("ingress")
    clock = evidence.get("clock")
    if not recent(ingress, "ingress", now) or not recent(clock, "clock", now):
        return True
    assert ingress is not None and clock is not None
    return bool(clock[0] < ingress[3])


def record(
    mode: Connection[Any], run_id: str, kind: PollKind, result: str, heads: dict[str, int]
) -> None:
    """Only committed polls extend continuity; old-schema rows start a new interval."""
    mode.execute(
        """WITH stamp AS (SELECT clock_timestamp() AS t)
           INSERT INTO workflow.market_ingress_polls
             (run_id,kind,checked_at,result,source_heads,continuity_since)
           SELECT %s,%s,t,%s,%s,CASE WHEN %s THEN t END FROM stamp
           ON CONFLICT(run_id,kind) DO UPDATE SET
             checked_at=excluded.checked_at,result=excluded.result,
             source_heads=excluded.source_heads,
             continuity_since=CASE
               WHEN excluded.continuity_since IS NULL THEN NULL
               WHEN market_ingress_polls.continuity_since IS NOT NULL
                AND market_ingress_polls.checked_at<=excluded.checked_at
                AND excluded.checked_at-market_ingress_polls.checked_at
                    <= make_interval(secs=>%s)
               THEN market_ingress_polls.continuity_since
               ELSE excluded.checked_at END""",
        (run_id, kind, result, Jsonb(heads), result in SUCCESS[kind], RECENT_SECONDS),
    )

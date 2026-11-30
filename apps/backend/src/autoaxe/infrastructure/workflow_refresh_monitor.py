"""Metadata only, under the existing owner/run lock; not current source authority."""

from datetime import datetime
from typing import Any, Literal

from psycopg import Connection, sql

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Model, Time
from autoaxe.domain.workflow_core import Hash

Lane = Literal["group", "mixed", "ingress"]
TABLES = {
    "group": ("committed_group_refresh", "committed_group_history"),
    "mixed": ("committed_mixed_refresh", "committed_mixed_history"),
    "ingress": ("market_ingress_refresh", "market_ingress_evaluations"),
}


class RefreshView(Model):
    execution_allowed: Literal[False] = False
    generation: Hash
    parent_ordinal: int
    status: Literal["pending", "applied", "rejected", "canceled"]
    reason: str | None
    followup_ordinal: int | None
    created_at: Time
    deadline_at: Time
    target_count: int
    deadline_elapsed: bool


def read(
    mode: Connection[Any],
    lane: Lane,
    run_id: str,
    ordinal: int,
    now: datetime,
) -> RefreshView | None:
    journal, history = TABLES[lane]
    row = mode.execute(
        sql.SQL("""
           SELECT g.generation,g.parent_ordinal,g.frame_hash,g.epoch,g.trigger_keys,g.targets,
                  g.created_at,g.deadline_at,h.frame,h.frame_hash,o.status,o.reason,o.ordinal,
                  f.frame,f.frame_hash
           FROM workflow.{journal} g
           JOIN workflow.{history} h ON (h.run_id,h.ordinal)=(g.run_id,g.parent_ordinal)
           LEFT JOIN workflow.{outcomes} o ON (o.run_id,o.generation)=(g.run_id,g.generation)
           LEFT JOIN workflow.{history} f ON (f.run_id,f.ordinal)=(o.run_id,o.ordinal)
           WHERE g.run_id=%s ORDER BY g.parent_ordinal DESC LIMIT 1
        """).format(
            journal=sql.Identifier(journal),
            history=sql.Identifier(history),
            outcomes=sql.Identifier(journal + "_outcomes"),
        ),
        (run_id,),
    ).fetchone()
    if row is None:
        return None
    (
        generation,
        parent,
        digest,
        epoch,
        keys,
        targets,
        created,
        deadline,
        raw,
        stored,
        status,
        reason,
        followup,
        follow_raw,
        follow_hash,
    ) = row
    if (
        not 1 <= parent <= ordinal
        or created > now
        or deadline <= created
        or raw.get("run_id") != run_id
        or raw.get("ordinal") != parent
        or digest != stored
        or digest != canonical_sha256(raw)
        or keys != sorted(set(keys))
        or targets != sorted(set(targets))
        or generation
        != canonical_sha256([lane + "-refresh-v1", run_id, epoch, digest, keys, targets])
        or (
            status in {"applied", "rejected"}
            and (
                followup is None
                or not parent < followup <= ordinal
                or follow_raw is None
                or follow_raw.get("run_id") != run_id
                or follow_raw.get("ordinal") != followup
                or follow_raw.get("refresh_generation") != generation
                or follow_hash != canonical_sha256(follow_raw)
            )
        )
        or (status in {None, "canceled"} and followup is not None)
        or (status is None and reason is not None)
        or (status is not None and not reason)
    ):
        raise ValueError("refresh monitor journal binding")
    return RefreshView(
        generation=generation,
        parent_ordinal=parent,
        status=status or "pending",
        reason=reason,
        followup_ordinal=followup,
        created_at=created,
        deadline_at=deadline,
        target_count=len(targets),
        deadline_elapsed=status is None and now >= deadline,
    )

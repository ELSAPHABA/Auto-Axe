"""Read-only, bounded evidence for a commit-serialized *market DB* publisher.

Only observation events published after migration 0068 participate. The
transactional singleton-row fence in that migration proves publication order
for participating transactions; it does not reconstruct past market states or
order external providers before ingestion.
"""

from dataclasses import dataclass
from typing import Any

from psycopg import Connection
from pydantic import ValidationError

from autoaxe.adapters.contracts import ObservationEvent
from autoaxe.infrastructure import workflow_store as store

MAX_BATCH = 256


@dataclass(frozen=True)
class PublisherEntry:
    ordinal: int
    event_id: str
    series_id: str
    series_version: int
    envelope_hash: str
    # Validated against this same DB journal row and its observed_hash in
    # read_committed(). Reuse it in bounded audits instead of issuing a
    # second envelope SELECT per Receipt. Not a historical readiness proof.
    event: ObservationEvent | None = None


@dataclass(frozen=True)
class PublisherBatch:
    head_ordinal: int
    entries: tuple[PublisherEntry, ...]


def read_committed(market: Connection[Any], *, after: int, limit: int = 100) -> PublisherBatch:
    """Return contiguous committed journal IDs or fail closed.

    Call with an immutable read-only REPEATABLE READ transaction. A later
    acknowledgement must be committed *after* durable consumer processing;
    this function never advances a checkpoint or acknowledges delivery.
    """
    if not 0 <= after or not 1 <= limit <= MAX_BATCH:
        raise ValueError("publisher journal cursor or batch out of bounds")
    head_row = market.execute(
        "SELECT last_ordinal FROM market.publisher_commit_counter "
        "WHERE stream_id='market.observation.recorded'"
    ).fetchone()
    if head_row is None:
        raise store.Conflict("publisher journal counter missing")
    head = int(head_row[0])
    if after > head:
        raise store.Conflict("publisher journal cursor ahead of head")
    rows = market.execute(
        "SELECT ordinal,event_id::text,series_id,series_version,"
        "envelope_hash,envelope,observed_hash "
        "FROM market.publisher_journal_events WHERE ordinal>%s "
        "ORDER BY ordinal LIMIT %s",
        (after, limit),
    ).fetchall()
    results: list[PublisherEntry] = []
    for row in rows:
        ordinal, event_id, sid, version, saved_hash, envelope, actual_hash = row
        if ordinal != after + len(results) + 1 or ordinal > head:
            raise store.Conflict("publisher journal ordinal gap")
        try:
            event = ObservationEvent.model_validate(envelope)
        except ValidationError as exc:
            raise store.Conflict("publisher journal malformed observation envelope") from exc
        if (
            str(saved_hash) != actual_hash
            or (event.event_id, event.series_id, event.aggregate_id) != (event_id, sid, sid)
            or event.aggregate_version != version
            or event.origin_db != market.info.dbname
        ):
            raise store.Conflict("publisher journal original event binding")
        results.append(
            PublisherEntry(
                ordinal=int(ordinal),
                event_id=event_id,
                series_id=sid,
                series_version=int(version),
                envelope_hash=str(saved_hash),
                event=event,
            )
        )
    if head > after and not results:
        raise store.Conflict("publisher journal head missing original")
    if head > after + len(results) and len(results) < limit:
        raise store.Conflict("publisher journal missing tail original")
    return PublisherBatch(head_ordinal=head, entries=tuple(results))

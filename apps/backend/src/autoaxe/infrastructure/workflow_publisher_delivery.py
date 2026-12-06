"""One-way, reference-only publisher delivery with post-commit ack.

An acknowledgement means *durably received in the DRY_RUN reference inbox*,
not evaluated by the strategy engine. The two database transactions remain
separate: a crash between consumer COMMIT and publisher ack is retried from
the consumer's immutable committed records, never acknowledged in advance.
No external providers, data payloads, user orders or auto-dispatch.
"""

from dataclasses import dataclass
from typing import Any

from psycopg import Connection

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.infrastructure import market_publisher_journal as journal
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_store as store

CONSUMER = "phase3-market-observation-reference"
MAX_DELIVERY = 128


@dataclass(frozen=True)
class Received:
    before: int
    after: int
    head: int


@dataclass(frozen=True)
class Acknowledged:
    before: int
    after: int
    consumer_head: int


def receipt_hash(
    ordinal: int, event_id: str, series_id: str, series_version: int, envelope_hash: str
) -> str:
    return canonical_sha256(
        {
            "consumer": CONSUMER,
            "ordinal": ordinal,
            "event_id": event_id,
            "series_id": series_id,
            "series_version": series_version,
            "envelope_hash": envelope_hash,
        }
    )


def _limit(limit: int) -> None:
    if not 1 <= limit <= MAX_DELIVERY:
        raise ValueError("reference delivery batch out of bounds")


def _consumer_checkpoint(dry: Connection[Any], *, lock: bool) -> int:
    row = dry.execute(
        "SELECT received_ordinal FROM workflow.publisher_reference_checkpoint "
        "WHERE consumer=%s" + (" FOR UPDATE" if lock else ""),
        (CONSUMER,),
    ).fetchone()
    if row is None:
        raise store.Conflict("publisher consumer checkpoint missing")
    return int(row[0])


def _inbox_count(dry: Connection[Any], checkpoint: int) -> None:
    row = dry.execute(
        "SELECT count(*),coalesce(max(ordinal),0) "
        "FROM workflow.publisher_reference_inbox WHERE consumer=%s",
        (CONSUMER,),
    ).fetchone()
    assert row is not None
    count, latest = row
    if count != checkpoint or latest != checkpoint:
        raise store.Conflict("publisher consumer inbox gap")


def receive(market_read: Connection[Any], dry: Connection[Any], *, limit: int = 32) -> Received:
    """Stage references and checkpoint in ONE durable DRY_RUN transaction.

    Caller commits the DRY_RUN transaction before any call to acknowledge().
    Callers must roll back on exceptions. The checkpoint row is a local
    serializing lock for concurrent consumers.
    """
    _limit(limit)
    dry.execute(
        "INSERT INTO workflow.publisher_reference_checkpoint(consumer) VALUES (%s) "
        "ON CONFLICT(consumer) DO NOTHING",
        (CONSUMER,),
    )
    prior = _consumer_checkpoint(dry, lock=True)
    _inbox_count(dry, prior)
    ingress.market_snapshot(market_read)
    batch = journal.read_committed(market_read, after=prior, limit=limit)
    for entry in batch.entries:
        dry.execute(
            "INSERT INTO workflow.publisher_reference_inbox "
            "(consumer,ordinal,event_id,series_id,series_version,envelope_hash,receipt_hash) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (
                CONSUMER,
                entry.ordinal,
                entry.event_id,
                entry.series_id,
                entry.series_version,
                entry.envelope_hash,
                receipt_hash(
                    entry.ordinal,
                    entry.event_id,
                    entry.series_id,
                    entry.series_version,
                    entry.envelope_hash,
                ),
            ),
        )
    end = batch.entries[-1].ordinal if batch.entries else prior
    if end != prior:
        dry.execute(
            "UPDATE workflow.publisher_reference_checkpoint "
            "SET received_ordinal=%s,updated_at=clock_timestamp() "
            "WHERE consumer=%s AND received_ordinal=%s",
            (end, CONSUMER, prior),
        )
    return Received(prior, end, batch.head_ordinal)


def acknowledge(
    dry_committed: Connection[Any],
    market_writer: Connection[Any],
    *,
    limit: int = 32,
) -> Acknowledged:
    """Ack only already-committed DRY_RUN references; own MARKET transaction.

    Reopening the DRY_RUN connection after the receive() commit is required:
    an uncommitted receive() never qualifies as a durable acknowledgement.
    """
    _limit(limit)
    market_writer.execute(
        "INSERT INTO market.publisher_reference_ack_checkpoint(consumer) VALUES (%s) "
        "ON CONFLICT(consumer) DO NOTHING",
        (CONSUMER,),
    )
    row = market_writer.execute(
        "SELECT acknowledged_ordinal FROM market.publisher_reference_ack_checkpoint "
        "WHERE consumer=%s FOR UPDATE",
        (CONSUMER,),
    ).fetchone()
    if row is None:
        raise store.Conflict("publisher acknowledgement checkpoint missing")
    previous = int(row[0])
    ack_row = market_writer.execute(
        "SELECT count(*),coalesce(max(ordinal),0) "
        "FROM market.publisher_reference_acks WHERE consumer=%s",
        (CONSUMER,),
    ).fetchone()
    assert ack_row is not None
    count, latest = ack_row
    if count != previous or latest != previous:
        raise store.Conflict("publisher acknowledgement history gap")
    consumer_head = _consumer_checkpoint(dry_committed, lock=False)
    _inbox_count(dry_committed, consumer_head)
    if previous > consumer_head:
        raise store.Conflict("publisher acknowledgement ahead of consumer")
    rows = dry_committed.execute(
        "SELECT ordinal,event_id::text,series_id,series_version,envelope_hash,receipt_hash "
        "FROM workflow.publisher_reference_inbox WHERE consumer=%s AND ordinal>%s "
        "ORDER BY ordinal LIMIT %s",
        (CONSUMER, previous, limit),
    ).fetchall()
    if consumer_head > previous and not rows:
        raise store.Conflict("publisher missing committed consumer reference")
    for index, (ordinal, event_id, sid, version, envelope_hash, saved_receipt) in enumerate(rows):
        if ordinal != previous + index + 1 or ordinal > consumer_head:
            raise store.Conflict("publisher consumer receipt sequence gap")
        if saved_receipt != receipt_hash(ordinal, event_id, sid, version, str(envelope_hash)):
            raise store.Conflict("publisher committed consumer receipt mismatch")
        original = market_writer.execute(
            "SELECT event_id::text,series_id,series_version,envelope_hash,observed_hash "
            "FROM market.publisher_journal_events WHERE ordinal=%s",
            (ordinal,),
        ).fetchone()
        if original is None or (
            original[0],
            original[1],
            original[2],
            str(original[3]),
            original[4],
        ) != (event_id, sid, version, str(envelope_hash), str(envelope_hash)):
            raise store.Conflict("publisher acknowledgement original mismatch")
        market_writer.execute(
            "INSERT INTO market.publisher_reference_acks "
            "(consumer,ordinal,event_id,receipt_hash) VALUES (%s,%s,%s,%s)",
            (CONSUMER, ordinal, event_id, saved_receipt),
        )
    end = int(rows[-1][0]) if rows else previous
    if end != previous:
        market_writer.execute(
            "UPDATE market.publisher_reference_ack_checkpoint "
            "SET acknowledged_ordinal=%s,updated_at=clock_timestamp() "
            "WHERE consumer=%s AND acknowledged_ordinal=%s",
            (end, CONSUMER, previous),
        )
    return Acknowledged(previous, end, consumer_head)

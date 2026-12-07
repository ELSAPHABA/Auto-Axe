"""Prospective Publisher Inbox/Ack fence for the existing single-scalar receipt path.

Only the single currently witnessed event may be captured. Neither a queued
Inbox reference nor a historical Journal entry is a reconstructed ready
snapshot, and Publisher Ack never means that a Workflow has evaluated it.
"""

from typing import Any

from psycopg import Connection

from autoaxe.infrastructure import market_publisher_journal as journal
from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_publisher_delivery as delivery
from autoaxe.infrastructure import workflow_store as store


def verify_next(
    mode: Connection[Any],
    market: Connection[Any],
    *,
    run_id: str,
    candidate: tuple[str, int, str],
    envelope_hash: str,
    previous: receipts.Receipt | None,
) -> int:
    """Fence a *new* witnessed scalar against an acknowledged Publisher event.

    Called under the existing Workflow Run lock and Market REPEATABLE READ
    snapshot, immediately before the receipt append in the SAME DRY_RUN
    transaction. Existing unguarded producers are unchanged.

    For subsequent captured receipts, the publisher ordinal must be exactly
    +1 from the preceding captured event, including unrelated market events.
    This conservative restriction refuses gaps rather than suppressing a
    possibly terminal intermediate Stop. For the first receipt the run's
    enrolled scalar version remains the authoritative starting point.
    """
    sid, version, event_id = candidate
    received = delivery._consumer_checkpoint(mode, lock=False)
    delivery._inbox_count(mode, received)
    row = mode.execute(
        "SELECT ordinal,series_id,series_version,envelope_hash,receipt_hash "
        "FROM workflow.publisher_reference_inbox "
        "WHERE consumer=%s AND event_id=%s",
        (delivery.CONSUMER, event_id),
    ).fetchone()
    if row is None or (row[1], row[2]) != (sid, version):
        raise store.Conflict("publisher capture original not durably received")
    ordinal, original_hash, stored_hash = int(row[0]), str(row[3]), str(row[4])
    if original_hash != envelope_hash:
        raise store.Conflict("publisher capture witnessed envelope hash mismatch")
    if ordinal > received or stored_hash != delivery.receipt_hash(
        ordinal, event_id, sid, version, original_hash
    ):
        raise store.Conflict("publisher capture inbox identity or receipt hash mismatch")
    ack = market.execute(
        "SELECT acknowledged_ordinal FROM market.publisher_reference_ack_checkpoint "
        "WHERE consumer=%s",
        (delivery.CONSUMER,),
    ).fetchone()
    ack_head = int(ack[0]) if ack else 0
    if ordinal > ack_head or ack_head > received:
        raise store.Conflict("publisher capture original acknowledgement pending")
    ack_integrity = market.execute(
        "SELECT count(*),coalesce(max(ordinal),0) "
        "FROM market.publisher_reference_acks WHERE consumer=%s",
        (delivery.CONSUMER,),
    ).fetchone()
    if ack_integrity != (ack_head, ack_head):
        raise store.Conflict("publisher capture acknowledgement history gap")
    ack_row = market.execute(
        "SELECT receipt_hash FROM market.publisher_reference_acks "
        "WHERE consumer=%s AND ordinal=%s AND event_id=%s",
        (delivery.CONSUMER, ordinal, event_id),
    ).fetchone()
    if ack_row != (stored_hash,):
        raise store.Conflict("publisher capture acknowledgement binding")
    batch = journal.read_committed(market, after=ordinal - 1, limit=1)
    if len(batch.entries) != 1:
        raise store.Conflict("publisher capture original journal missing")
    original = batch.entries[0]
    if (
        original.ordinal,
        original.event_id,
        original.series_id,
        original.series_version,
        original.envelope_hash,
    ) != (ordinal, event_id, sid, version, original_hash):
        raise store.Conflict("publisher capture original journal tampered")
    # A later participating publisher event is not necessarily a relevant
    # Workflow change, but cannot be safely discarded as "not relevant"
    # without separately witnessed whole-Run readiness at that time.
    if batch.head_ordinal != ordinal:
        raise store.Conflict("publisher capture later unwitnessed market event")
    if previous is not None:
        origin = previous.event_origin
        if (
            previous.run_id != run_id
            or origin is None
            or previous.group_event_origin is not None
            or previous.mixed_event_witness is not None
            or previous.multi_group_event_witness is not None
        ):
            raise store.Conflict("publisher capture incompatible prior receipt lane")
        before = mode.execute(
            "SELECT ordinal,series_id,series_version,envelope_hash,receipt_hash "
            "FROM workflow.publisher_reference_inbox "
            "WHERE consumer=%s AND event_id=%s",
            (delivery.CONSUMER, origin.event_id),
        ).fetchone()
        if before is None or (
            before[1],
            before[2],
            str(before[3]),
            str(before[4]),
        ) != (
            origin.series_id,
            origin.series_version,
            origin.envelope_hash,
            delivery.receipt_hash(
                int(before[0]),
                origin.event_id,
                origin.series_id,
                origin.series_version,
                origin.envelope_hash,
            ),
        ):
            raise store.Conflict("publisher capture previous origin not in inbox")
        if int(before[0]) + 1 != ordinal:
            raise store.Conflict("publisher capture missing intervening original")
        previous_ordinal = int(before[0])
        old_batch = journal.read_committed(market, after=previous_ordinal - 1, limit=1)
        if not old_batch.entries:
            raise store.Conflict("publisher capture previous journal missing")
        published_old = old_batch.entries[0]
        if (
            published_old.ordinal,
            published_old.event_id,
            published_old.series_id,
            published_old.series_version,
            published_old.envelope_hash,
        ) != (
            previous_ordinal,
            origin.event_id,
            origin.series_id,
            origin.series_version,
            origin.envelope_hash,
        ):
            raise store.Conflict("publisher capture previous original tampered")
        earlier_ack = market.execute(
            "SELECT receipt_hash FROM market.publisher_reference_acks "
            "WHERE consumer=%s AND ordinal=%s AND event_id=%s",
            (delivery.CONSUMER, previous_ordinal, origin.event_id),
        ).fetchone()
        if earlier_ack != (before[4],):
            raise store.Conflict("publisher capture previous original Ack missing")
    return ordinal

"""Read-only bounded audit of an already-witnessed Publisher Run's full FIFO.

The audit never replays an unwitnessed historical Market/Group state, evaluates
an action, acknowledges a reference or advances a checkpoint. Call under the
DRY_RUN Run row lock and a Market REPEATABLE READ read-only snapshot.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import Connection
from pydantic import ValidationError

from autoaxe.adapters.contracts import ObservationEvent
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.infrastructure import market_publisher_journal as journal
from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_publisher_capture as capture
from autoaxe.infrastructure import workflow_publisher_delivery as delivery
from autoaxe.infrastructure import workflow_publisher_processing as processing
from autoaxe.infrastructure import workflow_scalar_interrupt as interrupt
from autoaxe.infrastructure import workflow_store as store

# Each page is small enough for an independent contiguous publisher read.
# The total remains bounded: no trusted historical prefix can be skipped.
# A durable prior checkpoint is not independent proof of an unmodified prefix.
PAGE_SIZE = 128
MAX_AUDIT = 1024


@dataclass(frozen=True)
class Audited:
    receipts: int
    outcomes: int
    publisher_head: int
    terminal: bool


def audit(
    mode: Connection[Any],
    market: Connection[Any],
    *,
    run_id: str,
    now: datetime,
) -> Audited:
    """Check *all* committed bounded receipts, even older consumed receipts.

    Failure is a Conflict: no partial prefix is treated as a complete audit.
    Pages are verified from Genesis without skipping any historical prefix.
    Beyond 1024 receipts we fail closed until an independently attested
    checkpoint contract is approved. Pending Outcome is allowed only at the
    FIFO suffix.
    """
    genesis = capture.load_anchor(mode, run_id)
    if genesis is None:
        raise store.Conflict("publisher recovery requires immutable genesis")
    enrollment = mode.execute(
        "SELECT proof,proof_hash FROM workflow.committed_interrupt_enrollments WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    if enrollment is None:
        raise store.Conflict("publisher recovery enrollment missing")
    try:
        proof = interrupt.Enrollment.model_validate(enrollment[0])
    except ValidationError as exc:
        raise store.Conflict("publisher recovery malformed enrollment") from exc
    if (
        proof.run_id != run_id
        or proof.model_dump(mode="json") != enrollment[0]
        or canonical_sha256(enrollment[0]) != enrollment[1]
        or genesis.enrollment_hash != enrollment[1]
    ):
        raise store.Conflict("publisher recovery enrollment identity")
    seed_row = market.execute(
        "SELECT envelope FROM market.workflow_observation_events "
        "WHERE series_id=%s AND series_version=%s AND event_id::text=%s",
        (genesis.series_id, genesis.seed_version, genesis.seed_event_id),
    ).fetchone()
    if seed_row is None:
        raise store.Conflict("publisher recovery original seed missing")
    try:
        seed = ObservationEvent.model_validate(seed_row[0])
    except ValidationError as exc:
        raise store.Conflict("publisher recovery malformed seed") from exc
    if (
        seed.aggregate_id != genesis.series_id
        or canonical_sha256(seed.model_dump(mode="json")) != genesis.seed_envelope_hash
    ):
        raise store.Conflict("publisher recovery typed seed hash mismatch")
    counts = mode.execute(
        "SELECT count(*),coalesce(max(ordinal),0) "
        "FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    consumed = mode.execute(
        "SELECT count(*),coalesce(max(ordinal),0) "
        "FROM workflow.committed_interrupt_receipt_outcomes WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    assert counts is not None and consumed is not None
    end, cursor = int(counts[1]), int(consumed[1])
    if (
        end > MAX_AUDIT
        or counts != (end, end)
        or consumed != (cursor, cursor)
        or not 0 <= end - cursor <= receipts.MAX_PENDING
    ):
        raise store.Conflict("publisher recovery receipt/outcome gap or audit capacity")
    if end == 0:
        terminal = mode.execute(
            "SELECT 1 FROM workflow.committed_mixed_interrupts WHERE run_id=%s",
            (run_id,),
        ).fetchone()
        if terminal is not None:
            raise store.Conflict("publisher recovery terminal without receipt")
        # A fresh enrolled run does not need the reference consumer started
        # before a zero-Receipt read-only preflight. This proves no processing,
        # not that newer Market events have been observed or cleared.
        empty = journal.read_committed(market, after=genesis.start_ordinal, limit=1)
        return Audited(0, 0, empty.head_ordinal, False)
    received = delivery._consumer_checkpoint(mode, lock=False)
    delivery._inbox_count(mode, received)
    ack_row = market.execute(
        "SELECT acknowledged_ordinal FROM market.publisher_reference_ack_checkpoint "
        "WHERE consumer=%s",
        (delivery.CONSUMER,),
    ).fetchone()
    ack_head = int(ack_row[0]) if ack_row else 0
    ack_integrity = market.execute(
        "SELECT count(*),coalesce(max(ordinal),0) "
        "FROM market.publisher_reference_acks WHERE consumer=%s",
        (delivery.CONSUMER,),
    ).fetchone()
    if ack_integrity != (ack_head, ack_head) or ack_head > received:
        raise store.Conflict("publisher recovery acknowledgement history gap")
    previous_hash: str | None = None
    previous_time = proof.as_of
    terminal = False
    # A single row lock, a single immutable Market RR snapshot and cumulative
    # previous_hash/time cross every page. No page may be credited separately.
    publisher_head: int | None = None
    for offset in range(0, end, PAGE_SIZE):
        width = min(PAGE_SIZE, end - offset)
        rows = mode.execute(
            "SELECT r.ordinal,r.as_of,r.receipt,r.receipt_hash,o.outcome,o.outcome_hash "
            "FROM workflow.committed_interrupt_receipts r "
            "LEFT JOIN workflow.committed_interrupt_receipt_outcomes o "
            "ON (r.run_id,r.ordinal)=(o.run_id,o.ordinal) "
            "WHERE r.run_id=%s AND r.ordinal>%s AND r.ordinal<=%s "
            "ORDER BY r.ordinal LIMIT %s",
            (run_id, offset, offset + width, width),
        ).fetchall()
        if len(rows) != width:
            raise store.Conflict("publisher recovery missing receipt page")
        journal_batch = journal.read_committed(
            market, after=genesis.start_ordinal + offset, limit=width
        )
        if len(journal_batch.entries) != width:
            raise store.Conflict("publisher recovery missing journal page")
        if publisher_head is not None and journal_batch.head_ordinal != publisher_head:
            raise store.Conflict("publisher recovery inconsistent Market snapshot")
        publisher_head = journal_batch.head_ordinal
        # Read *all* original per-event Inbox/Ack proofs for this exact page,
        # then verify each row's ordinal, ID, source and hash against the
        # separately authenticated Journal entry. This replaces two DB
        # roundtrips per Receipt without trusting a checkpoint or a prefix.
        inbox_rows = mode.execute(
            "SELECT ordinal,event_id::text,series_id,series_version,"
            "envelope_hash,receipt_hash FROM workflow.publisher_reference_inbox "
            "WHERE consumer=%s AND ordinal>%s AND ordinal<=%s ORDER BY ordinal",
            (
                delivery.CONSUMER,
                genesis.start_ordinal + offset,
                genesis.start_ordinal + offset + width,
            ),
        ).fetchall()
        ack_rows = market.execute(
            "SELECT ordinal,event_id::text,receipt_hash "
            "FROM market.publisher_reference_acks "
            "WHERE consumer=%s AND ordinal>%s AND ordinal<=%s ORDER BY ordinal",
            (
                delivery.CONSUMER,
                genesis.start_ordinal + offset,
                genesis.start_ordinal + offset + width,
            ),
        ).fetchall()
        if len(inbox_rows) != width or len(ack_rows) != width:
            raise store.Conflict("publisher recovery missing Inbox/Ack page")
        for local, row in enumerate(rows):
            number = offset + local + 1
            published = journal_batch.entries[local]
            previous_hash, previous_time, terminal = _verify_receipt(
                mode,
                market,
                run_id=run_id,
                now=now,
                genesis=genesis,
                proof=proof,
                row=row,
                number=number,
                consumed=cursor,
                total=end,
                received=received,
                ack_head=ack_head,
                published=published,
                inbox=inbox_rows[local],
                ack=ack_rows[local],
                previous_hash=previous_hash,
                previous_time=previous_time,
                terminal=terminal,
            )
    existing_terminal = mode.execute(
        "SELECT 1 FROM workflow.committed_mixed_interrupts WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    if (existing_terminal is not None) != terminal or publisher_head is None:
        raise store.Conflict("publisher recovery unbound terminal evidence")
    return Audited(end, cursor, publisher_head, terminal)


def _verify_receipt(
    mode: Connection[Any],
    market: Connection[Any],
    *,
    run_id: str,
    now: datetime,
    genesis: capture.Genesis,
    proof: interrupt.Enrollment,
    row: tuple[Any, ...],
    number: int,
    consumed: int,
    total: int,
    received: int,
    ack_head: int,
    published: journal.PublisherEntry,
    inbox: tuple[Any, ...],
    ack: tuple[Any, ...],
    previous_hash: str | None,
    previous_time: datetime,
    terminal: bool,
) -> tuple[str, datetime, bool]:
    try:
        item = receipts.checked(row[:4], proof)
    except ValidationError as exc:
        raise store.Conflict("publisher recovery malformed receipt") from exc
    ref = item.event_origin
    if (
        item.ordinal != number
        or not item.active
        or ref is None
        or item.group_event_origin is not None
        or item.mixed_event_witness is not None
        or item.multi_group_event_witness is not None
        or set(item.scalars) != {genesis.series_id}
        or ref.series_id != genesis.series_id
        or ref.series_version != genesis.seed_version + number
        or item.as_of <= previous_time
        or item.as_of > now
        or item.previous_hash != previous_hash
        or terminal
    ):
        raise store.Conflict("publisher recovery receipt chain/origin mismatch")
    publisher_ordinal = genesis.start_ordinal + number
    if (
        published.ordinal,
        published.event_id,
        published.series_id,
        published.series_version,
    ) != (
        publisher_ordinal,
        ref.event_id,
        ref.series_id,
        ref.series_version,
    ):
        raise store.Conflict("publisher recovery publisher origin discontinuity")
    expected_hash = delivery.receipt_hash(
        publisher_ordinal,
        ref.event_id,
        ref.series_id,
        ref.series_version,
        published.envelope_hash,
    )
    if (
        publisher_ordinal > min(received, ack_head)
        or inbox
        != (
            publisher_ordinal,
            ref.event_id,
            ref.series_id,
            ref.series_version,
            published.envelope_hash,
            expected_hash,
        )
        or ack != (publisher_ordinal, ref.event_id, expected_hash)
    ):
        raise store.Conflict("publisher recovery durable Inbox/Ack binding")
    # read_committed() already fetched, type-checked and hash-checked this
    # exact journal row under the same Market RR snapshot. Do not query the
    # identical original a second time, or accept an unverified stub entry.
    event = published.event
    if event is None:
        raise store.Conflict("publisher recovery missing validated original envelope")
    if (
        canonical_sha256(event.model_dump(mode="json")) != ref.envelope_hash
        or (event.event_id, event.series_id, event.aggregate_version)
        != (ref.event_id, ref.series_id, ref.series_version)
        or (event.payload.observation_id, event.payload.revision)
        != (ref.observation_id, ref.revision)
        or (event.source_event_at, event.available_at) != (ref.source_event_at, ref.available_at)
        or event.committed_at > item.as_of
    ):
        raise store.Conflict("publisher recovery original reference altered")
    processing._observation_original(
        market, event, item, (ref.series_id, ref.series_version), ref.payload_hash
    )
    outcome_data, outcome_hash = row[4:]
    if number <= consumed:
        if outcome_data is None:
            raise store.Conflict("publisher recovery consumed receipt missing outcome")
        try:
            result = receipts.Outcome.model_validate(outcome_data)
        except ValidationError as exc:
            raise store.Conflict("publisher recovery malformed outcome") from exc
        terminal = result.result == "stopped"
        if (
            result.model_dump(mode="json") != outcome_data
            or receipts.digest(result) != outcome_hash
            or (result.run_id, result.ordinal, result.receipt_hash)
            != (run_id, number, receipts.digest(item))
            or terminal != (result.terminal_hash is not None)
        ):
            raise store.Conflict("publisher recovery outcome mismatch")
        if terminal:
            saved = mode.execute(
                "SELECT as_of,evidence,evidence_hash FROM workflow.committed_mixed_interrupts "
                "WHERE run_id=%s",
                (run_id,),
            ).fetchone()
            if (
                saved is None
                or saved[0] != item.as_of
                or saved[2] != result.terminal_hash
                or canonical_sha256(saved[1]) != saved[2]
                or saved[1].get("interrupt_receipt_hash") != receipts.digest(item)
                or number != total
            ):
                raise store.Conflict("publisher recovery Stop-first terminal mismatch")
    elif outcome_data is not None or outcome_hash is not None:
        raise store.Conflict("publisher recovery noncontiguous Outcome")
    return receipts.digest(item), item.as_of, terminal

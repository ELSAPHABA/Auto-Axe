"""Prospective Publisher Inbox/Ack fence for the existing single-scalar receipt path.

Only the single currently witnessed event may be captured. Neither a queued
Inbox reference nor a historical Journal entry is a reconstructed ready
snapshot, and Publisher Ack never means that a Workflow has evaluated it.
"""

from dataclasses import dataclass
from typing import Any

from psycopg import Connection
from pydantic import ValidationError

from autoaxe.adapters.contracts import ObservationEvent
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.infrastructure import market_publisher_journal as journal
from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_mixed_preview as mixed
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_publisher_delivery as delivery
from autoaxe.infrastructure import workflow_scalar_interrupt as interrupt
from autoaxe.infrastructure import workflow_store as store


@dataclass(frozen=True)
class Genesis:
    start_ordinal: int
    series_id: str
    seed_version: int
    seed_event_id: str
    seed_envelope_hash: str
    enrollment_hash: str


def load_anchor(mode: Connection[Any], run_id: str) -> Genesis | None:
    """Check the immutable DRY_RUN enrollment link for an armed run.

    Unarmed older runs remain on their original lanes. An armed run can
    never silently fall back to an unverified source after a bad anchor.
    """
    anchor = mode.execute(
        "SELECT a.start_publisher_ordinal,a.seed_series_id,a.seed_series_version,"
        "a.seed_event_id::text,a.seed_envelope_hash,a.enrollment_hash,a.anchor_hash,"
        "e.proof,e.proof_hash "
        "FROM workflow.publisher_capture_anchors a "
        "JOIN workflow.committed_interrupt_enrollments e ON e.run_id=a.run_id "
        "WHERE a.run_id=%s AND a.consumer=%s",
        (run_id, delivery.CONSUMER),
    ).fetchone()
    if anchor is None:
        return None
    ordinal, sid, version, event_id, envelope, enrolled_hash, digest = anchor[:7]
    if (
        canonical_sha256(anchor[7]) != anchor[8]
        or anchor[8] != enrolled_hash
        or anchor_hash(run_id, ordinal, sid, version, event_id, str(envelope), enrolled_hash)
        != digest
    ):
        raise store.Conflict("publisher capture genesis anchor integrity")
    return Genesis(
        start_ordinal=int(ordinal),
        series_id=sid,
        seed_version=int(version),
        seed_event_id=event_id,
        seed_envelope_hash=str(envelope),
        enrollment_hash=enrolled_hash,
    )


def enforce_lane(
    mode: Connection[Any],
    run_id: str,
    *,
    publisher_event_only: bool,
    interrupt_only: bool,
) -> bool:
    """Confine a Publisher-enrolled run to protected capture/Stop FIFO.

    An independent Stop-only poll may consume committed receipts in order;
    it must not take another unpinned *current* snapshot as Stop clearance.
    Normal automatic/clock/action paths are not authorized for this lane.
    """
    armed = load_anchor(mode, run_id) is not None
    if publisher_event_only and not armed:
        raise store.Conflict("publisher capture genesis anchor missing")
    if armed and not (publisher_event_only or interrupt_only):
        raise store.Conflict("publisher capture anchored run requires fenced receipt lane")
    return armed


def anchor_hash(
    run_id: str,
    head: int,
    sid: str,
    version: int,
    event_id: str,
    envelope_hash: str,
    enrollment_hash: str,
) -> str:
    return canonical_sha256(
        {
            "run_id": run_id,
            "consumer": delivery.CONSUMER,
            "start_publisher_ordinal": head,
            "seed_series_id": sid,
            "seed_series_version": version,
            "seed_event_id": event_id,
            "seed_envelope_hash": envelope_hash,
            "enrollment_hash": enrollment_hash,
        }
    )


def verify_typed_original(
    market: Connection[Any],
    *,
    ordinal: int,
    event_id: str,
    sid: str,
    version: int,
    typed_hash: str,
) -> None:
    """Verify typed ScalarRef in a separate domain from the JSONB publisher hash.

    PostgreSQL JSONB::text and Python canonical model JSON need not have
    identical byte serialization. Both identities must bind to one event.
    """
    row = market.execute(
        "SELECT envelope FROM market.publisher_journal_events "
        "WHERE ordinal=%s AND event_id::text=%s",
        (ordinal, event_id),
    ).fetchone()
    if row is None:
        raise store.Conflict("publisher typed original missing")
    try:
        event = ObservationEvent.model_validate(row[0])
    except ValidationError as exc:
        raise store.Conflict("publisher typed original malformed") from exc
    if canonical_sha256(event.model_dump(mode="json")) != typed_hash or (
        event.event_id,
        event.series_id,
        event.aggregate_id,
        event.aggregate_version,
    ) != (event_id, sid, sid, version):
        raise store.Conflict("publisher typed original hash or source mismatch")


def _record_verified_anchor(
    mode: Connection[Any],
    market: Connection[Any],
    proof: interrupt.Enrollment,
    source: sequence.ScalarRef,
) -> int:
    """Write a genesis boundary only after the caller witnesses enrollment.

    The caller must hold the Run lock in the same DRY_RUN transaction as the
    new immutable enrollment and reuse the original Market RR snapshot.
    """
    if proof.terminal_hash is not None:
        raise store.Conflict("publisher capture cannot arm terminated enrollment")
    count = mode.execute(
        "SELECT count(*) FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
        (proof.run_id,),
    ).fetchone()
    if count != (0,):
        raise store.Conflict("publisher capture cannot arm an existing receipt lane")
    latest = market.execute(
        "SELECT last_ordinal FROM market.publisher_commit_counter "
        "WHERE stream_id='market.observation.recorded'"
    ).fetchone()
    if latest is None:
        raise store.Conflict("publisher capture journal counter missing")
    head = int(latest[0])
    # Check the current journal head in this same immutable market snapshot.
    checked = journal.read_committed(market, after=max(0, head - 1), limit=1)
    if checked.head_ordinal != head or len(checked.entries) != (1 if head else 0):
        raise store.Conflict("publisher capture genesis original missing")
    original_seed = market.execute(
        "SELECT envelope FROM market.workflow_observation_events "
        "WHERE series_id=%s AND series_version=%s AND event_id::text=%s",
        (source.series_id, source.series_version, source.event_id),
    ).fetchone()
    if original_seed is None:
        raise store.Conflict("publisher capture genesis seed original missing")
    try:
        pinned_seed = ObservationEvent.model_validate(original_seed[0])
    except ValidationError as exc:
        raise store.Conflict("publisher capture genesis seed malformed") from exc
    if canonical_sha256(pinned_seed.model_dump(mode="json")) != source.envelope_hash or (
        pinned_seed.event_id,
        pinned_seed.series_id,
        pinned_seed.aggregate_version,
        pinned_seed.aggregate_id,
    ) != (source.event_id, source.series_id, source.series_version, source.series_id):
        raise store.Conflict("publisher capture genesis typed seed mismatch")
    enrolled_hash = canonical_sha256(proof.model_dump(mode="json"))
    digest = anchor_hash(
        proof.run_id,
        head,
        source.series_id,
        source.series_version,
        source.event_id,
        source.envelope_hash,
        enrolled_hash,
    )
    mode.execute(
        "INSERT INTO workflow.publisher_capture_anchors "
        "(run_id,consumer,start_publisher_ordinal,seed_series_id,seed_series_version,"
        "seed_event_id,seed_envelope_hash,enrollment_hash,anchor_hash) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            proof.run_id,
            delivery.CONSUMER,
            head,
            source.series_id,
            source.series_version,
            source.event_id,
            source.envelope_hash,
            enrolled_hash,
            digest,
        ),
    )
    return head


def arm_new_enrollment(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    run_id: str,
    auth_version: int,
) -> int:
    """Opt-in genesis registration inside the *fresh enrollment transaction*.

    No existing run can be retroactively armed. The initial independent Stop
    check must already have persisted its enrollment before this call.
    """
    now = store.db_now(market)
    witness = interrupt.read_enrollment_seed(mode, payload, run_id, auth_version, now)
    if witness is None:
        raise store.Conflict("publisher capture requires new immutable action enrollment")
    proof, seed = witness
    if seed.reason != "ready" or len(seed.scalars) != 1 or not seed.groups:
        raise store.Conflict("publisher capture genesis requires one ready scalar with groups")
    body = sequence.normalized(seed.policies, now)
    if sequence.authority(market, payload, body) != proof.authority_hash:
        raise store.Conflict("publisher capture genesis authority changed")
    _, definitions, deps = mixed.contracts(payload, body)
    if len(deps) != 1 or len(definitions) != len(seed.groups):
        raise store.Conflict("publisher capture genesis mixed dependencies")
    current = mixed.capture(market, payload, run_id, body, now)
    sources, group_frames = receipts.vector(current)
    if sources != seed.scalars or len(group_frames) != len(seed.groups):
        raise store.Conflict("publisher capture genesis source drift since seed")
    for saved, actual in zip(seed.groups, group_frames, strict=True):
        if (
            saved.reason != "ready"
            or actual.reason != "ready"
            or saved.group_checksum != actual.group_checksum
            or saved.permissions != actual.permissions
            or saved.pairs != actual.pairs
            or saved.policy.checksum() != actual.policy.checksum()
            or saved.policy.reference_at != actual.policy.reference_at
        ):
            raise store.Conflict("publisher capture genesis group drift since seed")
    source = next(iter(sources.values()))
    return _record_verified_anchor(mode, market, proof, source)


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

    The first new receipt must be directly after the immutable Publisher
    journal head witnessed at fresh enrollment; each later receipt must be
    directly after the preceding witnessed original. Unrelated Market events
    are NOT skipped because they may conceal an intermediate Stop.
    """
    sid, version, event_id = candidate
    anchor = load_anchor(mode, run_id)
    if anchor is None:
        raise store.Conflict("publisher capture genesis anchor missing")
    start_ordinal, seed_sid, seed_version = (
        anchor.start_ordinal,
        anchor.series_id,
        anchor.seed_version,
    )
    if seed_sid != sid:
        raise store.Conflict("publisher capture genesis anchor integrity")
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
    verify_typed_original(
        market,
        ordinal=ordinal,
        event_id=event_id,
        sid=sid,
        version=version,
        typed_hash=envelope_hash,
    )
    # A later participating publisher event is not necessarily a relevant
    # Workflow change, but cannot be safely discarded as "not relevant"
    # without separately witnessed whole-Run readiness at that time.
    if batch.head_ordinal != ordinal:
        raise store.Conflict("publisher capture later unwitnessed market event")
    if previous is None:
        if ordinal != start_ordinal + 1 or version != seed_version + 1:
            raise store.Conflict("publisher capture first event missed genesis boundary")
    else:
        origin = previous.event_origin
        if (
            previous.run_id != run_id
            or origin is None
            or previous.ordinal < 1
            or origin.series_id != seed_sid
            or origin.series_version < seed_version + 1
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
            str(before[4]),
        ) != (
            origin.series_id,
            origin.series_version,
            delivery.receipt_hash(
                int(before[0]),
                origin.event_id,
                origin.series_id,
                origin.series_version,
                str(before[3]),
            ),
        ):
            raise store.Conflict("publisher capture previous origin not in inbox")
        if int(before[0]) != start_ordinal + previous.ordinal or int(before[0]) + 1 != ordinal:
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
            str(before[3]),
        ):
            raise store.Conflict("publisher capture previous original tampered")
        verify_typed_original(
            market,
            ordinal=previous_ordinal,
            event_id=origin.event_id,
            sid=origin.series_id,
            version=origin.series_version,
            typed_hash=origin.envelope_hash,
        )
        earlier_ack = market.execute(
            "SELECT receipt_hash FROM market.publisher_reference_acks "
            "WHERE consumer=%s AND ordinal=%s AND event_id=%s",
            (delivery.CONSUMER, previous_ordinal, origin.event_id),
        ).fetchone()
        if earlier_ack != (before[4],):
            raise store.Conflict("publisher capture previous original Ack missing")
    return ordinal

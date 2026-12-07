"""Reconcile existing, already-consumed Interrupt results with publisher originals.

This is NOT a historical strategy replayer. Only a committed, per-run FIFO
Interrupt receipt *and its already committed evaluation outcome* can advance
this independent run-local completion cursor. A publisher Ack by itself,
the latest Market snapshot, and missing historical receipts NEVER qualify.
"""

from dataclasses import dataclass
from typing import Any

from psycopg import Connection
from pydantic import ValidationError

from autoaxe.adapters.contracts import ObservationEvent
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.domain.types import decimal_string, utc_string
from autoaxe.infrastructure import market_publisher_journal as journal
from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_publisher_capture as publisher
from autoaxe.infrastructure import workflow_publisher_delivery as delivery
from autoaxe.infrastructure import workflow_scalar_interrupt as interrupt
from autoaxe.infrastructure import workflow_store as store

MAX_BATCH = 32


@dataclass(frozen=True)
class Reconciled:
    before: int
    after: int
    received_head: int


def _completion_digest(
    run_id: str,
    receipt_ordinal: int,
    publisher_ordinal: int,
    event_id: str,
    reference_hash: str,
    workflow_hash: str,
    outcome_hash: str,
    enrollment_hash: str,
    result: str,
) -> str:
    return canonical_sha256(
        {
            "consumer": delivery.CONSUMER,
            "run_id": run_id,
            "receipt_ordinal": receipt_ordinal,
            "publisher_ordinal": publisher_ordinal,
            "event_id": event_id,
            "reference_receipt_hash": reference_hash,
            "workflow_receipt_hash": workflow_hash,
            "outcome_hash": outcome_hash,
            "enrollment_hash": enrollment_hash,
            "result": result,
        }
    )


def _enrollment(dry: Connection[Any], run_id: str) -> tuple[interrupt.Enrollment, str]:
    row = dry.execute(
        "SELECT proof,proof_hash FROM workflow.committed_interrupt_enrollments WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    if row is None:
        raise store.Conflict("publisher workflow enrollment missing")
    try:
        proof = interrupt.Enrollment.model_validate(row[0])
    except ValidationError as exc:
        raise store.Conflict("publisher workflow enrollment malformed") from exc
    if proof.run_id != run_id or proof.model_dump(mode="json") != row[0]:
        raise store.Conflict("publisher workflow enrollment binding")
    digest = canonical_sha256(row[0])
    if digest != row[1]:
        raise store.Conflict("publisher workflow enrollment hash mismatch")
    return proof, digest


def _observation_original(
    market: Connection[Any],
    event: ObservationEvent,
    receipt: receipts.Receipt,
    expected: tuple[str, int],
    payload_hash: str | None,
) -> None:
    """Check the persisted Market observation, not just its Outbox envelope.

    This proves immutable source data references and stored payload provenance,
    NOT historical collector health or whole-Group readiness at event time.
    """
    row = market.execute(
        "SELECT o.series_version,o.revision,o.source_event_at,o.available_at,"
        "o.received_at,o.ingested_at,o.quality,o.value,o.metadata,o.mapping_version,"
        "o.permission_version,e.payload_hash "
        "FROM market.source_events e JOIN market.observations o "
        "ON (o.partition_at,o.observation_id)=(e.partition_at,e.observation_id) "
        "WHERE e.series_id=%s AND e.observation_id=%s AND o.series_id=e.series_id",
        (event.series_id, event.payload.observation_id),
    ).fetchone()
    if row is None or (
        row[0],
        row[1],
        row[2],
        row[3],
    ) != (
        event.aggregate_version,
        event.payload.revision,
        event.source_event_at,
        event.available_at,
    ):
        raise store.Conflict("publisher workflow original observation missing or altered")
    if (
        row[6] != "valid"
        or row[7] is None
        or not row[2] <= row[4] <= row[3] <= receipt.as_of
        or row[5] > receipt.as_of
        or row[9] <= 0
        or row[10] <= 0
        or (event.payload.quality, event.series_id, event.aggregate_version, event.payload.revision)
        != ("valid", expected[0], expected[1], row[1])
    ):
        raise store.Conflict("publisher workflow historical observation eligibility unproven")
    calculated = canonical_sha256(
        {
            "value": decimal_string(row[7]),
            "source_event_at": utc_string(row[2]),
            "quality": row[6],
            "metadata": row[8],
            "mapping_version": row[9],
        }
    )
    if row[11] != calculated or (payload_hash is not None and payload_hash != calculated):
        raise store.Conflict("publisher workflow observation payload hash mismatch")


def reconcile(
    dry: Connection[Any],
    market_read: Connection[Any],
    *,
    owner: str,
    run_id: str,
    limit: int = 16,
) -> Reconciled:
    """Append proofs for a contiguous run-local prefix of evaluated receipts.

    Caller commits DRY_RUN on success and rolls it back on error. No outcome
    is computed or changed; no consumer/global publisher cursors are advanced.
    """
    if not 1 <= limit <= MAX_BATCH:
        raise ValueError("publisher workflow completion batch out of bounds")
    if not is_configured_owner(owner):
        raise store.Conflict("publisher workflow owner not configured")
    run = dry.execute(
        "SELECT owner_ref FROM workflow.runs WHERE run_id=%s FOR UPDATE", (run_id,)
    ).fetchone()
    if run != (owner,):
        raise store.Conflict("publisher workflow owner/run mismatch")
    proof, enrollment_hash = _enrollment(dry, run_id)
    genesis = publisher.load_anchor(dry, run_id)
    if genesis is not None and genesis.enrollment_hash != enrollment_hash:
        raise store.Conflict("publisher workflow genesis enrollment mismatch")
    worker = dry.execute(
        "SELECT auth_version,policy_hash,refresh_scope,intent_enabled,"
        "interrupt_baseline_required FROM workflow.committed_mixed_workers WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    if worker is None or (
        worker[0],
        worker[1],
        worker[2],
        worker[3],
        worker[4],
    ) != (proof.auth_version, proof.policy_hash, proof.scope, True, True):
        raise store.Conflict("publisher workflow committed enrollment worker mismatch")
    dry.execute(
        "INSERT INTO workflow.publisher_workflow_checkpoint(consumer,run_id) "
        "VALUES (%s,%s) ON CONFLICT(consumer,run_id) DO NOTHING",
        (delivery.CONSUMER, run_id),
    )
    row = dry.execute(
        "SELECT processed_receipt_ordinal FROM workflow.publisher_workflow_checkpoint "
        "WHERE consumer=%s AND run_id=%s FOR UPDATE",
        (delivery.CONSUMER, run_id),
    ).fetchone()
    if row is None:
        raise store.Conflict("publisher workflow checkpoint missing")
    prior = int(row[0])
    count_row = dry.execute(
        "SELECT count(*),coalesce(max(receipt_ordinal),0) "
        "FROM workflow.publisher_workflow_completions WHERE consumer=%s AND run_id=%s",
        (delivery.CONSUMER, run_id),
    ).fetchone()
    if count_row != (prior, prior):
        raise store.Conflict("publisher workflow completion gap")
    received_head = delivery._consumer_checkpoint(dry, lock=False)
    delivery._inbox_count(dry, received_head)
    ingress.market_snapshot(market_read)
    if genesis is not None:
        # A valid latest completion alone cannot certify an older consumed
        # Receipt/Outcome. Audit the entire immutable anchored prefix before
        # inserting even one more proof or advancing the local checkpoint.
        from autoaxe.infrastructure import workflow_publisher_recovery as recovery

        recovery.audit(
            dry,
            market_read,
            run_id=run_id,
            now=store.db_now(market_read),
        )
    ack_checkpoint = market_read.execute(
        "SELECT acknowledged_ordinal FROM market.publisher_reference_ack_checkpoint "
        "WHERE consumer=%s",
        (delivery.CONSUMER,),
    ).fetchone()
    ack_head = int(ack_checkpoint[0]) if ack_checkpoint else 0
    ack_count = market_read.execute(
        "SELECT count(*),coalesce(max(ordinal),0) "
        "FROM market.publisher_reference_acks WHERE consumer=%s",
        (delivery.CONSUMER,),
    ).fetchone()
    if ack_count != (ack_head, ack_head) or ack_head > received_head:
        raise store.Conflict("publisher workflow acknowledgement gap")

    last_hash: str | None = None
    last_time = proof.as_of
    if prior:
        earlier = dry.execute(
            "SELECT r.ordinal,r.as_of,r.receipt,r.receipt_hash,"
            "c.workflow_receipt_hash,c.outcome_hash,c.enrollment_hash,"
            "c.publisher_ordinal,c.event_id::text,c.reference_receipt_hash,c.result,"
            "c.completion_hash "
            "FROM workflow.publisher_workflow_completions c "
            "JOIN workflow.committed_interrupt_receipts r "
            "ON (r.run_id,r.ordinal)=(c.run_id,c.receipt_ordinal) "
            "WHERE c.consumer=%s AND c.run_id=%s AND c.receipt_ordinal=%s",
            (delivery.CONSUMER, run_id, prior),
        ).fetchone()
        if earlier is None:
            raise store.Conflict("publisher workflow prior evidence missing")
        old = receipts.checked(earlier[:4], proof)
        if genesis is not None and (
            earlier[7] != genesis.start_ordinal + prior
            or old.event_origin is None
            or old.group_event_origin is not None
            or old.mixed_event_witness is not None
            or old.multi_group_event_witness is not None
            or old.event_origin.series_id != genesis.series_id
            or old.event_origin.series_version != genesis.seed_version + prior
        ):
            raise store.Conflict("publisher workflow anchored prior completion lane")
        if (
            earlier[4] != receipts.digest(old)
            or earlier[6] != enrollment_hash
            or earlier[11]
            != _completion_digest(
                run_id,
                prior,
                earlier[7],
                earlier[8],
                earlier[9],
                earlier[4],
                earlier[5],
                earlier[6],
                earlier[10],
            )
        ):
            raise store.Conflict("publisher workflow prior completion mismatch")
        outcome = dry.execute(
            "SELECT outcome,outcome_hash FROM workflow.committed_interrupt_receipt_outcomes "
            "WHERE run_id=%s AND ordinal=%s",
            (run_id, prior),
        ).fetchone()
        if (
            outcome is None
            or canonical_sha256(outcome[0]) != outcome[1]
            or outcome[1] != earlier[5]
        ):
            raise store.Conflict("publisher workflow prior outcome changed")
        try:
            previous_outcome = receipts.Outcome.model_validate(outcome[0])
        except ValidationError as exc:
            raise store.Conflict("publisher workflow prior outcome malformed") from exc
        if (
            previous_outcome.model_dump(mode="json") != outcome[0]
            or (previous_outcome.run_id, previous_outcome.ordinal, previous_outcome.receipt_hash)
            != (run_id, prior, receipts.digest(old))
            or previous_outcome.result != earlier[10]
            or (previous_outcome.result == "stopped")
            != (previous_outcome.terminal_hash is not None)
        ):
            raise store.Conflict("publisher workflow prior result binding")
        if earlier[10] == "stopped":
            terminal = dry.execute(
                "SELECT as_of,evidence,evidence_hash FROM workflow.committed_mixed_interrupts "
                "WHERE run_id=%s",
                (run_id,),
            ).fetchone()
            if (
                terminal is None
                or terminal[0] != old.as_of
                or terminal[2] != previous_outcome.terminal_hash
                or canonical_sha256(terminal[1]) != terminal[2]
                or terminal[1].get("interrupt_receipt_hash") != receipts.digest(old)
                or dry.execute(
                    "SELECT 1 FROM workflow.committed_interrupt_receipts "
                    "WHERE run_id=%s AND ordinal>%s LIMIT 1",
                    (run_id, prior),
                ).fetchone()
                is not None
            ):
                raise store.Conflict("publisher workflow prior terminal changed")
            return Reconciled(prior, prior, received_head)
        last_hash, last_time = receipts.digest(old), old.as_of

    rows = dry.execute(
        "SELECT r.ordinal,r.as_of,r.receipt,r.receipt_hash,o.outcome,o.outcome_hash "
        "FROM workflow.committed_interrupt_receipts r "
        "LEFT JOIN workflow.committed_interrupt_receipt_outcomes o "
        "ON (r.run_id,r.ordinal)=(o.run_id,o.ordinal) "
        "WHERE r.run_id=%s AND r.ordinal>%s ORDER BY r.ordinal LIMIT %s",
        (run_id, prior, limit),
    ).fetchall()
    advanced = prior
    for row in rows:
        if row[0] != advanced + 1:
            raise store.Conflict("publisher workflow receipt ordinal gap")
        if row[4] is None:
            # Never skip a pending earlier outcome to adopt a later event.
            break
        try:
            receipt = receipts.checked(row[:4], proof)
            outcome = receipts.Outcome.model_validate(row[4])
        except ValidationError as exc:
            raise store.Conflict("publisher workflow malformed outcome/receipt") from exc
        workflow_hash = receipts.digest(receipt)
        if (
            receipt.previous_hash != last_hash
            or receipt.as_of <= last_time
            or outcome.model_dump(mode="json") != row[4]
            or receipts.digest(outcome) != row[5]
            or (outcome.run_id, outcome.ordinal, outcome.receipt_hash)
            != (run_id, receipt.ordinal, workflow_hash)
            or (outcome.result == "stopped") != (outcome.terminal_hash is not None)
        ):
            raise store.Conflict("publisher workflow consumed outcome binding")
        if outcome.result == "stopped":
            terminal = dry.execute(
                "SELECT as_of,evidence,evidence_hash FROM workflow.committed_mixed_interrupts "
                "WHERE run_id=%s",
                (run_id,),
            ).fetchone()
            if (
                terminal is None
                or terminal[0] != receipt.as_of
                or terminal[2] != outcome.terminal_hash
                or canonical_sha256(terminal[1]) != terminal[2]
                or terminal[1].get("interrupt_receipt_hash") != workflow_hash
            ):
                raise store.Conflict("publisher workflow Stop-first terminal binding")
            later = dry.execute(
                "SELECT 1 FROM workflow.committed_interrupt_receipts "
                "WHERE run_id=%s AND ordinal>%s LIMIT 1",
                (run_id, receipt.ordinal),
            ).fetchone()
            if later is not None:
                raise store.Conflict("publisher workflow receipt after terminal Stop")
        scalar, group = receipt.event_origin, receipt.group_event_origin
        if not receipt.active or (scalar is None) == (group is None):
            raise store.Conflict("publisher workflow historical event origin unproven")
        if scalar is not None:
            sid, version, event_id, origin_hash = (
                scalar.series_id,
                scalar.series_version,
                scalar.event_id,
                scalar.envelope_hash,
            )
            original_observation = (
                scalar.observation_id,
                scalar.revision,
                scalar.source_event_at,
                scalar.available_at,
            )
            saved_payload_hash: str | None = scalar.payload_hash
        else:
            assert group is not None
            sid, version, event_id, origin_hash = (
                group.current.series_id,
                group.current.series_version,
                group.event_id,
                group.envelope_hash,
            )
            original_observation = (
                group.current.observation_id,
                group.current.revision,
                group.current.source_event_at,
                group.current.available_at,
            )
            saved_payload_hash = None
        inbox = dry.execute(
            "SELECT ordinal,series_id,series_version,envelope_hash,receipt_hash "
            "FROM workflow.publisher_reference_inbox WHERE consumer=%s AND event_id=%s",
            (delivery.CONSUMER, event_id),
        ).fetchone()
        if inbox is None or inbox[0] > min(received_head, ack_head):
            raise store.Conflict("publisher workflow durable acknowledged reference missing")
        pub_ordinal = int(inbox[0])
        if genesis is not None and (
            receipt.event_origin is None
            or receipt.group_event_origin is not None
            or receipt.mixed_event_witness is not None
            or receipt.multi_group_event_witness is not None
            or pub_ordinal != genesis.start_ordinal + receipt.ordinal
            or sid != genesis.series_id
            or version != genesis.seed_version + receipt.ordinal
        ):
            raise store.Conflict("publisher workflow anchored receipt bypass or gap")
        batch = journal.read_committed(market_read, after=pub_ordinal - 1, limit=1)
        if len(batch.entries) != 1:
            raise store.Conflict("publisher workflow original journal absent")
        published = batch.entries[0]
        expected_receipt_hash = delivery.receipt_hash(
            pub_ordinal, event_id, sid, version, str(inbox[3])
        )
        if (
            published.ordinal,
            published.event_id,
            published.series_id,
            published.series_version,
            published.envelope_hash,
        ) != (pub_ordinal, event_id, sid, version, str(inbox[3])) or (
            inbox[1],
            inbox[2],
            inbox[4],
        ) != (sid, version, expected_receipt_hash):
            raise store.Conflict("publisher workflow reference-original mismatch")
        acknowledged = market_read.execute(
            "SELECT receipt_hash FROM market.publisher_reference_acks "
            "WHERE consumer=%s AND ordinal=%s AND event_id=%s",
            (delivery.CONSUMER, pub_ordinal, event_id),
        ).fetchone()
        if acknowledged != (expected_receipt_hash,):
            raise store.Conflict("publisher workflow Ack proof missing")
        original = market_read.execute(
            "SELECT envelope FROM market.publisher_journal_events WHERE ordinal=%s",
            (pub_ordinal,),
        ).fetchone()
        if original is None:
            raise store.Conflict("publisher workflow original payload missing")
        try:
            event = ObservationEvent.model_validate(original[0])
        except ValidationError as exc:
            raise store.Conflict("publisher workflow original malformed") from exc
        if (
            canonical_sha256(event.model_dump(mode="json")) != origin_hash
            or (event.event_id, event.series_id, event.aggregate_version)
            != (event_id, sid, version)
            or (
                event.payload.observation_id,
                event.payload.revision,
                event.source_event_at,
                event.available_at,
            )
            != original_observation
            or event.committed_at > receipt.as_of
        ):
            raise store.Conflict("publisher workflow historic original reference changed")
        _observation_original(
            market_read,
            event,
            receipt,
            (sid, version),
            saved_payload_hash,
        )
        completion_hash = _completion_digest(
            run_id,
            receipt.ordinal,
            pub_ordinal,
            event_id,
            expected_receipt_hash,
            workflow_hash,
            str(row[5]),
            enrollment_hash,
            outcome.result,
        )
        dry.execute(
            "INSERT INTO workflow.publisher_workflow_completions "
            "(consumer,run_id,receipt_ordinal,publisher_ordinal,event_id,"
            "reference_receipt_hash,workflow_receipt_hash,outcome_hash,"
            "enrollment_hash,completion_hash,result) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                delivery.CONSUMER,
                run_id,
                receipt.ordinal,
                pub_ordinal,
                event_id,
                expected_receipt_hash,
                workflow_hash,
                str(row[5]),
                enrollment_hash,
                completion_hash,
                outcome.result,
            ),
        )
        advanced = receipt.ordinal
        last_hash, last_time = workflow_hash, receipt.as_of
        if outcome.result == "stopped":
            break
    if advanced > prior:
        dry.execute(
            "UPDATE workflow.publisher_workflow_checkpoint "
            "SET processed_receipt_ordinal=%s,updated_at=clock_timestamp() "
            "WHERE consumer=%s AND run_id=%s AND processed_receipt_ordinal=%s",
            (advanced, delivery.CONSUMER, run_id, prior),
        )
    return Reconciled(prior, advanced, received_head)

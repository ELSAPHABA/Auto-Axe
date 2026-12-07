"""Session76: real PG17 run-local reconciliation of previously consumed events.

Fixtures synthesize saved Workflow receipts/outcomes ONLY in disposable DBs.
They do not execute a strategy and must not be mistaken for live processing.
"""

import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_workflow_db import IMAGE
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.contracts import ObservationEvent
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.workflow_publisher_delivery_cli import run_once as deliver
from autoaxe.entrypoints.workflow_publisher_processing_cli import run_once as process
from autoaxe.infrastructure import market_publisher_journal as journal
from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_publisher_capture as publisher
from autoaxe.infrastructure import workflow_publisher_delivery as delivery
from autoaxe.infrastructure import workflow_publisher_processing as processing
from autoaxe.infrastructure import workflow_publisher_recovery as recovery
from autoaxe.infrastructure import workflow_scalar_interrupt as interrupt
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission


@pytest.mark.integration
def test_publisher_workflow_completion_requires_saved_outcome_and_acked_original(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    owner = "fixture-session76-owner"
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = {"host": pg.get_container_host_ip(), "port": pg.get_exposed_port(5432)}
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(database: str, role: str = "runtime") -> str:
            username = f"{database}_{role}"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=database, user=username, password=passwords[username]
            )

        dry = dsn("autoaxe_dry_run")
        mr, mw = dsn("autoaxe_market", "read"), dsn("autoaxe_market")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "yfinance",
                approved=True,
                evidence="disposable session76 evidence",
                fetch=True,
                storage=True,
            )

        # Real market publication and Ack use the unmodified Session74/75 code.
        origin_time = datetime.now(UTC) - timedelta(seconds=5)
        for index in (1, 2):
            with psycopg.connect(mw) as conn:
                _, _, inserted = ingest(
                    conn,
                    Candidate(
                        "UST_10Y",
                        f"session76-{index}",
                        f"4.4{index}",
                        origin_time + timedelta(milliseconds=index),
                        origin_time + timedelta(milliseconds=index),
                        origin_time + timedelta(milliseconds=index),
                    ),
                )
                assert inserted
        assert "durable_ack=2" in deliver(mr, dry, mw)

        run_id = "session76-witnessed-run"
        policy_hash = "a" * 64
        enrolled_at = datetime.now(UTC) - timedelta(seconds=10)
        proof = interrupt.Enrollment(
            run_id=run_id,
            as_of=enrolled_at,
            approval_hash="b" * 64,
            authority_hash="c" * 64,
            auth_version=1,
            policy_hash=policy_hash,
            scope="ratios",
            seed_ordinal=1,
            seed_hash="d" * 64,
            paths={
                "stop-condition": interrupt.EnrollmentLink(
                    frame_hash="e" * 64,
                    result_hash="f" * 64,
                )
            },
        )
        enrollment_hash = canonical_sha256(proof.model_dump(mode="json"))
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "INSERT INTO workflow.runs "
                "(run_id,owner_ref,workflow_id,workflow_version,payload_hash,definition,state) "
                "VALUES (%s,%s,%s,1,%s,%s,%s)",
                (run_id, owner, "session76", "0" * 64, Jsonb({}), Jsonb({})),
            )
            conn.execute(
                "INSERT INTO workflow.committed_mixed_workers "
                "(run_id,auth_version,policy_hash,refresh_scope,intent_enabled,"
                "interrupt_baseline_required) VALUES (%s,1,%s,'ratios',true,true)",
                (run_id, policy_hash),
            )
            conn.execute(
                "INSERT INTO workflow.committed_interrupt_enrollments "
                "(run_id,proof,proof_hash) VALUES (%s,%s,%s)",
                (run_id, Jsonb(proof.model_dump(mode="json")), enrollment_hash),
            )

        def status() -> tuple[int, int]:
            with psycopg.connect(dry) as conn:
                cursor = conn.execute(
                    "SELECT processed_receipt_ordinal FROM workflow.publisher_workflow_checkpoint "
                    "WHERE consumer=%s AND run_id=%s",
                    (delivery.CONSUMER, run_id),
                ).fetchone()
                count = conn.execute(
                    "SELECT count(*) FROM workflow.publisher_workflow_completions WHERE run_id=%s",
                    (run_id,),
                ).fetchone()
            assert count is not None
            return (int(cursor[0]) if cursor else 0, int(count[0]))

        # Publisher has already Acked both messages; without a committed
        # run-local receipt/outcome there can be no processing completion.
        assert "run_receipts_verified=0" in process(mr, dry, owner, run_id)
        assert status() == (0, 0)

        previous_hash = None
        items: list[receipts.Receipt] = []
        for number in (1, 2):
            with psycopg.connect(mw) as conn:
                original = conn.execute(
                    "SELECT envelope FROM market.publisher_journal_events WHERE ordinal=%s",
                    (number,),
                ).fetchone()
                assert original is not None
                event = ObservationEvent.model_validate(original[0])
                evidence = conn.execute(
                    "SELECT e.payload_hash,o.permission_version,o.mapping_version,o.ingested_at "
                    "FROM market.source_events e JOIN market.observations o "
                    "ON (o.partition_at,o.observation_id)=(e.partition_at,e.observation_id) "
                    "WHERE e.observation_id=%s AND e.series_id=%s",
                    (event.payload.observation_id, event.series_id),
                ).fetchone()
                assert evidence is not None
                receipt_at = conn.execute("SELECT clock_timestamp()").fetchone()
                assert receipt_at is not None
            ref = sequence.ScalarRef(
                series_id=event.series_id,
                series_version=event.aggregate_version,
                observation_id=event.payload.observation_id,
                event_id=event.event_id,
                revision=event.payload.revision,
                permission_version=evidence[1],
                mapping_version=evidence[2],
                source_event_at=event.source_event_at,
                available_at=event.available_at,
                ingested_at=evidence[3],
                envelope_hash=canonical_sha256(event.model_dump(mode="json")),
                payload_hash=evidence[0],
            )
            item = receipts.Receipt(
                run_id=run_id,
                ordinal=number,
                as_of=receipt_at[0],
                enrollment_hash=enrollment_hash,
                previous_hash=previous_hash,
                active=True,
                scalars={event.series_id: ref},
                groups=(),
                event_origin=ref,
            )
            items.append(item)
            previous_hash = receipts.digest(item)
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
                conn.execute(
                    "INSERT INTO workflow.committed_interrupt_receipts "
                    "(run_id,ordinal,as_of,receipt,receipt_hash) VALUES (%s,%s,%s,%s,%s)",
                    (
                        run_id,
                        number,
                        item.as_of,
                        Jsonb(item.model_dump(mode="json")),
                        receipts.digest(item),
                    ),
                )

        # A pending first receipt does not advance past it to the second.
        assert "run_receipts_verified=0" in process(mr, dry, owner, run_id)
        assert status() == (0, 0)

        def save_outcome(index: int, result: str = "clear") -> receipts.Outcome:
            item = items[index - 1]
            outcome = receipts.Outcome(
                run_id=run_id,
                ordinal=index,
                receipt_hash=receipts.digest(item),
                result=result,
            )
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
                conn.execute(
                    "INSERT INTO workflow.committed_interrupt_receipt_outcomes "
                    "(run_id,ordinal,outcome,outcome_hash) VALUES (%s,%s,%s,%s)",
                    (
                        run_id,
                        index,
                        Jsonb(outcome.model_dump(mode="json")),
                        receipts.digest(outcome),
                    ),
                )
            return outcome

        first = save_outcome(1)
        # Rollback after inserting the completion rolls back both completion
        # and run-local cursor; Market Ack and inbox are unchanged.
        with pytest.raises(RuntimeError, match="rollback-after-proof"):
            with psycopg.connect(mr) as market:
                with psycopg.connect(dry) as mode:
                    assert processing.reconcile(mode, market, owner=owner, run_id=run_id).after == 1
                    raise RuntimeError("rollback-after-proof")
        assert status() == (0, 0)
        assert "run_receipts_verified=1" in process(mr, dry, owner, run_id)
        assert "run_receipts_verified=0" in process(mr, dry, owner, run_id)
        assert status() == (1, 1)

        second = save_outcome(2, "uncertain")
        # Privileged, disposable forged outcome hash must halt with no progress.
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.committed_interrupt_receipt_outcomes SET outcome_hash=%s "
                "WHERE run_id=%s AND ordinal=2",
                ("0" * 64, run_id),
            )
        with pytest.raises(store.Conflict, match="consumed outcome binding"):
            process(mr, dry, owner, run_id)
        assert status() == (1, 1)
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.committed_interrupt_receipt_outcomes SET outcome_hash=%s "
                "WHERE run_id=%s AND ordinal=2",
                (receipts.digest(second), run_id),
            )
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: process(mr, dry, owner, run_id), (0, 1)))
        assert sum("run_receipts_verified=1" in reply for reply in replies) == 1
        assert status() == (2, 2)
        assert first.result == "clear" and second.result == "uncertain"
        assert "run_receipts_verified=0" in process(mr, dry, owner, run_id)

        # No forward processing may arise from reference-only Market writes.
        with psycopg.connect(mw) as conn:
            ingest(
                conn,
                Candidate(
                    "UST_10Y",
                    "session76-3",
                    "4.43",
                    origin_time + timedelta(seconds=1),
                    origin_time + timedelta(seconds=1),
                    origin_time + timedelta(seconds=1),
                ),
            )
        assert "durable_ack=1" in deliver(mr, dry, mw)
        assert "run_receipts_verified=0" in process(mr, dry, owner, run_id)
        assert status() == (2, 2)

        # A different enrolled run may independently consume the same
        # publisher original. Terminal Stop is a completed receipt but never
        # licenses a later receipt/Intent or skips a broken terminal proof.
        stop_run = "session76-stop-run"
        stop_proof = proof.model_copy(update={"run_id": stop_run})
        stop_proof_hash = canonical_sha256(stop_proof.model_dump(mode="json"))
        stop_receipt = items[0].model_copy(
            update={"run_id": stop_run, "enrollment_hash": stop_proof_hash}
        )
        stop_receipt_hash = receipts.digest(stop_receipt)
        terminal_evidence = {"interrupt_receipt_hash": stop_receipt_hash}
        terminal_hash = canonical_sha256(terminal_evidence)
        stopped = receipts.Outcome(
            run_id=stop_run,
            ordinal=1,
            receipt_hash=stop_receipt_hash,
            result="stopped",
            terminal_hash=terminal_hash,
        )
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "INSERT INTO workflow.runs "
                "(run_id,owner_ref,workflow_id,workflow_version,payload_hash,definition,state) "
                "VALUES (%s,%s,%s,1,%s,%s,%s)",
                (stop_run, owner, "session76-stop", "0" * 64, Jsonb({}), Jsonb({})),
            )
            conn.execute(
                "INSERT INTO workflow.committed_mixed_workers "
                "(run_id,auth_version,policy_hash,refresh_scope,intent_enabled,"
                "interrupt_baseline_required) VALUES (%s,1,%s,'ratios',true,true)",
                (stop_run, policy_hash),
            )
            conn.execute(
                "INSERT INTO workflow.committed_interrupt_enrollments "
                "(run_id,proof,proof_hash) VALUES (%s,%s,%s)",
                (stop_run, Jsonb(stop_proof.model_dump(mode="json")), stop_proof_hash),
            )
            conn.execute(
                "INSERT INTO workflow.committed_interrupt_receipts "
                "(run_id,ordinal,as_of,receipt,receipt_hash) VALUES (%s,1,%s,%s,%s)",
                (
                    stop_run,
                    stop_receipt.as_of,
                    Jsonb(stop_receipt.model_dump(mode="json")),
                    stop_receipt_hash,
                ),
            )
            conn.execute(
                "INSERT INTO workflow.committed_mixed_interrupts "
                "(run_id,as_of,approval_hash,authority_hash,evidence,evidence_hash) "
                "VALUES (%s,%s,%s,%s,%s,%s)",
                (
                    stop_run,
                    stop_receipt.as_of,
                    stop_proof.approval_hash,
                    stop_proof.authority_hash,
                    Jsonb(terminal_evidence),
                    terminal_hash,
                ),
            )
            conn.execute(
                "INSERT INTO workflow.committed_interrupt_receipt_outcomes "
                "(run_id,ordinal,outcome,outcome_hash) VALUES (%s,1,%s,%s)",
                (stop_run, Jsonb(stopped.model_dump(mode="json")), receipts.digest(stopped)),
            )
        assert "run_receipts_verified=1" in process(mr, dry, owner, stop_run)
        assert "run_receipts_verified=0" in process(mr, dry, owner, stop_run)
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.committed_mixed_interrupts SET evidence_hash=%s WHERE run_id=%s",
                ("0" * 64, stop_run),
            )
        with pytest.raises(store.Conflict, match="prior terminal changed"):
            process(mr, dry, owner, stop_run)
        with psycopg.connect(dry) as conn:
            checkpoint = conn.execute(
                "SELECT processed_receipt_ordinal FROM workflow.publisher_workflow_checkpoint "
                "WHERE consumer=%s AND run_id=%s",
                (delivery.CONSUMER, stop_run),
            ).fetchone()
            assert checkpoint == (1,)

        # Session79: a genuinely anchored per-run completion must correspond
        # to the first publisher advance *after* the saved genesis. The same
        # original may be audited by a second Run, but only with its own
        # explicit run-local FIFO proof and already committed Outcome.
        anchored_run = "session79-anchored-completion"
        anchored_proof = proof.model_copy(update={"run_id": anchored_run})
        anchored_enrollment_hash = canonical_sha256(anchored_proof.model_dump(mode="json"))
        with psycopg.connect(mw) as conn:
            genesis_original = conn.execute(
                "SELECT series_id,series_version,event_id::text,envelope "
                "FROM market.publisher_journal_events WHERE ordinal=1"
            ).fetchone()
            assert genesis_original is not None
        seed_sid, seed_version, seed_event_id, seed_envelope = genesis_original
        seed_envelope_hash = canonical_sha256(
            ObservationEvent.model_validate(seed_envelope).model_dump(mode="json")
        )
        guarded = items[1].model_copy(
            update={
                "run_id": anchored_run,
                "ordinal": 1,
                "enrollment_hash": anchored_enrollment_hash,
                "previous_hash": None,
            }
        )
        guarded_outcome = receipts.Outcome(
            run_id=anchored_run,
            ordinal=1,
            receipt_hash=receipts.digest(guarded),
            result="clear",
        )
        genesis_hash = publisher.anchor_hash(
            anchored_run,
            1,
            seed_sid,
            seed_version,
            seed_event_id,
            seed_envelope_hash,
            anchored_enrollment_hash,
        )
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "INSERT INTO workflow.runs "
                "(run_id,owner_ref,workflow_id,workflow_version,payload_hash,definition,state) "
                "VALUES (%s,%s,'session79',1,%s,%s,%s)",
                (anchored_run, owner, "0" * 64, Jsonb({}), Jsonb({})),
            )
            conn.execute(
                "INSERT INTO workflow.committed_mixed_workers "
                "(run_id,auth_version,policy_hash,refresh_scope,intent_enabled,"
                "interrupt_baseline_required) VALUES (%s,1,%s,'ratios',true,true)",
                (anchored_run, policy_hash),
            )
            conn.execute(
                "INSERT INTO workflow.committed_interrupt_enrollments "
                "(run_id,proof,proof_hash) VALUES (%s,%s,%s)",
                (
                    anchored_run,
                    Jsonb(anchored_proof.model_dump(mode="json")),
                    anchored_enrollment_hash,
                ),
            )
            conn.execute(
                "INSERT INTO workflow.publisher_capture_anchors "
                "(run_id,consumer,start_publisher_ordinal,seed_series_id,"
                "seed_series_version,seed_event_id,seed_envelope_hash,"
                "enrollment_hash,anchor_hash) VALUES (%s,%s,1,%s,%s,%s,%s,%s,%s)",
                (
                    anchored_run,
                    delivery.CONSUMER,
                    seed_sid,
                    seed_version,
                    seed_event_id,
                    seed_envelope_hash,
                    anchored_enrollment_hash,
                    genesis_hash,
                ),
            )
            conn.execute(
                "INSERT INTO workflow.committed_interrupt_receipts "
                "(run_id,ordinal,as_of,receipt,receipt_hash) VALUES (%s,1,%s,%s,%s)",
                (
                    anchored_run,
                    guarded.as_of,
                    Jsonb(guarded.model_dump(mode="json")),
                    receipts.digest(guarded),
                ),
            )
            conn.execute(
                "INSERT INTO workflow.committed_interrupt_receipt_outcomes "
                "(run_id,ordinal,outcome,outcome_hash) VALUES (%s,1,%s,%s)",
                (
                    anchored_run,
                    Jsonb(guarded_outcome.model_dump(mode="json")),
                    receipts.digest(guarded_outcome),
                ),
            )
        assert "run_receipts_verified=1" in process(mr, dry, owner, anchored_run)
        assert "run_receipts_verified=0" in process(mr, dry, owner, anchored_run)
        with psycopg.connect(dry) as conn:
            verified = conn.execute(
                "SELECT publisher_ordinal FROM workflow.publisher_workflow_completions "
                "WHERE run_id=%s AND receipt_ordinal=1",
                (anchored_run,),
            ).fetchone()
        assert verified == (2,)

        def recovery_audit() -> recovery.Audited:
            with psycopg.connect(dry) as mode:
                mode.execute(
                    "SELECT 1 FROM workflow.runs WHERE run_id=%s FOR UPDATE", (anchored_run,)
                )
                with psycopg.connect(mr) as market:
                    ingress.market_snapshot(market)
                    return recovery.audit(
                        mode, market, run_id=anchored_run, now=store.db_now(market)
                    )

        with psycopg.connect(mr) as market:
            ingress.market_snapshot(market)
            source = journal.read_committed(market, after=1, limit=1).entries[0]
            ref = guarded.event_origin
            assert ref is not None
            assert (source.ordinal, source.event_id, source.series_id, source.series_version) == (
                2,
                ref.event_id,
                ref.series_id,
                ref.series_version,
            )
            assert source.envelope_hash != ref.envelope_hash
        assert recovery_audit().receipts == 1
        assert recovery_audit().outcomes == 1
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.committed_interrupt_receipt_outcomes "
                "SET outcome_hash=%s WHERE run_id=%s AND ordinal=1",
                ("0" * 64, anchored_run),
            )
        with pytest.raises(store.Conflict, match="recovery outcome mismatch"):
            recovery_audit()
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.committed_interrupt_receipt_outcomes SET outcome_hash=%s "
                "WHERE run_id=%s AND ordinal=1",
                (receipts.digest(guarded_outcome), anchored_run),
            )
            conn.execute(
                "UPDATE workflow.committed_interrupt_receipts SET receipt_hash=%s "
                "WHERE run_id=%s AND ordinal=1",
                ("0" * 64, anchored_run),
            )
        with pytest.raises(store.Conflict, match="interrupt receipt integrity"):
            recovery_audit()
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.committed_interrupt_receipts SET receipt_hash=%s "
                "WHERE run_id=%s AND ordinal=1",
                (receipts.digest(guarded), anchored_run),
            )

        # An additional Publisher original was already received and Acked
        # above, but remains unevaluated. Audit accepts an actual pending
        # suffix, never manufactures its Outcome or advances the Run cursor.
        with psycopg.connect(mw) as market:
            raw = market.execute(
                "SELECT envelope FROM market.publisher_journal_events WHERE ordinal=3"
            ).fetchone()
            assert raw is not None
            third = ObservationEvent.model_validate(raw[0])
            third_evidence = market.execute(
                "SELECT e.payload_hash,o.permission_version,o.mapping_version,o.ingested_at "
                "FROM market.source_events e JOIN market.observations o "
                "ON (o.partition_at,o.observation_id)=(e.partition_at,e.observation_id) "
                "WHERE e.observation_id=%s AND e.series_id=%s",
                (third.payload.observation_id, third.series_id),
            ).fetchone()
            assert third_evidence is not None
            third_as_of = market.execute("SELECT clock_timestamp()").fetchone()[0]
        third_ref = sequence.ScalarRef(
            series_id=third.series_id,
            series_version=third.aggregate_version,
            observation_id=third.payload.observation_id,
            event_id=third.event_id,
            revision=third.payload.revision,
            permission_version=third_evidence[1],
            mapping_version=third_evidence[2],
            source_event_at=third.source_event_at,
            available_at=third.available_at,
            ingested_at=third_evidence[3],
            envelope_hash=canonical_sha256(third.model_dump(mode="json")),
            payload_hash=third_evidence[0],
        )
        followup = receipts.Receipt(
            run_id=anchored_run,
            ordinal=2,
            as_of=third_as_of,
            enrollment_hash=anchored_enrollment_hash,
            previous_hash=receipts.digest(guarded),
            active=True,
            scalars={third_ref.series_id: third_ref},
            groups=(),
            event_origin=third_ref,
        )
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "INSERT INTO workflow.committed_interrupt_receipts "
                "(run_id,ordinal,as_of,receipt,receipt_hash) VALUES (%s,2,%s,%s,%s)",
                (
                    anchored_run,
                    followup.as_of,
                    Jsonb(followup.model_dump(mode="json")),
                    receipts.digest(followup),
                ),
            )
        assert recovery_audit() == recovery.Audited(2, 1, 3, False)
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.committed_interrupt_receipts SET receipt_hash=%s "
                "WHERE run_id=%s AND ordinal=1",
                ("0" * 64, anchored_run),
            )
        with pytest.raises(store.Conflict, match="interrupt receipt integrity"):
            recovery_audit()
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.committed_interrupt_receipts SET receipt_hash=%s "
                "WHERE run_id=%s AND ordinal=1",
                (receipts.digest(guarded), anchored_run),
            )

        # A separate anchored Run whose first saved Stop was already
        # evaluated passes a read-only audit, but an injected later Receipt
        # must fail the Stop-first audit even if its own hash is valid.
        terminal_run = "session80-anchored-stop"
        terminal_proof = anchored_proof.model_copy(update={"run_id": terminal_run})
        terminal_enrollment_hash = canonical_sha256(terminal_proof.model_dump(mode="json"))
        terminal_receipt = guarded.model_copy(
            update={
                "run_id": terminal_run,
                "enrollment_hash": terminal_enrollment_hash,
            }
        )
        terminal_receipt_hash = receipts.digest(terminal_receipt)
        terminal_evidence = {"interrupt_receipt_hash": terminal_receipt_hash}
        terminal_evidence_hash = canonical_sha256(terminal_evidence)
        terminal_outcome = receipts.Outcome(
            run_id=terminal_run,
            ordinal=1,
            receipt_hash=terminal_receipt_hash,
            result="stopped",
            terminal_hash=terminal_evidence_hash,
        )
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "INSERT INTO workflow.runs "
                "(run_id,owner_ref,workflow_id,workflow_version,payload_hash,definition,state) "
                "VALUES (%s,%s,'session80-stop',1,%s,%s,%s)",
                (terminal_run, owner, "0" * 64, Jsonb({}), Jsonb({})),
            )
            conn.execute(
                "INSERT INTO workflow.committed_mixed_workers "
                "(run_id,auth_version,policy_hash,refresh_scope,intent_enabled,"
                "interrupt_baseline_required) VALUES (%s,1,%s,'ratios',true,true)",
                (terminal_run, policy_hash),
            )
            conn.execute(
                "INSERT INTO workflow.committed_interrupt_enrollments "
                "(run_id,proof,proof_hash) VALUES (%s,%s,%s)",
                (
                    terminal_run,
                    Jsonb(terminal_proof.model_dump(mode="json")),
                    terminal_enrollment_hash,
                ),
            )
            conn.execute(
                "INSERT INTO workflow.publisher_capture_anchors "
                "(run_id,consumer,start_publisher_ordinal,seed_series_id,"
                "seed_series_version,seed_event_id,seed_envelope_hash,"
                "enrollment_hash,anchor_hash) VALUES (%s,%s,1,%s,%s,%s,%s,%s,%s)",
                (
                    terminal_run,
                    delivery.CONSUMER,
                    seed_sid,
                    seed_version,
                    seed_event_id,
                    seed_envelope_hash,
                    terminal_enrollment_hash,
                    publisher.anchor_hash(
                        terminal_run,
                        1,
                        seed_sid,
                        seed_version,
                        seed_event_id,
                        seed_envelope_hash,
                        terminal_enrollment_hash,
                    ),
                ),
            )
            conn.execute(
                "INSERT INTO workflow.committed_interrupt_receipts "
                "(run_id,ordinal,as_of,receipt,receipt_hash) VALUES (%s,1,%s,%s,%s)",
                (
                    terminal_run,
                    terminal_receipt.as_of,
                    Jsonb(terminal_receipt.model_dump(mode="json")),
                    terminal_receipt_hash,
                ),
            )
            conn.execute(
                "INSERT INTO workflow.committed_mixed_interrupts "
                "(run_id,as_of,approval_hash,authority_hash,evidence,evidence_hash) "
                "VALUES (%s,%s,%s,%s,%s,%s)",
                (
                    terminal_run,
                    terminal_receipt.as_of,
                    terminal_proof.approval_hash,
                    terminal_proof.authority_hash,
                    Jsonb(terminal_evidence),
                    terminal_evidence_hash,
                ),
            )
            conn.execute(
                "INSERT INTO workflow.committed_interrupt_receipt_outcomes "
                "(run_id,ordinal,outcome,outcome_hash) VALUES (%s,1,%s,%s)",
                (
                    terminal_run,
                    Jsonb(terminal_outcome.model_dump(mode="json")),
                    receipts.digest(terminal_outcome),
                ),
            )

        def terminal_audit() -> recovery.Audited:
            with psycopg.connect(dry) as mode:
                mode.execute(
                    "SELECT 1 FROM workflow.runs WHERE run_id=%s FOR UPDATE",
                    (terminal_run,),
                )
                with psycopg.connect(mr) as market:
                    ingress.market_snapshot(market)
                    return recovery.audit(
                        mode, market, run_id=terminal_run, now=store.db_now(market)
                    )

        assert terminal_audit() == recovery.Audited(1, 1, 3, True)
        terminal_suffix = followup.model_copy(
            update={
                "run_id": terminal_run,
                "enrollment_hash": terminal_enrollment_hash,
                "previous_hash": terminal_receipt_hash,
            }
        )
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "INSERT INTO workflow.committed_interrupt_receipts "
                "(run_id,ordinal,as_of,receipt,receipt_hash) VALUES (%s,2,%s,%s,%s)",
                (
                    terminal_run,
                    terminal_suffix.as_of,
                    Jsonb(terminal_suffix.model_dump(mode="json")),
                    receipts.digest(terminal_suffix),
                ),
            )
        with pytest.raises(store.Conflict, match="Stop-first terminal mismatch"):
            terminal_audit()

        # Admin-forged historical origin swapped to genesis version must NOT
        # be laundered into a "processed" anchored receipt. Earlier legitimate
        # completion and its run-local cursor stay unchanged on conflict.
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.publisher_capture_anchors SET seed_series_version=2 "
                "WHERE run_id=%s",
                (anchored_run,),
            )
        with pytest.raises(store.Conflict, match="genesis anchor integrity"):
            process(mr, dry, owner, anchored_run)
        # Even a privileged fixture that recomputes a self-consistent anchor
        # digest cannot change the actual receipt/source ordinal history.
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.publisher_capture_anchors SET anchor_hash=%s WHERE run_id=%s",
                (
                    publisher.anchor_hash(
                        anchored_run,
                        1,
                        seed_sid,
                        2,
                        seed_event_id,
                        seed_envelope_hash,
                        anchored_enrollment_hash,
                    ),
                    anchored_run,
                ),
            )
        # The full-prefix preflight now rejects the forged seed *before* the
        # older tail-only completion-lane check is reached.
        with pytest.raises(store.Conflict, match="publisher recovery original seed missing"):
            process(mr, dry, owner, anchored_run)
        with psycopg.connect(dry) as conn:
            cursor = conn.execute(
                "SELECT processed_receipt_ordinal FROM workflow.publisher_workflow_checkpoint "
                "WHERE run_id=%s",
                (anchored_run,),
            ).fetchone()
        assert cursor == (1,)

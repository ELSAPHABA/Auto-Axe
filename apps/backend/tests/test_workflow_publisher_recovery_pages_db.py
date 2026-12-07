"""Session81: real PostgreSQL17 originals prove the page-128/129 boundary.

All Market observations are synthetic and all saved Workflow histories are
explicit disposable-DB fixtures; no actual Run or strategy is executed.
"""

import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_workflow_db import IMAGE
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.contracts import ObservationEvent
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.workflow_publisher_delivery_cli import run_once as deliver
from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_publisher_capture as capture
from autoaxe.infrastructure import workflow_publisher_delivery as delivery
from autoaxe.infrastructure import workflow_publisher_processing as processing
from autoaxe.infrastructure import workflow_publisher_recovery as recovery
from autoaxe.infrastructure import workflow_scalar_interrupt as interrupt
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission


@pytest.mark.integration
@pytest.mark.parametrize("receipt_count", [129, 513, 1024])
def test_full_publisher_recovery_two_real_pages_and_cross_page_tamper(
    monkeypatch, receipt_count: int
):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    owner = "session81-fixture-owner"
    run_id = "session81-paged"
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

        mr, mw, dry = dsn("autoaxe_market", "read"), dsn("autoaxe_market"), dsn("autoaxe_dry_run")
        with psycopg.connect(admin, dbname="autoaxe_market") as market:
            set_permission(
                market,
                "yfinance",
                approved=True,
                evidence="Session81 disposable synthetic page-boundary test",
                fetch=True,
                storage=True,
            )
        source_at = datetime.now(UTC) - timedelta(minutes=2)
        with psycopg.connect(mw) as market:
            for index in range(receipt_count + 1):
                observed = source_at + timedelta(milliseconds=index)
                _, _, inserted = ingest(
                    market,
                    Candidate(
                        "UST_10Y",
                        f"session81-{index}",
                        f"4.{index:03d}",
                        observed,
                        observed,
                        observed,
                    ),
                )
                assert inserted
        # 130 committed Market originals; reference-only Inbox and Ack are
        # separate transactions, and Ack does not imply Workflow execution.
        for _ in range((receipt_count + 32) // 32):
            result = deliver(mr, dry, mw, limit=32)
        assert f"ack_head={receipt_count + 1}/{receipt_count + 1}" in result

        with psycopg.connect(mw) as market:
            origins = market.execute(
                "SELECT j.ordinal,j.envelope,e.payload_hash,o.permission_version,"
                "o.mapping_version,o.ingested_at "
                "FROM market.publisher_journal_events j "
                "JOIN market.source_events e ON "
                "e.observation_id=(j.envelope #>> '{payload,observation_id}')::uuid "
                "AND e.series_id=j.series_id "
                "JOIN market.observations o ON "
                "(o.partition_at,o.observation_id)=(e.partition_at,e.observation_id) "
                "ORDER BY j.ordinal"
            ).fetchall()
            asserted_time = market.execute("SELECT clock_timestamp()").fetchone()[0]
        assert len(origins) == receipt_count + 1
        seed = ObservationEvent.model_validate(origins[0][1])
        seed_hash = canonical_sha256(seed.model_dump(mode="json"))

        proof = interrupt.Enrollment(
            run_id=run_id,
            as_of=asserted_time - timedelta(minutes=5),
            approval_hash="a" * 64,
            authority_hash="b" * 64,
            auth_version=1,
            policy_hash="c" * 64,
            scope="ratios",
            seed_ordinal=1,
            seed_hash="d" * 64,
            paths={"stop": interrupt.EnrollmentLink(frame_hash="e" * 64, result_hash="f" * 64)},
        )
        enrolled_hash = canonical_sha256(proof.model_dump(mode="json"))
        saved = []
        preceding = None
        for index, row in enumerate(origins[1:], 1):
            ordinal, envelope, payload_hash, permission_version, mapping_version, ingested_at = row
            assert ordinal == index + 1
            event = ObservationEvent.model_validate(envelope)
            scalar = sequence.ScalarRef(
                series_id=event.series_id,
                series_version=event.aggregate_version,
                observation_id=event.payload.observation_id,
                event_id=event.event_id,
                revision=event.payload.revision,
                permission_version=permission_version,
                mapping_version=mapping_version,
                source_event_at=event.source_event_at,
                available_at=event.available_at,
                ingested_at=ingested_at,
                envelope_hash=canonical_sha256(event.model_dump(mode="json")),
                payload_hash=payload_hash,
            )
            item = receipts.Receipt(
                run_id=run_id,
                ordinal=index,
                as_of=asserted_time + timedelta(microseconds=index),
                enrollment_hash=enrolled_hash,
                previous_hash=preceding,
                active=True,
                scalars={scalar.series_id: scalar},
                groups=(),
                event_origin=scalar,
            )
            outcome = receipts.Outcome(
                run_id=run_id,
                ordinal=index,
                receipt_hash=receipts.digest(item),
                result="clear",
            )
            preceding = receipts.digest(item)
            saved.append((item, outcome))

        with psycopg.connect(admin, dbname="autoaxe_dry_run") as mode:
            mode.execute(
                "INSERT INTO workflow.runs "
                "(run_id,owner_ref,workflow_id,workflow_version,payload_hash,definition,state) "
                "VALUES (%s,%s,'session81',1,%s,%s,%s)",
                (run_id, owner, "0" * 64, Jsonb({}), Jsonb({})),
            )
            mode.execute(
                "INSERT INTO workflow.committed_mixed_workers "
                "(run_id,auth_version,policy_hash,refresh_scope,intent_enabled,"
                "interrupt_baseline_required) VALUES (%s,1,%s,'ratios',true,true)",
                (run_id, proof.policy_hash),
            )
            mode.execute(
                "INSERT INTO workflow.committed_interrupt_enrollments "
                "(run_id,proof,proof_hash) VALUES (%s,%s,%s)",
                (run_id, Jsonb(proof.model_dump(mode="json")), enrolled_hash),
            )
            mode.execute(
                "INSERT INTO workflow.publisher_capture_anchors "
                "(run_id,consumer,start_publisher_ordinal,seed_series_id,"
                "seed_series_version,seed_event_id,seed_envelope_hash,"
                "enrollment_hash,anchor_hash) VALUES (%s,%s,1,%s,1,%s,%s,%s,%s)",
                (
                    run_id,
                    delivery.CONSUMER,
                    seed.series_id,
                    seed.event_id,
                    seed_hash,
                    enrolled_hash,
                    capture.anchor_hash(
                        run_id, 1, seed.series_id, 1, seed.event_id, seed_hash, enrolled_hash
                    ),
                ),
            )
            for item, outcome in saved:
                mode.execute(
                    "INSERT INTO workflow.committed_interrupt_receipts "
                    "(run_id,ordinal,as_of,receipt,receipt_hash) VALUES (%s,%s,%s,%s,%s)",
                    (
                        run_id,
                        item.ordinal,
                        item.as_of,
                        Jsonb(item.model_dump(mode="json")),
                        receipts.digest(item),
                    ),
                )
                mode.execute(
                    "INSERT INTO workflow.committed_interrupt_receipt_outcomes "
                    "(run_id,ordinal,outcome,outcome_hash) VALUES (%s,%s,%s,%s)",
                    (
                        run_id,
                        outcome.ordinal,
                        Jsonb(outcome.model_dump(mode="json")),
                        receipts.digest(outcome),
                    ),
                )

        def audit(*, cli_limits: bool = False) -> recovery.Audited:
            with psycopg.connect(dry) as mode, psycopg.connect(mr) as market:
                mode.execute(
                    "SET LOCAL statement_timeout='5s'"
                    if cli_limits
                    else "SET LOCAL statement_timeout='60s'"
                )
                mode.execute(
                    "SET LOCAL transaction_timeout='15s'"
                    if cli_limits
                    else "SET LOCAL transaction_timeout='120s'"
                )
                market.execute(
                    "SET LOCAL statement_timeout='5s'"
                    if cli_limits
                    else "SET LOCAL statement_timeout='60s'"
                )
                market.execute(
                    "SET LOCAL transaction_timeout='10s'"
                    if cli_limits
                    else "SET LOCAL transaction_timeout='120s'"
                )
                mode.execute("SELECT 1 FROM workflow.runs WHERE run_id=%s FOR UPDATE", (run_id,))
                now = ingress.market_snapshot(market)
                return recovery.audit(mode, market, run_id=run_id, now=now)

        assert audit() == recovery.Audited(receipt_count, receipt_count, receipt_count + 1, False)
        # Session83: batched Inbox/Ack checks must still prove each original
        # receipt hash. Privileged hash forgery inside a middle page is not
        # hidden by correct total counts, endpoints, or published envelopes.
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as mode:
            saved_ref = mode.execute(
                "SELECT receipt_hash FROM workflow.publisher_reference_inbox "
                "WHERE consumer=%s AND ordinal=129",
                (delivery.CONSUMER,),
            ).fetchone()
            assert saved_ref is not None
            mode.execute(
                "UPDATE workflow.publisher_reference_inbox SET receipt_hash=%s "
                "WHERE consumer=%s AND ordinal=129",
                ("0" * 64, delivery.CONSUMER),
            )
        with pytest.raises(store.Conflict, match="durable Inbox/Ack binding"):
            audit()
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as mode:
            mode.execute(
                "UPDATE workflow.publisher_reference_inbox SET receipt_hash=%s "
                "WHERE consumer=%s AND ordinal=129",
                (saved_ref[0], delivery.CONSUMER),
            )
        assert audit() == recovery.Audited(receipt_count, receipt_count, receipt_count + 1, False)
        baseline = perf_counter()
        assert audit(cli_limits=True) == recovery.Audited(
            receipt_count, receipt_count, receipt_count + 1, False
        )
        print(f"SESSION82_CLI_LIMIT_AUDIT_{receipt_count}_SECONDS={perf_counter() - baseline:.3f}")
        with psycopg.connect(dry) as mode:
            assert mode.execute(
                "SELECT count(*) FROM workflow.publisher_workflow_completions WHERE run_id=%s",
                (run_id,),
            ).fetchone() == (0,)

        # An Outcome on the very first page is never skipped even after 129
        # later valid receipts were committed.
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as mode:
            mode.execute(
                "UPDATE workflow.committed_interrupt_receipt_outcomes SET outcome_hash=%s "
                "WHERE run_id=%s AND ordinal=2",
                ("0" * 64, run_id),
            )
        with pytest.raises(store.Conflict, match="recovery outcome mismatch"):
            audit()
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as mode:
            mode.execute(
                "UPDATE workflow.committed_interrupt_receipt_outcomes SET outcome_hash=%s "
                "WHERE run_id=%s AND ordinal=2",
                (receipts.digest(saved[1][1]), run_id),
            )

        # Rehashing a page-2 Receipt with a forged previous link cannot
        # conceal the page-128 → page-129 continuity break.
        malformed = saved[128][0].model_copy(update={"previous_hash": "0" * 64})
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as mode:
            mode.execute(
                "UPDATE workflow.committed_interrupt_receipts "
                "SET receipt=%s,receipt_hash=%s WHERE run_id=%s AND ordinal=129",
                (Jsonb(malformed.model_dump(mode="json")), receipts.digest(malformed), run_id),
            )
        with pytest.raises(store.Conflict, match="receipt chain/origin mismatch"):
            audit()
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as mode:
            mode.execute(
                "UPDATE workflow.committed_interrupt_receipts "
                "SET receipt=%s,receipt_hash=%s WHERE run_id=%s AND ordinal=129",
                (
                    Jsonb(saved[128][0].model_dump(mode="json")),
                    receipts.digest(saved[128][0]),
                    run_id,
                ),
            )
        assert audit() == recovery.Audited(receipt_count, receipt_count, receipt_count + 1, False)

        # The separate Session76 processed-outcome ledger must also refuse
        # late completion credit if an older (already completed) Outcome was
        # modified, rather than trusting only its latest checkpoint.
        def reconcile_once() -> processing.Reconciled:
            with psycopg.connect(dry) as mode, psycopg.connect(mr) as market:
                mode.execute("SET LOCAL statement_timeout='60s'")
                mode.execute("SET LOCAL transaction_timeout='120s'")
                market.execute("SET LOCAL statement_timeout='60s'")
                market.execute("SET LOCAL transaction_timeout='120s'")
                return processing.reconcile(mode, market, owner=owner, run_id=run_id, limit=16)

        assert reconcile_once() == processing.Reconciled(0, 16, receipt_count + 1)
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as mode:
            mode.execute(
                "UPDATE workflow.committed_interrupt_receipt_outcomes SET outcome_hash=%s "
                "WHERE run_id=%s AND ordinal=2",
                ("0" * 64, run_id),
            )
        with pytest.raises(store.Conflict, match="recovery outcome mismatch"):
            reconcile_once()
        with psycopg.connect(dry) as mode:
            checkpoint = mode.execute(
                "SELECT processed_receipt_ordinal FROM workflow.publisher_workflow_checkpoint "
                "WHERE consumer=%s AND run_id=%s",
                (delivery.CONSUMER, run_id),
            ).fetchone()
        assert checkpoint == (16,)

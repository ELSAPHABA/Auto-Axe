"""Session77: prospective single-scalar publisher fence on disposable PG17.

Verifies real Market journal/Inboxes/Acks; never evaluates a strategy or calls
an external provider. The existing Workflow capture path owns the Run lock.
"""

import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_workflow_db import IMAGE
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.contracts import ObservationEvent
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.market import Candidate
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_publisher_capture as fence
from autoaxe.infrastructure import workflow_publisher_delivery as delivery
from autoaxe.infrastructure import workflow_scalar_interrupt as interrupt
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission


@pytest.mark.integration
def test_next_publisher_event_requires_committed_ack_and_unbroken_origin(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = {"host": pg.get_container_host_ip(), "port": pg.get_exposed_port(5432)}
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(database: str, role: str = "runtime") -> str:
            user = f"{database}_{role}"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=database, user=user, password=passwords[user]
            )

        mr, mw, dry = dsn("autoaxe_market", "read"), dsn("autoaxe_market"), dsn("autoaxe_dry_run")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "yfinance",
                approved=True,
                evidence="Session77 synthetic Market/Publisher fence",
                fetch=True,
                storage=True,
            )

        def publish(index: int) -> tuple[str, int, str]:
            at = datetime.now(UTC) - timedelta(seconds=4 - index)
            with psycopg.connect(mw) as conn:
                _, _, inserted = ingest(
                    conn,
                    Candidate(
                        "UST_10Y",
                        f"session77-{index}",
                        f"4.4{index}",
                        at,
                        at,
                        at,
                    ),
                )
                assert inserted
                row = conn.execute(
                    "SELECT series_id,series_version,event_id::text "
                    "FROM market.publisher_journal_events WHERE ordinal=%s",
                    (index + 1,),
                ).fetchone()
                assert row is not None
                return row

        def receive() -> None:
            with psycopg.connect(mr) as market:
                with psycopg.connect(dry) as mode:
                    delivery.receive(market, mode)

        def ack() -> None:
            with psycopg.connect(dry) as committed:
                with psycopg.connect(mw) as market:
                    delivery.acknowledge(committed, market)

        def check(origin: tuple[str, int, str], previous: object | None = None) -> int:
            with psycopg.connect(dry) as mode:
                with psycopg.connect(mr) as market:
                    ingress.market_snapshot(market)
                    original = market.execute(
                        "SELECT envelope FROM market.workflow_observation_events "
                        "WHERE series_id=%s AND series_version=%s AND event_id::text=%s",
                        origin,
                    ).fetchone()
                    assert original is not None
                    witnessed_hash = canonical_sha256(
                        ObservationEvent.model_validate(original[0]).model_dump(mode="json")
                    )
                    return fence.verify_next(
                        mode,
                        market,
                        run_id="session77",
                        candidate=origin,
                        envelope_hash=witnessed_hash,
                        previous=previous,
                    )

        seed = publish(0)
        run_id = "session77"
        proof = interrupt.Enrollment(
            run_id=run_id,
            as_of=datetime.now(UTC),
            approval_hash="a" * 64,
            authority_hash="b" * 64,
            auth_version=1,
            policy_hash="c" * 64,
            scope="ratios",
            seed_ordinal=1,
            seed_hash="d" * 64,
            paths={
                "stop-condition": interrupt.EnrollmentLink(
                    frame_hash="e" * 64, result_hash="f" * 64
                )
            },
        )
        proof_hash = canonical_sha256(proof.model_dump(mode="json"))
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "INSERT INTO workflow.runs "
                "(run_id,owner_ref,workflow_id,workflow_version,payload_hash,definition,state) "
                "VALUES (%s,'fixture-owner','session78',1,%s,%s,%s)",
                (run_id, "0" * 64, Jsonb({}), Jsonb({})),
            )
            conn.execute(
                "INSERT INTO workflow.committed_mixed_workers "
                "(run_id,auth_version,policy_hash,refresh_scope,intent_enabled,"
                "interrupt_baseline_required) VALUES (%s,1,%s,'ratios',true,true)",
                (run_id, proof.policy_hash),
            )
            conn.execute(
                "INSERT INTO workflow.committed_interrupt_enrollments "
                "(run_id,proof,proof_hash) VALUES (%s,%s,%s)",
                (run_id, Jsonb(proof.model_dump(mode="json")), proof_hash),
            )
        with pytest.raises(store.Conflict, match="genesis anchor missing"):
            check(seed)
        with psycopg.connect(dry) as mode:
            assert not fence.enforce_lane(
                mode, run_id, publisher_event_only=False, interrupt_only=False
            )
            with pytest.raises(store.Conflict, match="genesis anchor missing"):
                fence.enforce_lane(mode, run_id, publisher_event_only=True, interrupt_only=False)

        # A crash after writing the genesis boundary but before DRY_RUN
        # commit cannot leave a partly armed run.
        with pytest.raises(RuntimeError, match="genesis-rollback"):
            with psycopg.connect(mr) as market, psycopg.connect(dry) as mode:
                ingress.market_snapshot(market)
                original = market.execute(
                    "SELECT envelope FROM market.publisher_journal_events WHERE ordinal=1"
                ).fetchone()
                assert original is not None
                typed_seed_hash = canonical_sha256(
                    ObservationEvent.model_validate(original[0]).model_dump(mode="json")
                )
                fence._record_verified_anchor(
                    mode,
                    market,
                    proof,
                    SimpleNamespace(
                        series_id=seed[0],
                        series_version=seed[1],
                        event_id=seed[2],
                        envelope_hash=typed_seed_hash,
                    ),
                )
                raise RuntimeError("genesis-rollback")
        with psycopg.connect(dry) as conn:
            assert conn.execute(
                "SELECT count(*) FROM workflow.publisher_capture_anchors WHERE run_id=%s",
                (run_id,),
            ).fetchone() == (0,)

        with psycopg.connect(mr) as market, psycopg.connect(dry) as mode:
            ingress.market_snapshot(market)
            seed_row = market.execute(
                "SELECT envelope,envelope_hash FROM market.publisher_journal_events WHERE ordinal=1"
            ).fetchone()
            assert seed_row is not None
            typed_seed_hash = canonical_sha256(
                ObservationEvent.model_validate(seed_row[0]).model_dump(mode="json")
            )
            # Different serialization protocols; both hashes have their
            # own verifiable, immutable original and are not interchangeable.
            assert typed_seed_hash != seed_row[1]
            assert (
                fence._record_verified_anchor(
                    mode,
                    market,
                    proof,
                    SimpleNamespace(
                        series_id=seed[0],
                        series_version=seed[1],
                        event_id=seed[2],
                        envelope_hash=typed_seed_hash,
                    ),
                )
                == 1
            )
        with psycopg.connect(dry) as mode:
            assert fence.enforce_lane(mode, run_id, publisher_event_only=True, interrupt_only=False)
            assert fence.enforce_lane(mode, run_id, publisher_event_only=False, interrupt_only=True)
            # An anchored Run cannot write an alternate unpinned receipt or
            # start a normal managed Worker which would evaluate current
            # Market state outside the Publisher receipt FIFO.
            with pytest.raises(store.Conflict, match="requires fenced receipt lane"):
                fence.enforce_lane(mode, run_id, publisher_event_only=False, interrupt_only=False)

        first = publish(1)
        # No receipt before the independent DRY_RUN Inbox COMMIT.
        with pytest.raises(store.Conflict, match="consumer checkpoint missing"):
            check(first)
        receive()
        with pytest.raises(store.Conflict, match="acknowledgement pending"):
            check(first)
        ack()
        assert check(first) == 2
        with psycopg.connect(dry) as mode, psycopg.connect(mr) as market:
            ingress.market_snapshot(market)
            with pytest.raises(store.Conflict, match="typed original hash"):
                fence.verify_next(
                    mode,
                    market,
                    run_id=run_id,
                    candidate=first,
                    envelope_hash="0" * 64,
                    previous=None,
                )
        # Privileged fixture tampering is detected before a new receipt.
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.publisher_capture_anchors SET anchor_hash=%s WHERE run_id=%s",
                ("0" * 64, run_id),
            )
        with pytest.raises(store.Conflict, match="genesis anchor integrity"):
            check(first)
        with psycopg.connect(dry) as mode:
            with pytest.raises(store.Conflict, match="genesis anchor integrity"):
                fence.enforce_lane(mode, run_id, publisher_event_only=False, interrupt_only=True)
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.publisher_capture_anchors SET anchor_hash=%s WHERE run_id=%s",
                (
                    fence.anchor_hash(
                        run_id, 1, seed[0], seed[1], seed[2], typed_seed_hash, proof_hash
                    ),
                    run_id,
                ),
            )
        assert check(first) == 2
        # A forged receipt cannot admit a Workflow event, even though Market
        # original and its durable Ack both still exist.
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            row = conn.execute(
                "SELECT receipt_hash FROM workflow.publisher_reference_inbox WHERE ordinal=2",
            ).fetchone()
            assert row is not None
            initial_hash = row[0]
            conn.execute(
                "UPDATE workflow.publisher_reference_inbox SET receipt_hash=%s WHERE ordinal=2",
                ("0" * 64,),
            )
        with pytest.raises(store.Conflict, match="receipt hash mismatch"):
            check(first)
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.publisher_reference_inbox SET receipt_hash=%s WHERE ordinal=2",
                (initial_hash,),
            )

        second = publish(2)
        receive()
        # An unacked receipt in an otherwise intact Inbox cannot capture.
        with pytest.raises(store.Conflict, match="acknowledgement pending"):
            check(second)
        # A previous event is no longer a valid *current* publisher head.
        with pytest.raises(store.Conflict, match="later unwitnessed"):
            check(first)
        ack()
        with pytest.raises(store.Conflict, match="first event missed genesis"):
            check(second)
        prior_first = SimpleNamespace(
            run_id="session77",
            ordinal=1,
            event_origin=SimpleNamespace(
                event_id=first[2],
                series_id=first[0],
                series_version=first[1],
                envelope_hash=None,
            ),
            group_event_origin=None,
            mixed_event_witness=None,
            multi_group_event_witness=None,
        )
        with psycopg.connect(mr) as market:
            original_first = market.execute(
                "SELECT envelope FROM market.publisher_journal_events WHERE ordinal=2"
            ).fetchone()
            assert original_first is not None
            prior_first.event_origin.envelope_hash = canonical_sha256(
                ObservationEvent.model_validate(original_first[0]).model_dump(mode="json")
            )
        assert check(second, prior_first) == 3

        third = publish(3)
        receive()
        ack()
        # A worker cannot jump over the second event from first to third.
        with pytest.raises(store.Conflict, match="missing intervening"):
            check(third, prior_first)
        wrong_run = SimpleNamespace(**{**vars(prior_first), "run_id": "other-run"})
        with pytest.raises(store.Conflict, match="incompatible prior"):
            check(third, wrong_run)
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "DELETE FROM market.publisher_reference_acks WHERE consumer=%s AND ordinal=3",
                (delivery.CONSUMER,),
            )
        with pytest.raises(store.Conflict, match="acknowledgement history gap"):
            check(third)

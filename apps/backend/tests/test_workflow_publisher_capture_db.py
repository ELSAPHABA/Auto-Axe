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
from test_workflow_db import IMAGE
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.market import Candidate
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_publisher_capture as fence
from autoaxe.infrastructure import workflow_publisher_delivery as delivery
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
                    (index,),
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
            with psycopg.connect(dry) as committed:
                saved = committed.execute(
                    "SELECT envelope_hash FROM workflow.publisher_reference_inbox "
                    "WHERE consumer=%s AND event_id=%s",
                    (delivery.CONSUMER, origin[2]),
                ).fetchone()
            witnessed_hash = str(saved[0]) if saved else "0" * 64
            with psycopg.connect(dry) as mode:
                with psycopg.connect(mr) as market:
                    ingress.market_snapshot(market)
                    return fence.verify_next(
                        mode,
                        market,
                        run_id="session77",
                        candidate=origin,
                        envelope_hash=witnessed_hash,
                        previous=previous,
                    )

        first = publish(1)
        # No receipt before the independent DRY_RUN Inbox COMMIT.
        with pytest.raises(store.Conflict, match="consumer checkpoint missing"):
            check(first)
        receive()
        with pytest.raises(store.Conflict, match="acknowledgement pending"):
            check(first)
        ack()
        assert check(first) == 1
        # A forged receipt cannot admit a Workflow event, even though Market
        # original and its durable Ack both still exist.
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            row = conn.execute(
                "SELECT receipt_hash FROM workflow.publisher_reference_inbox WHERE ordinal=1",
            ).fetchone()
            assert row is not None
            initial_hash = row[0]
            conn.execute(
                "UPDATE workflow.publisher_reference_inbox SET receipt_hash=%s WHERE ordinal=1",
                ("0" * 64,),
            )
        with pytest.raises(store.Conflict, match="receipt hash mismatch"):
            check(first)
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.publisher_reference_inbox SET receipt_hash=%s WHERE ordinal=1",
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
        assert check(second) == 2
        prior_first = SimpleNamespace(
            run_id="session77",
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
        with psycopg.connect(dry) as conn:
            prior_first.event_origin.envelope_hash = conn.execute(
                "SELECT envelope_hash FROM workflow.publisher_reference_inbox WHERE ordinal=1"
            ).fetchone()[0]
        assert check(second, prior_first) == 2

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
                "DELETE FROM market.publisher_reference_acks WHERE consumer=%s AND ordinal=2",
                (delivery.CONSUMER,),
            )
        with pytest.raises(store.Conflict, match="acknowledgement history gap"):
            check(third)

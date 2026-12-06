"""Session75 isolated PG17 consumer receipt durability, crash and ack tests.

Never contacts an external publisher: uses synthetic committed market Outbox.
The reference inbox is NOT an evaluated workflow or a trading authorization.
"""

import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from test_workflow_db import IMAGE
from test_workflow_intraday_market import NOW, REFERENCE, price
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.equity_price import SOURCE
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.workflow_publisher_delivery_cli import run_once
from autoaxe.infrastructure import workflow_publisher_delivery as delivery
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission


@pytest.mark.integration
def test_committed_reference_inbox_crashes_retries_and_acks_pg17(monkeypatch):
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

        mr, mw, dry = (
            dsn("autoaxe_market", "read"),
            dsn("autoaxe_market"),
            dsn("autoaxe_dry_run"),
        )
        args = (mr, dry, mw)
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                SOURCE,
                approved=True,
                evidence="disposable reference-only inbox",
                fetch=True,
                storage=True,
            )
            set_permission(
                conn,
                "yfinance",
                approved=True,
                evidence="disposable reference-only inbox",
                fetch=True,
                storage=True,
            )

        def publish(candidate: Candidate) -> None:
            with psycopg.connect(mw) as conn:
                _, _, inserted = ingest(conn, candidate)
                assert inserted

        def treasury(key: str, value: str) -> Candidate:
            stamp = NOW - timedelta(seconds=2)
            return Candidate("UST_10Y", key, value, stamp, stamp, stamp)

        def state() -> tuple[int, int, int, int]:
            with psycopg.connect(dry) as conn:
                received = conn.execute(
                    "SELECT received_ordinal FROM workflow.publisher_reference_checkpoint "
                    "WHERE consumer=%s",
                    (delivery.CONSUMER,),
                ).fetchone()
                inbox = conn.execute(
                    "SELECT count(*) FROM workflow.publisher_reference_inbox WHERE consumer=%s",
                    (delivery.CONSUMER,),
                ).fetchone()[0]
            with psycopg.connect(mw) as conn:
                acked = conn.execute(
                    "SELECT acknowledged_ordinal FROM market.publisher_reference_ack_checkpoint "
                    "WHERE consumer=%s",
                    (delivery.CONSUMER,),
                ).fetchone()
                acks = conn.execute(
                    "SELECT count(*) FROM market.publisher_reference_acks WHERE consumer=%s",
                    (delivery.CONSUMER,),
                ).fetchone()[0]
            return received[0] if received else 0, inbox, acked[0] if acked else 0, acks

        # Empty stream initializes only empty checkpoints.
        assert "reference_received=0" in run_once(*args)
        assert state() == (0, 0, 0, 0)

        publish(price("NVDA", "100", REFERENCE - timedelta(seconds=2)))
        publish(treasury("reference-one", "4.40"))

        # Crash before DRY_RUN commit: both inbox and checkpoint roll back.
        with pytest.raises(RuntimeError, match="crash-before-commit"):
            with psycopg.connect(mr) as market:
                with psycopg.connect(dry) as consumer:
                    got = delivery.receive(market, consumer)
                    assert (got.before, got.after) == (0, 2)
                    raise RuntimeError("crash-before-commit")
        assert state() == (0, 0, 0, 0)

        # Commit the reference but crash before Market acknowledgement.
        with psycopg.connect(mr) as market:
            with psycopg.connect(dry) as consumer:
                got = delivery.receive(market, consumer)
                assert (got.before, got.after) == (0, 2)
        assert state() == (2, 2, 0, 0)
        with psycopg.connect(dry) as consumer:
            for _, payload in consumer.execute(
                "SELECT ordinal,receipt_hash FROM workflow.publisher_reference_inbox "
                "ORDER BY ordinal"
            ).fetchall():
                assert len(payload) == 64
        assert "durable_ack=2" in run_once(*args)
        assert state() == (2, 2, 2, 2)
        assert "durable_ack=0" in run_once(*args)
        assert state() == (2, 2, 2, 2)

        # One item at a time, including a duplicate caller after ack COMMIT.
        publish(treasury("reference-two", "4.41"))
        publish(price("NVDA", "101", REFERENCE - timedelta(seconds=1)))
        assert "reference_received=1" in run_once(*args, limit=1)
        assert state() == (3, 3, 3, 3)
        assert "reference_received=1" in run_once(*args, limit=1)
        assert state() == (4, 4, 4, 4)
        assert "reference_received=0" in run_once(*args)

        # Concurrent workers lock one DRY_RUN consumer checkpoint; each
        # source is durably stored and acknowledged once.
        publish(treasury("reference-three", "4.42"))
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: run_once(*args), range(2)))
        assert sum("reference_received=1" in reply for reply in replies) == 1
        assert state() == (5, 5, 5, 5)

        publish(treasury("reference-four", "4.43"))
        with psycopg.connect(mr) as market:
            with psycopg.connect(dry) as consumer:
                assert delivery.receive(market, consumer).after == 6
        assert state() == (6, 6, 5, 5)

        # A forged DRY_RUN receipt hash cannot be acknowledged. The Market
        # checkpoint does not advance and retry is possible after repair.
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            prior_hash = conn.execute(
                "SELECT receipt_hash FROM workflow.publisher_reference_inbox "
                "WHERE consumer=%s AND ordinal=6",
                (delivery.CONSUMER,),
            ).fetchone()[0]
            conn.execute(
                "UPDATE workflow.publisher_reference_inbox SET receipt_hash=%s "
                "WHERE consumer=%s AND ordinal=6",
                ("0" * 64, delivery.CONSUMER),
            )
        with pytest.raises(store.Conflict, match="receipt mismatch"):
            with psycopg.connect(dry) as committed:
                with psycopg.connect(mw) as publisher:
                    delivery.acknowledge(committed, publisher)
        assert state() == (6, 6, 5, 5)
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as conn:
            conn.execute(
                "UPDATE workflow.publisher_reference_inbox SET receipt_hash=%s "
                "WHERE consumer=%s AND ordinal=6",
                (prior_hash, delivery.CONSUMER),
            )
        assert "durable_ack=1" in run_once(*args)
        assert state() == (6, 6, 6, 6)

        # A privileged Outbox deletion leaves publisher journal ordinal
        # present but blocks any future DRY_RUN checkpoint advance.
        publish(treasury("reference-five", "4.44"))
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            last_id = conn.execute(
                "SELECT o.event_id FROM ops.outbox o "
                "JOIN market.publisher_journal j ON j.event_id=o.event_id "
                "WHERE j.ordinal=7"
            ).fetchone()[0]
            conn.execute("DELETE FROM ops.outbox WHERE event_id=%s", (last_id,))
        with pytest.raises(store.Conflict, match="head missing original"):
            run_once(*args)
        assert state() == (6, 6, 6, 6)

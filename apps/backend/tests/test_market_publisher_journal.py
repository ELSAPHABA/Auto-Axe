"""Session74: committed publisher order, rollback and concurrent source fencing."""

import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.errors import CheckViolation, InsufficientPrivilege
from psycopg.types.json import Jsonb
from test_workflow_db import IMAGE
from test_workflow_intraday_market import NOW, REFERENCE, price
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.equity_price import SOURCE
from autoaxe.domain.market import Candidate
from autoaxe.infrastructure import market_publisher_journal as journal
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.workflow_market_ingress import market_snapshot


def scalar(key: str, value: str) -> Candidate:
    at = NOW - timedelta(seconds=2)
    return Candidate("UST_10Y", key, value, at, at, at)


@pytest.mark.integration
def test_publisher_journal_serializes_commits_and_preserves_gaps_pg17(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = {"host": pg.get_container_host_ip(), "port": pg.get_exposed_port(5432)}
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(role: str) -> str:
            user = "autoaxe_market_" + role
            return psycopg.conninfo.make_conninfo(
                **opts, dbname="autoaxe_market", user=user, password=passwords[user]
            )

        writer, reader = dsn("runtime"), dsn("read")
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c,
                SOURCE,
                approved=True,
                evidence="publisher-journal-disposable",
                fetch=True,
                storage=True,
            )
            set_permission(
                c,
                "yfinance",
                approved=True,
                evidence="publisher-journal-disposable",
                fetch=True,
                storage=True,
            )

        def publish(candidate: Candidate) -> tuple[str, int, bool]:
            with psycopg.connect(writer) as conn:
                return ingest(conn, candidate)

        def read(after: int = 0) -> journal.PublisherBatch:
            with psycopg.connect(reader) as conn:
                market_snapshot(conn)
                return journal.read_committed(conn, after=after)

        initial = read()
        assert initial.head_ordinal == 0 and initial.entries == ()
        first = price("NVDA", "100", REFERENCE - timedelta(seconds=2))
        second = scalar("publisher-serial-one", "4.4")
        oid, _, inserted = publish(first)
        assert inserted
        _, _, inserted = publish(second)
        assert inserted
        batch = read()
        assert batch.head_ordinal == 2
        assert [(r.ordinal, r.series_id, r.series_version) for r in batch.entries] == [
            (1, "NVDA_REGULAR_PRICE", 1),
            (2, "UST_10Y", 1),
        ]
        assert all(len(r.envelope_hash) == 64 for r in batch.entries)
        assert read(after=2).entries == ()
        with pytest.raises(ValueError, match="out of bounds"):
            with psycopg.connect(reader) as conn:
                journal.read_committed(conn, after=0, limit=journal.MAX_BATCH + 1)
        with pytest.raises(Exception, match="cursor ahead"):
            read(after=3)

        old_oid, old_revision, inserted = publish(first)
        assert (old_oid, old_revision, inserted) == (oid, 1, False)
        assert read().head_ordinal == 2  # exact duplicate has no event

        # A staged observation+outbox+counter+journal is one transaction.
        with psycopg.connect(writer) as conn:
            _, _, inserted = ingest(conn, scalar("publisher-rolled-back", "4.5"))
            assert inserted
            conn.rollback()
        assert read().head_ordinal == 2
        publish(scalar("publisher-after-rollback", "4.6"))
        assert [(r.ordinal, r.series_version) for r in read(after=2).entries] == [(3, 2)]

        # Different source producers can execute simultaneously. The first
        # already owns the transactional counter row when the second enters.
        staged = threading.Event()
        entered_second = threading.Event()
        release_first = threading.Event()
        committed = []

        def slow_price() -> None:
            with psycopg.connect(writer) as conn:
                ingest(conn, price("NVDA", "102", REFERENCE - timedelta(seconds=1)))
                staged.set()
                if not release_first.wait(15):
                    raise AssertionError("writer fence was not released")
            committed.append("price")

        def following_scalar() -> None:
            if not staged.wait(15):
                raise AssertionError("first writer never entered publisher")
            entered_second.set()
            publish(scalar("publisher-concurrent-source", "4.7"))
            committed.append("scalar")

        with ThreadPoolExecutor(max_workers=2) as pool:
            future_first = pool.submit(slow_price)
            assert staged.wait(15)
            future_second = pool.submit(following_scalar)
            assert entered_second.wait(15)
            # The two observations use different source locks. Only the
            # publisher journal row must force their eventual commit order.
            try:
                time.sleep(0.2)
                assert not future_second.done()
                assert read().head_ordinal == 3  # uncommitted #4 invisible
            finally:
                release_first.set()
            future_first.result(timeout=20)
            future_second.result(timeout=20)
        # Threads can resume and append to this Python list in either order
        # *after* their DB transactions have committed. Publisher commit
        # order is proven by the journal ordinal assertions below, not by
        # thread scheduling of this non-transactional diagnostic list.
        assert sorted(committed) == ["price", "scalar"]
        assert [(r.ordinal, r.series_id) for r in read(after=3).entries] == [
            (4, "NVDA_REGULAR_PRICE"),
            (5, "UST_10Y"),
        ]

        # Source-only read role cannot forge journal or counter state.
        with psycopg.connect(reader) as conn:
            with pytest.raises(InsufficientPrivilege):
                conn.execute(
                    "UPDATE market.publisher_commit_counter SET last_ordinal=99 "
                    "WHERE stream_id='market.observation.recorded'"
                )
            conn.rollback()
            with pytest.raises(InsufficientPrivilege):
                conn.execute("UPDATE market.publisher_journal SET ordinal=99 WHERE ordinal=1")
            conn.rollback()

        # A forged observation outbox insertion (outside ingest) cannot
        # bypass the trigger's identity/atomic-journal requirement.
        with psycopg.connect(writer) as conn:
            with pytest.raises(CheckViolation):
                conn.execute(
                    "INSERT INTO ops.outbox"
                    "(event_id,event_type,schema_version,origin_db,aggregate_type,"
                    "aggregate_id,aggregate_version,envelope) "
                    "VALUES (%s,'market.observation.recorded',1,"
                    "'autoaxe_market','market_series','NVDA_REGULAR_PRICE',999,%s)",
                    (str(uuid4()), Jsonb({})),
                )
            conn.rollback()
        assert read().head_ordinal == 5

        # Detect the historical publisher original being altered even if
        # the ordinal row and its event ID remain in place.
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            original = conn.execute(
                "SELECT envelope FROM ops.outbox WHERE event_id=%s",
                (batch.entries[0].event_id,),
            ).fetchone()[0]
            conn.execute(
                "UPDATE ops.outbox SET envelope=jsonb_set(envelope,"
                "'{payload,revision}',to_jsonb(999::integer)) WHERE event_id=%s",
                (batch.entries[0].event_id,),
            )
        with pytest.raises(Exception, match="original event binding"):
            read()
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "UPDATE ops.outbox SET envelope=%s WHERE event_id=%s",
                (Jsonb(original), batch.entries[0].event_id),
            )
        assert len(read().entries) == 5
        # The journal retains a reference even if a privileged test/admin
        # intentionally deletes the most recent original Outbox event.
        # No foreign-key cascade may silently erase evidence of this gap.
        last_id = read().entries[-1].event_id
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute("DELETE FROM ops.outbox WHERE event_id=%s", (last_id,))
        with pytest.raises(store.Conflict, match="missing tail original"):
            read()

"""Opt-in real Chromium/HTTPS/PG17 mixed SSE invalidation and authority recovery.

Only the delivery of a real manual REST response is held by the browser script.
Writes, reviews, version tracking, permission failure and recovery use PostgreSQL.
"""

import os
import secrets
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import BoundedSemaphore

import psycopg
import pytest
from r15_selection_browser import selection_browser
from test_r15_typed_manual import csv_text, records
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import authorized_dashboard as live
from autoaxe.adapters.manual import manual_candidates
from autoaxe.domain.market import Candidate
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, review_manual, set_permission
from autoaxe.infrastructure.sessions import create_session, digest, revoke

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
MANUAL = "EARNINGS_CONSENSUS"
SERIES = (MANUAL, "VIX")
REVIEWER = "fixture-independent-reviewer"
EVIDENCE = "disposable SSE browser fixture"


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_R15_SSE_BROWSER") != "1",
    reason="explicit disposable SSE browser opt-in",
)
def test_pg17_browser_delayed_mixed_invalidation_and_authority_recovery(monkeypatch, tmp_path):
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    issuer = "https://idp.example.test/realms/fixture"
    owner = issuer + "|sse-browser-owner"
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
    monkeypatch.setattr(live, "_connections", BoundedSemaphore(8))

    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **address, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, suffix):
            role = f"{db}_{suffix}"
            return psycopg.conninfo.make_conninfo(
                **address, dbname=db, user=role, password=passwords[role]
            )

        market = dsn("autoaxe_market", "runtime")
        reader = dsn("autoaxe_market", "read")
        app = dsn("autoaxe_app", "runtime")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            for source in ("yfinance", "manual:" + MANUAL):
                set_permission(
                    conn,
                    source,
                    approved=True,
                    fetch=True,
                    storage=True,
                    evidence=EVIDENCE,
                    redistribution=False,
                    trading=False,
                )
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (owner,),
            )
        with psycopg.connect(app) as conn:
            now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            session, _ = create_session(conn, owner, issuer, now + timedelta(hours=1))
        # Fixed event time keeps every revision on the same source event and
        # avoids a TTL transition introducing an unrelated refresh.
        stamp = min(now, datetime.now(UTC)) - timedelta(minutes=1)
        initial_details = records()[MANUAL]
        expected = {}

        def commit(version):
            details = {**initial_details, "forecast_eps": f"{version}.25"}
            scalar = Candidate(
                "VIX", "sse-browser-fixture", f"{20 + version}.25", stamp, stamp, stamp
            )
            (manual,) = manual_candidates(csv_text({MANUAL: details}, stamp))
            # Both appends and the independent review must become visible in
            # one transaction, not a scalar update followed by a review.
            with psycopg.connect(market) as conn:
                conn.execute("SET LOCAL statement_timeout='10s'")
                for candidate in (scalar, manual):
                    oid, revision, inserted = ingest(conn, candidate)
                    assert (revision, inserted) == (version, True)
                    assert ingest(conn, candidate) == (oid, version, False)
                    expected[candidate.series_id, version] = (oid, candidate)
                    if candidate.series_id == MANUAL:
                        review_manual(conn, oid, REVIEWER, "checked", EVIDENCE)
            audit(version)
            print(f"R15_SSE_BROWSER_COMMITTED version={version}", flush=True)

        def audit(version):
            # Use the independent writer, including while the reader cannot
            # connect. Check committed identities, revisions, payload and outbox.
            with psycopg.connect(market) as conn:
                assert dict(
                    conn.execute(
                        "SELECT series_id,version FROM market.series_versions "
                        "WHERE series_id=ANY(%s)",
                        (list(SERIES),),
                    ).fetchall()
                ) == dict.fromkeys(SERIES, version)
                rows = conn.execute(
                    "SELECT o.series_id,o.series_version,o.revision,e.revision,"
                    "o.observation_id::text,o.source_event_key,o.value,o.quality,"
                    "o.metadata,r.status,r.reviewer,r.reason,r.reviewed_at,o.ingested_at "
                    "FROM market.observations o JOIN market.source_events e "
                    "USING(observation_id,partition_at) "
                    "LEFT JOIN market.manual_reviews r USING(observation_id) "
                    "WHERE o.series_id=ANY(%s) ORDER BY o.series_id,o.series_version",
                    (list(SERIES),),
                ).fetchall()
                assert [(r[0], r[1]) for r in rows] == [
                    (sid, rev) for sid in SERIES for rev in range(1, version + 1)
                ]
                for (
                    sid,
                    rev,
                    obs_rev,
                    event_rev,
                    oid,
                    key,
                    value,
                    quality,
                    metadata,
                    status,
                    reviewer,
                    reason,
                    reviewed,
                    ingested,
                ) in rows:
                    expected_oid, candidate = expected[sid, rev]
                    assert (obs_rev, event_rev, oid, key) == (rev, rev, expected_oid, candidate.key)
                    assert quality == candidate.quality.value and metadata == candidate.metadata
                    if sid == MANUAL:
                        assert value is None
                        assert metadata["manual_details"]["forecast_eps"] == f"{rev}.25"
                        assert (status, reviewer, reason) == ("checked", REVIEWER, EVIDENCE)
                        assert reviewed >= ingested
                    else:
                        assert value == Decimal(candidate.value)
                        assert (status, reviewer, reason, reviewed) == (None, None, None, None)
                outbox = conn.execute(
                    "SELECT aggregate_id,aggregate_version,event_type,schema_version,envelope "
                    "FROM ops.outbox WHERE aggregate_type='market_series' "
                    "AND aggregate_id=ANY(%s) ORDER BY aggregate_id,aggregate_version",
                    (list(SERIES),),
                ).fetchall()
                assert [(r[0], r[1]) for r in outbox] == [(r[0], r[1]) for r in rows]
                for sid, rev, event_type, schema, envelope in outbox:
                    oid, candidate = expected[sid, rev]
                    assert event_type == "market.observation.recorded" and schema == 1
                    assert envelope["aggregate_id"] == sid
                    assert envelope["aggregate_version"] == rev
                    assert envelope["payload"] == {
                        "observation_id": oid,
                        "revision": rev,
                        "quality": candidate.quality.value,
                    }
                assert dict(
                    conn.execute(
                        "SELECT series_id,aggregate_version FROM market.latest_observations "
                        "WHERE series_id=ANY(%s)",
                        (list(SERIES),),
                    ).fetchall()
                ) == dict.fromkeys(SERIES, version)

        @contextmanager
        def interrupt_reader():
            # Only this disposable DB's reader role loses CONNECT. Keep a
            # live probe to demonstrate actual backend termination, regardless
            # of whether a browser poll holds a connection at this instant.
            with (
                psycopg.connect(reader, autocommit=True) as probe,
                psycopg.connect(admin, autocommit=True) as control,
            ):
                assert probe.execute("SELECT current_database(),current_user").fetchone() == (
                    "autoaxe_market",
                    "autoaxe_market_read",
                )
                control.execute(
                    "REVOKE CONNECT ON DATABASE autoaxe_market FROM autoaxe_market_read"
                )
                try:
                    assert control.execute(
                        "SELECT has_database_privilege("
                        "'autoaxe_market_read','autoaxe_market','CONNECT')"
                    ).fetchone() == (False,)
                    terminated = control.execute(
                        "SELECT pg_terminate_backend(pid,3000) FROM pg_stat_activity "
                        "WHERE datname='autoaxe_market' AND usename='autoaxe_market_read'"
                    ).fetchall()
                    assert terminated and all(row[0] for row in terminated)
                    with pytest.raises(psycopg.OperationalError):
                        probe.execute("SELECT 1")
                    with pytest.raises(psycopg.OperationalError):
                        with psycopg.connect(reader, connect_timeout=3):
                            pass
                    print(f"R15_SSE_BROWSER_READER_FAULT terminated={len(terminated)}", flush=True)
                    yield
                finally:
                    control.execute(
                        "GRANT CONNECT ON DATABASE autoaxe_market TO autoaxe_market_read"
                    )
                with psycopg.connect(reader, connect_timeout=3) as restored:
                    assert restored.execute("SELECT 1").fetchone() == (1,)

        commit(1)
        with selection_browser(
            monkeypatch,
            tmp_path,
            session,
            label="SSE",
            script="r15-sse-recovery.mjs",
            stage_timeout=60,
        ) as check:
            check("BASELINE", [])
            commit(2)
            check("HOLD", [], invalidations=[("VIX", 2), (MANUAL, 2)])
            commit(3)
            check("RELEASE", [], invalidations=[("VIX", 3), (MANUAL, 3)])
            commit(4)
            check("HOLD_FAULT", [], invalidations=[("VIX", 4), (MANUAL, 4)])
            with interrupt_reader():
                check("FAULT", [], resync="authority_unavailable")
                commit(5)
            check("RECOVER", [])
            with psycopg.connect(app) as conn:
                revoke(conn, session)
            check("REVOKE", [], resync="authority_unavailable")

        audit(5)
        with psycopg.connect(app) as conn:
            assert conn.execute(
                "SELECT revoked_at IS NOT NULL FROM identity.web_sessions WHERE session_hash=%s",
                (digest(session),),
            ).fetchone() == (True,)
        deadline = time.monotonic() + 12
        while True:
            permits = 0
            while live._connections.acquire(blocking=False):
                permits += 1
            for _ in range(permits):
                live._connections.release()
            with psycopg.connect(admin, autocommit=True) as conn:
                remaining = conn.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE usename=ANY(%s)",
                    (["autoaxe_market_read", "autoaxe_market_runtime", "autoaxe_app_runtime"],),
                ).fetchone()[0]
            if permits == 8 and remaining == 0:
                break
            assert time.monotonic() < deadline, (permits, remaining)
            time.sleep(0.1)
        print("R15_SSE_BROWSER_DB_API_BROWSER_PASS permits=8 runtime_connections=0", flush=True)

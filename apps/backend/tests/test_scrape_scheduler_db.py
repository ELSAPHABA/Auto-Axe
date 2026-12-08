"""Real PostgreSQL tests; no provider requests and no real adapter grants."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg.errors import InsufficientPrivilege, ReadOnlySqlTransaction
from psycopg.types.json import Jsonb
from sqlalchemy import create_engine
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_cnn import read_cnn_graphs
from autoaxe.application.scrape_broker import (
    SERIES,
    archive_needed,
    claim,
    complete,
    fail,
    heartbeat,
    promote_reviewed,
    schedule_due,
    submit,
)
from autoaxe.domain.catalog import catalog
from autoaxe.domain.market import Candidate, Quality
from autoaxe.entrypoints.fedwatch_status import status as fedwatch_status
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import (
    PermissionDenied,
    gate,
    ingest,
    set_permission,
    two_year_usable,
)

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"


@pytest.mark.integration
def test_generic_scheduler_and_review_fences(monkeypatch, cnn_details):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    secret = secrets.token_urlsafe(24)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secret, dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")
        # Reconstruct the prior v1 catalog in this disposable database and
        # exercise the actual incremental Alembic upgrade, not just fresh seed.
        engine = create_engine(
            "postgresql+psycopg://",
            creator=lambda: psycopg.connect(admin, dbname="autoaxe_market"),
        )
        try:
            with engine.begin() as migration:
                # provision() already migrated this disposable DB through
                # HEAD. This fixture rewinds only the DRAM catalog rows to
                # exercise the real 0065 incremental upgrade; newer schema
                # objects (e.g. 0068 publisher journal) remain installed.
                # Save the true head and replay ONLY 0065 before restoring
                # its Alembic marker, never re-run later CREATE TABLE DDL.
                installed_head = migration.exec_driver_sql(
                    "SELECT version_num FROM ops.alembic_version"
                ).scalar_one()
                migration.exec_driver_sql("""
                    INSERT INTO catalog.instrument_mappings
                    SELECT series_id,1,definition || jsonb_build_object(
                        'unit','unverified','currency',NULL,'mapping_version',1)
                    FROM catalog.instrument_mappings
                    WHERE mapping_version=2 AND series_id IN (
                        'DRAM_DDR5_UDIMM_AUTO','DRAM_DDR5_RDIMM_AUTO');
                    DELETE FROM catalog.instrument_mappings WHERE mapping_version=2
                        AND series_id IN ('DRAM_DDR5_UDIMM_AUTO','DRAM_DDR5_RDIMM_AUTO');
                    UPDATE catalog.instruments SET currency=NULL
                        WHERE provider='dramexchange';
                    UPDATE catalog.series SET unit='unverified',mapping_version=1
                        WHERE source_id='dramexchange';
                    UPDATE ops.alembic_version SET version_num='0064_fedwatch_capture_budget';
                """)
                config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
                config.attributes["connection"] = migration
                command.upgrade(config, "0065_dram_usd_module")
                command.stamp(config, installed_head)
                assert (
                    migration.exec_driver_sql(
                        "SELECT version_num FROM ops.alembic_version"
                    ).scalar_one()
                    == installed_head
                )
                assert (
                    migration.exec_driver_sql(
                        "SELECT count(*) FROM catalog.instrument_mappings "
                        "WHERE series_id IN ('DRAM_DDR5_UDIMM_AUTO','DRAM_DDR5_RDIMM_AUTO') "
                        "AND mapping_version=1 "
                        "AND definition->>'unit'='unverified'"
                    ).scalar_one()
                    == 2
                )
                assert (
                    migration.exec_driver_sql(
                        "SELECT count(*) FROM catalog.series s JOIN catalog.instruments i "
                        "USING(instrument_id) JOIN catalog.instrument_mappings m "
                        "ON m.series_id=s.series_id AND m.mapping_version=s.mapping_version "
                        "WHERE s.source_id='dramexchange' AND s.mapping_version=2 "
                        "AND s.unit='USD/module' AND i.currency='USD' "
                        "AND m.definition->>'unit'='USD/module' AND m.definition->>'currency'='USD'"
                    ).scalar_one()
                    == 2
                )
                assert (
                    migration.exec_driver_sql(
                        "SELECT permission_status FROM catalog.source_registry "
                        "WHERE source_id='dramexchange'"
                    ).scalar_one()
                    == "unverified"
                )
        finally:
            engine.dispose()
        market = psycopg.conninfo.make_conninfo(
            **opts,
            dbname="autoaxe_market",
            user="autoaxe_market_runtime",
            password=passwords["autoaxe_market_runtime"],
        )

        def configure_fixture_source(source, *, adapter=True, trading=False):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    source,
                    approved=True,
                    evidence="synthetic permission test only",
                    fetch=True,
                    storage=True,
                    trading=trading,
                )
                version = conn.execute(
                    "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                    (source,),
                ).fetchone()[0]
                if adapter:
                    conn.execute(
                        """INSERT INTO ops.scrape_adapter_grants
                        (source_id,permission_version,adapter_version,schema_version,mapping_versions,interval_seconds,evidence_ref)
                        VALUES (%s,%s,1,1,%s,%s,'synthetic DOM contract test only')""",
                        (
                            source,
                            version,
                            Jsonb({sid: catalog()[sid].mapping_version for sid in SERIES[source]}),
                            86400
                            if source == "dramexchange"
                            else 900
                            if source == "cme_fedwatch"
                            else 3600
                            if source == "cme_fedwatch_archive"
                            else 300,
                        ),
                    )
                return version

        def tick(source):
            with psycopg.connect(market) as conn:
                return schedule_due(conn, source)

        def report():
            with psycopg.connect(market) as conn:
                result = fedwatch_status(conn)
                assert conn.execute("SHOW transaction_read_only").fetchone() == ("on",)
                return result

        def lease(source):
            with psycopg.connect(market) as conn:
                item = claim(conn, source=source, scheduled_only=True)
                assert item is not None
                return item

        def reset_due(source):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.scrape_schedule SET next_due_at=clock_timestamp()"
                    "-interval '1 second' "
                    "WHERE source_id=%s",
                    (source,),
                )

        def quarantine(item, candidates):
            with psycopg.connect(market) as conn:
                assert (
                    complete(
                        conn, item.job_id, item.source_id, item.lease_token, item.nonce, candidates
                    )
                    == "quarantined"
                )

        def review(item, units, *, hash_override=None, decision="checked"):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                # Keep synthetic review times at or before both clocks.
                # Production rejects future host timestamps, while the BFF
                # reads point-in-time history using the database clock.
                db_now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
                reviewed_at = min(db_now, datetime.now(UTC))
                conn.execute(
                    "UPDATE ops.scrape_results SET submitted_at=%s WHERE job_id=%s",
                    (reviewed_at - timedelta(seconds=1), item.job_id),
                )
                result_hash = conn.execute(
                    "SELECT result_hash FROM ops.scrape_results WHERE job_id=%s", (item.job_id,)
                ).fetchone()[0]
                conn.execute(
                    """INSERT INTO ops.scrape_reviews
                    (job_id,result_hash,decision,reviewer_ref,evidence_ref,units,reviewed_at)
                    VALUES (%s,%s,%s,'synthetic reviewer','synthetic evidence',%s,%s)""",
                    (
                        item.job_id,
                        hash_override or result_hash,
                        decision,
                        Jsonb(units),
                        reviewed_at,
                    ),
                )

        from autoaxe.adapters.authorized_market_api import fedwatch_view
        from autoaxe.infrastructure.authorized_market import authorized_observations

        assert tick("cme_fedwatch") == "blocked"
        assert tick("cme_fedwatch_archive") == "blocked"
        unavailable = report()
        assert unavailable["fallback_needed_by_primary"]
        assert unavailable["capture_window_24h"]["remaining"] == 4
        assert not any(item["scheduler_ready"] for item in unavailable["sources"])
        with psycopg.connect(market) as conn:
            fedwatch_status(conn)
            with pytest.raises(ReadOnlySqlTransaction):
                conn.execute("UPDATE ops.scrape_jobs SET status='revoked' WHERE false")
        configure_fixture_source("cme_fedwatch")
        configure_fixture_source("cme_fedwatch_archive")
        assert report()["sources"][0]["interval_seconds"] == 6 * 3600
        assert tick("cme_fedwatch_archive") == "not_due"
        assert tick("cme_fedwatch") == "scheduled"
        fw = lease("cme_fedwatch")
        date = (datetime.now(UTC) + timedelta(days=10)).date().isoformat()
        candidate = {
            "series_id": "US_FED_RATE_PROBABILITY",
            "value": "7",
            "source_event_at": None,
            "quality": "manual_review_required",
            "automated_trading_allowed": False,
            "details": {
                "captured_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
                "current_lower_bp": 375,
                "current_upper_bp": 400,
                "meetings": [
                    {
                        "meeting_date": date,
                        "probabilities": [
                            {"lower_bp": 350, "upper_bp": 375, "probability": "45"},
                            {"lower_bp": 375, "upper_bp": 400, "probability": "48"},
                            {"lower_bp": 400, "upper_bp": 425, "probability": "7"},
                        ],
                    }
                ],
            },
        }
        with psycopg.connect(market) as conn:
            with pytest.raises(ValueError, match="probability mismatch"):
                complete(
                    conn,
                    fw.job_id,
                    fw.source_id,
                    fw.lease_token,
                    fw.nonce,
                    [{**candidate, "value": "8"}],
                )
            with pytest.raises(PermissionDenied):
                gate(conn, candidate["series_id"], "trading")
        quarantine(fw, [candidate])
        pending = report()["sources"][0]
        assert pending["latest_job"]["status"] == "quarantined"
        assert pending["latest_job"]["result_sha256"]
        assert pending["latest_checked_receipt"] is None
        review(fw, {candidate["series_id"]: "percent"})
        with psycopg.connect(market) as conn:
            assert promote_reviewed(conn, fw.job_id) == "promoted"
            assert promote_reviewed(conn, fw.job_id) == "duplicate"
        primary = report()
        assert not primary["fallback_needed_by_primary"]
        assert primary["sources"][0]["latest_checked_receipt"]["integrity_verified"]
        # Independently demonstrate that a checked status cannot mask an
        # invalid promotion receipt. Only the disposable DB admin does this.
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            receipt_ids = conn.execute(
                "SELECT observation_ids FROM ops.scrape_promotions WHERE job_id=%s",
                (fw.job_id,),
            ).fetchone()[0]
            conn.execute(
                "UPDATE ops.scrape_promotions SET observation_ids='[]'::jsonb WHERE job_id=%s",
                (fw.job_id,),
            )
        assert not report()["sources"][0]["latest_checked_receipt"]["integrity_verified"]
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "UPDATE ops.scrape_promotions SET observation_ids=%s WHERE job_id=%s",
                (Jsonb(receipt_ids), fw.job_id),
            )
        read_dsn = psycopg.conninfo.make_conninfo(
            **opts,
            dbname="autoaxe_market",
            user="autoaxe_market_read",
            password=passwords["autoaxe_market_read"],
        )
        with psycopg.connect(read_dsn) as conn:
            cutoff = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            with pytest.raises(PermissionDenied):
                authorized_observations(conn, series_id=candidate["series_id"], cutoff=cutoff)
            rows = authorized_observations(
                conn,
                series_id=candidate["series_id"],
                cutoff=cutoff,
                private_use=True,
            )
            assert len(rows) == 1
            assert fedwatch_view(rows[0]).meetings[0].hike == "7"
            assert fedwatch_view(rows[0]).captured_at == datetime.fromisoformat(
                candidate["details"]["captured_at"]
            )
            assert rows[0]["source_event_at"] is None
        # Exercise actual failure reporting, not merely unavailable permission.
        reset_due("cme_fedwatch")
        assert tick("cme_fedwatch") == "scheduled"
        failed_fw = lease("cme_fedwatch")
        with psycopg.connect(market) as conn:
            assert (
                fail(
                    conn,
                    failed_fw.job_id,
                    failed_fw.source_id,
                    failed_fw.lease_token,
                    failed_fw.nonce,
                    reason="http",
                    http_status=429,
                    retry_header="1800",
                )
                == "failed"
            )
        assert tick("cme_fedwatch") == "blocked"
        failure = report()
        assert failure["fallback_needed_by_primary"]
        assert not failure["sources"][0]["scheduler_ready"]
        assert failure["sources"][0]["latest_job"]["status"] == "failed"
        assert failure["sources"][0]["latest_checked_receipt"]["integrity_verified"]
        assert tick("cme_fedwatch_archive") == "scheduled"
        archived = lease("cme_fedwatch_archive")
        archive_sid = "US_FED_RATE_PROBABILITY_ARCHIVE"
        snapshot = (datetime.now(UTC).date() - timedelta(days=1)).isoformat()
        archive_candidate = {
            **candidate,
            "series_id": archive_sid,
            "details": {
                **{k: v for k, v in candidate["details"].items() if k != "captured_at"},
                "snapshot_date": snapshot,
                "archive_format": "csv",
            },
        }
        # The independently rounded historical CSV may total 100.1%.
        archive_candidate["details"]["meetings"] = [
            {
                **candidate["details"]["meetings"][0],
                "probabilities": [
                    {
                        **candidate["details"]["meetings"][0]["probabilities"][0],
                        "probability": "45.1",
                    },
                    *candidate["details"]["meetings"][0]["probabilities"][1:],
                ],
            }
        ]
        quarantine(archived, [archive_candidate])
        review(archived, {archive_sid: "percent"})
        with psycopg.connect(market) as conn:
            assert promote_reviewed(conn, archived.job_id) == "promoted"
            assert promote_reviewed(conn, archived.job_id) == "duplicate"
            with pytest.raises(PermissionDenied):
                gate(conn, archive_sid, "trading")
        archived_status = report()["sources"][1]
        assert archived_status["latest_checked_receipt"]["integrity_verified"]
        with psycopg.connect(read_dsn) as conn:
            cutoff = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            assert (
                len(
                    authorized_observations(
                        conn,
                        series_id=candidate["series_id"],
                        cutoff=cutoff,
                        private_use=True,
                    )
                )
                == 1
            )
            with pytest.raises(PermissionDenied):
                authorized_observations(conn, series_id=archive_sid, cutoff=cutoff)
            archived_rows = authorized_observations(
                conn, series_id=archive_sid, cutoff=cutoff, private_use=True
            )
            assert len(archived_rows) == 1
            view = fedwatch_view(archived_rows[0])
            assert str(view.snapshot_date) == snapshot
            assert view.archive_format == "csv"
            assert view.meetings[0].hike == "7"

        # Simulate elapsed cooldown only in the disposable test database.
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "UPDATE ops.poll_circuits SET retry_at=clock_timestamp()-interval '1 second' "
                "WHERE source_id='cme_fedwatch'"
            )
        reset_due("cme_fedwatch")
        assert tick("cme_fedwatch") == "scheduled"
        # A queued retry must not hide the last failed collection.
        with psycopg.connect(market) as conn:
            assert archive_needed(conn)
        recovered_fw = lease("cme_fedwatch")
        with psycopg.connect(market) as conn:
            assert archive_needed(conn)
        older = {
            **candidate,
            "details": {
                **candidate["details"],
                "captured_at": (
                    datetime.fromisoformat(candidate["details"]["captured_at"])
                    - timedelta(minutes=5)
                ).isoformat(),
            },
        }
        quarantine(recovered_fw, [older])
        with psycopg.connect(market) as conn:
            assert archive_needed(conn)
            assert conn.execute(
                "SELECT status,reason FROM ops.collector_health WHERE series_id=%s",
                (candidate["series_id"],),
            ).fetchone() == ("unknown", "scrape_recovery_review_pending")
        reset_due("cme_fedwatch_archive")
        assert tick("cme_fedwatch_archive") == "scheduled"
        in_flight_archive = lease("cme_fedwatch_archive")
        review(recovered_fw, {candidate["series_id"]: "percent"})
        with psycopg.connect(market) as conn:
            assert promote_reviewed(conn, recovered_fw.job_id) == "promoted"
        with psycopg.connect(read_dsn) as conn:
            rows = authorized_observations(
                conn,
                series_id=candidate["series_id"],
                cutoff=conn.execute("SELECT clock_timestamp()").fetchone()[0],
                private_use=True,
            )
            assert len(rows) == 2
            assert rows[0]["metadata"]["fedwatch"] == candidate["details"]
            assert rows[1]["metadata"]["fedwatch"] == older["details"]
            assert rows[0]["received_at"] < rows[1]["received_at"]
        with psycopg.connect(market) as conn:
            with pytest.raises(PermissionDenied, match="primary FedWatch recovered"):
                complete(
                    conn,
                    in_flight_archive.job_id,
                    in_flight_archive.source_id,
                    in_flight_archive.lease_token,
                    in_flight_archive.nonce,
                    [archive_candidate],
                )
        with psycopg.connect(market) as conn:
            assert not heartbeat(
                conn,
                in_flight_archive.job_id,
                in_flight_archive.lease_token,
                in_flight_archive.nonce,
            )
        reset_due("cme_fedwatch_archive")
        assert tick("cme_fedwatch_archive") == "not_due"
        # A missed scheduling window is an outage even with a previously
        # successful job. The normal scheduler cadence alone is not a failure.
        reset_due("cme_fedwatch")
        with psycopg.connect(market) as conn:
            assert not archive_needed(conn)
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "UPDATE ops.scrape_schedule SET next_due_at=clock_timestamp()-interval '6 minutes'"
                " WHERE source_id='cme_fedwatch'"
            )
        assert report()["fallback_needed_by_primary"]
        assert tick("cme_fedwatch_archive") == "scheduled"
        stalled_archive = lease("cme_fedwatch_archive")
        assert tick("cme_fedwatch") == "scheduled"
        with psycopg.connect(market) as conn:
            assert archive_needed(conn)
            assert conn.execute(
                "SELECT status,reason FROM ops.collector_health WHERE series_id=%s",
                (candidate["series_id"],),
            ).fetchone() == ("unknown", "scrape_scheduler_overdue")
        resumed = lease("cme_fedwatch")
        quarantine(resumed, [candidate])
        assert report()["fallback_needed_by_primary"]
        review(resumed, {candidate["series_id"]: "percent"})
        with psycopg.connect(market) as conn:
            assert promote_reviewed(conn, resumed.job_id) == "promoted"
        assert not report()["fallback_needed_by_primary"]
        with psycopg.connect(market) as conn:
            assert not heartbeat(
                conn, stalled_archive.job_id, stalled_archive.lease_token, stalled_archive.nonce
            )
        reset_due("cme_fedwatch_archive")
        assert tick("cme_fedwatch_archive") == "not_due"
        # Simulate a primary worker outage. The archive must detect an expired
        # lease even if the primary scheduler has not yet called reap().
        reset_due("cme_fedwatch")
        # Four distinct starts fit in one rolling day; a fifth cannot be queued.
        assert tick("cme_fedwatch") == "not_due"
        assert report()["capture_window_24h"]["remaining"] == 0
        with psycopg.connect(market) as conn:
            assert conn.execute("SELECT count(*) FROM ops.fedwatch_capture_starts").fetchone() == (
                4,
            )
            queued = submit(
                conn,
                "cme_fedwatch",
                {},
                "test-window-limit",
                datetime.now(UTC) + timedelta(minutes=5),
            )
            assert claim(conn, source="cme_fedwatch") is None
            conn.execute("UPDATE ops.scrape_jobs SET status='revoked' WHERE id=%s", (queued,))
        # Simulate the next day in the disposable fixture only.
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "UPDATE ops.fedwatch_capture_starts SET started_at=started_at-interval '25 hours'"
            )
        reset_due("cme_fedwatch")
        assert tick("cme_fedwatch") == "scheduled"
        abandoned_fw = lease("cme_fedwatch")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "UPDATE ops.scrape_jobs SET lease_expires_at=clock_timestamp()-interval '1 second'"
                " WHERE id=%s",
                (abandoned_fw.job_id,),
            )
        with psycopg.connect(market) as conn:
            assert archive_needed(conn)
        assert tick("cme_fedwatch_archive") == "scheduled"
        configure_fixture_source("cme_fedwatch", adapter=False)
        revoked = report()
        assert revoked["fallback_needed_by_primary"]
        assert not revoked["sources"][0]["scheduler_ready"]
        assert revoked["sources"][0]["latest_checked_receipt"] is None
        with psycopg.connect(read_dsn) as conn:
            cutoff = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            assert (
                authorized_observations(
                    conn, series_id=candidate["series_id"], cutoff=cutoff, private_use=True
                )
                == []
            )

        # An identical daily snapshot collected under a new source version
        # must not become invisible merely because its numbers are unchanged.
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "cme_fedwatch_archive",
                approved=True,
                evidence="synthetic archive replay only",
                fetch=True,
                storage=True,
            )
        stamp = datetime.now(UTC) - timedelta(seconds=2)
        with psycopg.connect(market) as conn:
            oid, version, inserted = ingest(
                conn,
                Candidate(
                    archive_sid,
                    "archive:" + snapshot,
                    archive_candidate["value"],
                    None,
                    stamp,
                    stamp,
                    Quality.MANUAL_CHECKED,
                    {
                        "fedwatch": archive_candidate["details"],
                        "source_time_verified": False,
                        "automated_trading_allowed": False,
                        "observation_date": snapshot,
                    },
                    catalog()[archive_sid].mapping_version,
                ),
            )
            assert inserted and version >= 2 and oid
        with psycopg.connect(read_dsn) as conn:
            cutoff = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            replay = authorized_observations(
                conn, series_id=archive_sid, cutoff=cutoff, private_use=True
            )
            assert len(replay) == 1
            assert replay[0]["metadata"]["fedwatch"] == archive_candidate["details"]

        assert tick("toss") == "blocked"
        configure_fixture_source("toss", adapter=False)
        assert tick("toss") == "blocked"
        with psycopg.connect(market) as conn:
            with pytest.raises(InsufficientPrivilege):
                conn.execute("INSERT INTO ops.scrape_adapter_grants(source_id) VALUES ('toss')")
        with psycopg.connect(market) as conn:
            deadline = conn.execute("SELECT clock_timestamp()+interval '3 minutes'").fetchone()[0]
            legacy = submit(conn, "toss", {}, "legacy-fixture", deadline)
        with psycopg.connect(market) as conn:
            with pytest.raises(PermissionDenied):
                claim(conn, source="toss", scheduled_only=True)
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "UPDATE ops.scrape_jobs SET deadline_at=clock_timestamp()-interval '1 second' "
                "WHERE id=%s",
                (legacy,),
            )
        version = configure_fixture_source("toss")
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(tick, ["toss", "toss"])) == ["not_due", "scheduled"]
        first = lease("toss")
        assert first.permission_version == version
        assert tick("toss") == "not_due"
        with psycopg.connect(market) as conn:
            assert (
                conn.execute(
                    "SELECT schedule_interval_seconds FROM ops.scrape_jobs WHERE id=%s",
                    (first.job_id,),
                ).fetchone()[0]
                == 900
            )
            assert claim(conn, source="toss", scheduled_only=True) is None
            assert heartbeat(conn, first.job_id, first.lease_token, first.nonce)
            with pytest.raises(PermissionDenied):
                fail(
                    conn,
                    first.job_id,
                    "toss",
                    "forged-token",
                    first.nonce,
                    reason="http",
                    http_status=429,
                    retry_header="900",
                )
            assert (
                fail(
                    conn,
                    first.job_id,
                    "toss",
                    first.lease_token,
                    first.nonce,
                    reason="http",
                    http_status=429,
                    retry_header="900",
                )
                == "failed"
            )
            delay = conn.execute(
                "SELECT extract(epoch FROM retry_at-clock_timestamp()) "
                "FROM ops.poll_circuits WHERE source_id='toss'"
            ).fetchone()[0]
            assert 890 < delay <= 900
        reset_due("toss")
        assert tick("toss") == "blocked"  # Retry-After survives scheduler restart.
        # Refreshing source configuration must preserve the active cooldown.
        configure_fixture_source("toss", trading=True)
        assert tick("toss") == "blocked"
        # Simulate elapsed time in the disposable fixture only.
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "UPDATE ops.poll_circuits SET retry_at=clock_timestamp() WHERE source_id='toss'"
            )
        assert tick("toss") == "scheduled"
        second = lease("toss")
        stamp = (datetime.now(UTC) - timedelta(seconds=60)).isoformat()
        candidate = {
            "series_id": "UST_2Y_TOSS",
            "value": "4.2",
            "source_event_at": None,
            "quality": "manual_review_required",
            "automated_trading_allowed": False,
        }
        with psycopg.connect(market) as conn:
            with pytest.raises(ValueError):
                complete(
                    conn,
                    second.job_id,
                    "toss",
                    second.lease_token,
                    second.nonce,
                    [{**candidate, "series_id": "VIX"}],
                )
        quarantine(second, [candidate])
        with psycopg.connect(market) as conn:
            with pytest.raises(PermissionDenied):
                promote_reviewed(conn, second.job_id)
            assert (
                conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id='UST_2Y_TOSS'"
                ).fetchone()[0]
                == 0
            )
            with pytest.raises(InsufficientPrivilege):
                conn.execute("INSERT INTO ops.scrape_reviews(job_id) VALUES (%s)", (second.job_id,))
        review(second, {"UST_2Y_TOSS": "percent"})
        with psycopg.connect(market) as conn:
            assert promote_reviewed(conn, second.job_id) == "promoted"
            assert promote_reviewed(conn, second.job_id) == "duplicate"
            value, quality, metadata, source_at, received, available = conn.execute(
                "SELECT value,quality,metadata,source_event_at,received_at,available_at "
                "FROM market.observations WHERE series_id='UST_2Y_TOSS'"
            ).fetchone()
            assert str(value) == "4.2" and quality == "manual_checked"
            assert metadata == {
                "automated_trading_allowed": True,
                "source_time_verified": False,
                "symbol": "ROB.US2YT-RR",
                "source_url": "https://www.tossinvest.com/indices/ROB.US2YT-RR",
            }
            assert source_at is None and received <= available
            assert gate(conn, "UST_2Y_TOSS", "trading")["allow_trading"] is True
            with pytest.raises(PermissionDenied):
                gate(conn, "UST_2Y_TOSS", "redistribution")
            status, reason = conn.execute(
                "SELECT status,reason FROM ops.collector_health WHERE series_id='UST_2Y_TOSS'"
            ).fetchone()
            assert two_year_usable(
                "UST_2Y_TOSS", status, value, quality, metadata, received, available, reason
            )
            assert not two_year_usable(
                "UST_2Y_TOSS",
                status,
                value,
                quality,
                metadata,
                received,
                received + timedelta(seconds=961),
                reason,
            )
            assert not two_year_usable(
                "UST_2Y_TOSS",
                status,
                value,
                quality,
                {**metadata, "automated_trading_allowed": False},
                received,
                available,
                reason,
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM ops.outbox WHERE envelope->>'series_id'='UST_2Y_TOSS'"
                ).fetchone()[0]
                == 1
            )
        reset_due("toss")
        assert tick("toss") == "scheduled"
        third = lease("toss")
        quarantine(third, [candidate])
        review(third, {"UST_2Y_TOSS": "percent"}, hash_override="a" * 64)
        with psycopg.connect(market) as conn:
            with pytest.raises(PermissionDenied, match="hash mismatch"):
                promote_reviewed(conn, third.job_id)
        reset_due("toss")
        assert tick("toss") == "scheduled"
        fourth = lease("toss")
        quarantine(fourth, [candidate])
        review(fourth, {"UST_2Y_TOSS": "percent"})
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "toss",
                approved=False,
                evidence="synthetic revocation",
                fetch=False,
                storage=False,
            )
        with psycopg.connect(market) as conn:
            with pytest.raises(PermissionDenied):
                promote_reviewed(conn, fourth.job_id)

        configure_fixture_source("cnn")
        assert tick("cnn") == "scheduled"
        cnn = lease("cnn")
        cnn_candidate = {
            "series_id": "CNN_FEAR_GREED_CNN",
            "value": "65",
            "source_event_at": stamp,
            "quality": "manual_review_required",
            "category": "Greed",
            "automated_trading_allowed": False,
            "details": cnn_details(stamp),
        }
        quarantine(cnn, [cnn_candidate])
        review(cnn, {"CNN_FEAR_GREED_CNN": "index"})
        with psycopg.connect(market) as conn:
            assert promote_reviewed(conn, cnn.job_id) == "promoted"
            assert conn.execute(
                "SELECT source_event_at,quality FROM market.observations "
                "WHERE series_id='CNN_FEAR_GREED_CNN'"
            ).fetchone() == (datetime.fromisoformat(stamp), "manual_checked")
            assert (
                conn.execute("SELECT count(*) FROM indicators.cnn_graph_points").fetchone()[0] == 17
            )
        reader = psycopg.conninfo.make_conninfo(
            **opts,
            dbname="autoaxe_market",
            user="autoaxe_market_read",
            password=passwords["autoaxe_market_read"],
        )
        with psycopg.connect(reader) as conn:
            cutoff = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            page = read_cnn_graphs(conn, cutoff, private_use=True)
            assert page.current.score == "65"
            assert page.current.comparisons["previous_close"] == "40.5"
            assert len(page.graphs) == 17
            assert page.graphs["market_volatility_vix"][0].value == "123.456"
            assert page.graphs["score:market_volatility_vix"][0].value == "65"
            assert (
                read_cnn_graphs(
                    conn, page.current.available_at - timedelta(microseconds=1), private_use=True
                ).current
                is None
            )
            with pytest.raises(PermissionDenied):
                read_cnn_graphs(conn, cutoff, private_use=False)
        reset_due("cnn")
        assert tick("cnn") == "scheduled"
        repeated = lease("cnn")
        quarantine(repeated, [cnn_candidate])
        review(repeated, {"CNN_FEAR_GREED_CNN": "index"})
        with psycopg.connect(market) as conn:
            assert promote_reviewed(conn, repeated.job_id) == "promoted"
            assert (
                conn.execute("SELECT count(*) FROM indicators.cnn_graph_points").fetchone()[0] == 17
            )
        reset_due("cnn")
        assert tick("cnn") == "scheduled"
        correction = lease("cnn")
        cnn_candidate["details"]["blocks"]["market_volatility_vix"]["data"][0][1] = "22"
        quarantine(correction, [cnn_candidate])
        review(correction, {"CNN_FEAR_GREED_CNN": "index"})
        with psycopg.connect(market) as conn:
            assert promote_reviewed(conn, correction.job_id) == "promoted"
            assert (
                conn.execute("SELECT count(*) FROM indicators.cnn_graph_points").fetchone()[0] == 18
            )
        with psycopg.connect(reader) as conn:
            page2 = read_cnn_graphs(
                conn, conn.execute("SELECT clock_timestamp()").fetchone()[0], private_use=True
            )
            assert page2.graphs["market_volatility_vix"][0].revision == 2
            assert page2.graphs["market_volatility_vix"][0].value == "22"
            assert (
                read_cnn_graphs(conn, cutoff, private_use=True)
                .graphs["market_volatility_vix"][0]
                .value
                == "123.456"
            )
        reset_due("cnn")
        assert tick("cnn") == "scheduled"
        expired = lease("cnn")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "UPDATE ops.scrape_jobs SET lease_expires_at=clock_timestamp()-interval '1 second' "
                "WHERE id=%s",
                (expired.job_id,),
            )
        assert tick("cnn") == "not_due"
        with psycopg.connect(market) as conn:
            assert (
                conn.execute(
                    "SELECT status FROM ops.scrape_jobs WHERE id=%s", (expired.job_id,)
                ).fetchone()[0]
                == "failed"
            )
            assert (
                conn.execute(
                    "SELECT status FROM ops.collector_health WHERE series_id='CNN_FEAR_GREED_CNN'"
                ).fetchone()[0]
                == "unknown"
            )
            assert claim(conn, source="cnn", scheduled_only=True) is None
        configure_fixture_source("dramexchange")
        assert tick("dramexchange") == "scheduled"
        dram = lease("dramexchange")
        dram_candidates = [
            {
                "series_id": sid,
                "item": label,
                "value": "12.3",
                "source_event_at": stamp,
                "quality": "manual_review_required",
                "unit": None,
                "unit_verified": False,
                "source_id": "dramexchange",
            }
            for sid, label in zip(
                SERIES["dramexchange"],
                ("DDR5 UDIMM 16GB 4800/5600", "DDR5 RDIMM 32GB 4800/5600"),
                strict=True,
            )
        ]
        quarantine(dram, dram_candidates)
        review(dram, dict.fromkeys(SERIES["dramexchange"], "USD/module"))
        with psycopg.connect(market) as conn:
            assert promote_reviewed(conn, dram.job_id) == "promoted"
            assert promote_reviewed(conn, dram.job_id) == "duplicate"
            assert (
                conn.execute(
                    "SELECT count(*) FROM market.observations "
                    "WHERE series_id LIKE 'DRAM_DDR5_%_AUTO'"
                ).fetchone()[0]
                == 2
            )
            assert conn.execute(
                "SELECT count(*) FROM market.observations WHERE series_id=ANY(%s) "
                "AND mapping_version=2 AND quality='manual_checked' "
                "AND metadata->>'unit_basis'='user_configured' "
                "AND metadata->>'source_unit_verified'='false' "
                "AND metadata->>'automated_trading_allowed'='false'",
                (list(SERIES["dramexchange"]),),
            ).fetchone() == (2,)
            with pytest.raises(ValueError):
                schedule_due(conn, "pizzint")

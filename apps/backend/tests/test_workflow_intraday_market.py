"""Regular-price contract, strict point-in-time baseline and private preview."""

import secrets
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.pq import TransactionStatus
from test_workflow_db import IMAGE, ISSUER, ORIGIN, OTHER, OWNER, ROOT, SCOPES
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.equity_calendar import CALENDAR_VERSION, load_calendar
from autoaxe.domain.equity_price import SOURCE, VENUES, session, validate_candidate
from autoaxe.domain.market import Candidate, Quality
from autoaxe.domain.stock_groups import StockGroup
from autoaxe.domain.types import utc_string
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure import workflow_intraday_market as intraday
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.authorized_market import authorized_observations
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, gate, ingest, set_permission
from autoaxe.infrastructure.sessions import create_session

NOW = datetime(2026, 11, 25, 16, tzinfo=UTC)
REFERENCE = NOW - timedelta(minutes=5)


def price(symbol, value, at, *, delay=0):
    available = at + timedelta(seconds=delay)
    return Candidate(
        f"{symbol}_REGULAR_PRICE",
        utc_string(at),
        value,
        at,
        available,
        available,
        metadata={
            "venue": VENUES[symbol],
            "currency": "USD",
            "price_basis": "unadjusted",
            "session_date": "2026-11-25",
            "calendar_version": CALENDAR_VERSION,
            "source_time_verified": True,
            "regular_session_verified": True,
            "halted": False,
            "invalidated": False,
            "provider_evidence": "disposable-fixture",
        },
    )


def group():
    return StockGroup.model_validate(
        {
            "group_id": "regular-prices",
            "version": 1,
            "name": "Regular prices",
            "weighting_method": "fixed",
            "members": [
                {
                    "instrument_id": "XNAS:NVDA:equity",
                    "exchange": "XNAS",
                    "instrument_type": "equity",
                    "weight": "3",
                },
                {
                    "instrument_id": "ARCX:QLD:etf",
                    "exchange": "ARCX",
                    "instrument_type": "etf",
                    "weight": "1",
                },
            ],
        }
    )


@pytest.mark.parametrize(
    "key,value",
    [
        ("venue", "ARCX"),
        ("currency", "USDT"),
        ("price_basis", "adjusted"),
        ("source_time_verified", False),
        ("regular_session_verified", False),
        ("halted", True),
        ("invalidated", True),
        ("calendar_version", "fixture-1"),
        ("provider_evidence", ""),
        ("session_date", "2026-11-24"),
    ],
)
def test_regular_price_contract_rejects_unverified_metadata(key, value):
    candidate = price("NVDA", "100", NOW)
    validate_candidate(candidate, "NVDA")
    with pytest.raises(ValueError, match="unverified"):
        validate_candidate(replace(candidate, metadata={**candidate.metadata, key: value}), "NVDA")


def test_regular_price_contract_session_and_identity():
    cal = load_calendar(as_of=NOW.date())
    assert session("NVDA", NOW, cal)
    assert not session("NVDA", datetime(2026, 11, 26, 16, tzinfo=UTC), cal)
    assert not session("QLD", datetime(2026, 11, 27, 18, tzinfo=UTC), cal)
    assert session("QLD", datetime(2026, 11, 27, 17, 59, tzinfo=UTC), cal)
    candidate = price("NVDA", "100", NOW)
    with pytest.raises(ValueError, match="timestamp key"):
        validate_candidate(replace(candidate, key="invented"), "NVDA")
    with pytest.raises(ValueError, match="unverified"):
        validate_candidate(replace(candidate, value="0"), "NVDA")
    with pytest.raises(ValueError, match="outside"):
        validate_candidate(candidate, "QLD")
    with pytest.raises(ValueError, match="must not contain"):
        validate_candidate(replace(candidate, quality=Quality.UNKNOWN), "NVDA")


@pytest.mark.integration
@pytest.mark.parametrize("halted_control", [False, True], ids=["preview", "halted-writer"])
def test_intraday_group_preview_pg17_and_owner_api(monkeypatch, halted_control):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    # Only the disposable test snapshot clock and ingested_at are adjusted
    # to represent a fixed regular session; real DB commits still occur.
    monkeypatch.setattr(intraday, "snapshot_now", lambda conn: NOW)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role="runtime"):
            user = db + "_" + role
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app = dsn("autoaxe_app")
        writer, reader = dsn("autoaxe_market"), dsn("autoaxe_market", "read")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", ORIGIN)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        definition = group()
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            for who in (OWNER, OTHER):
                c.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'strategy_editor',%s::jsonb)",
                    (who, SCOPES.replace("]", ',"indicators:read"]')),
                )
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, definition, 0)
            sessions = {
                who: create_session(c, who, ISSUER, datetime.now(UTC) + timedelta(hours=1))
                for who in (OWNER, OTHER)
            }

        def client(who):
            c = TestClient(create_app(), base_url=ORIGIN)
            c.cookies.set("__Host-autoaxe-sid", sessions[who][0])
            return c

        owner, other = client(OWNER), client(OTHER)
        path = ROOT + "/groups/regular-prices/intraday-market-preview"
        params = {"version": 1, "reference_at": utc_string(REFERENCE)}

        def result():
            response = owner.get(path, params=params)
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["execution_allowed"] is False
            assert (
                canonical_sha256({k: v for k, v in body.items() if k != "snapshot_hash"})
                == (body["snapshot_hash"])
            )
            return body

        assert other.get(path, params=params).status_code == 401
        assert result()["quality"] == "UNKNOWN"
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c,
                "yfinance",
                approved=True,
                evidence="old-grant",
                fetch=True,
                storage=True,
                trading=True,
            )
        assert set(result()["excluded"].values()) == {"source_permission_denied"}
        baseline = price("NVDA", "100", REFERENCE - timedelta(seconds=2))
        with psycopg.connect(writer) as c, pytest.raises(PermissionDenied):
            ingest(c, baseline)
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            with pytest.raises(ValueError, match="informational"):
                set_permission(
                    c,
                    SOURCE,
                    approved=True,
                    evidence="no-trading",
                    fetch=True,
                    storage=True,
                    trading=True,
                )
            set_permission(
                c, SOURCE, approved=True, evidence="disposable-fixture", fetch=True, storage=True
            )
        with psycopg.connect(reader) as c, pytest.raises(PermissionDenied, match="preview only"):
            gate(c, "NVDA_REGULAR_PRICE", "trading")
        with psycopg.connect(reader) as c, pytest.raises(PermissionDenied):
            authorized_observations(c, series_id="NVDA_REGULAR_PRICE", cutoff=NOW)

        def write(candidate):
            with psycopg.connect(writer) as c:
                oid, revision, created = ingest(c, candidate)
                assert created
                c.execute(
                    "INSERT INTO ops.collector_health(series_id,status,reason,checked_at) "
                    "VALUES (%s,'healthy','fixture',%s) ON CONFLICT(series_id) "
                    "DO UPDATE SET status='healthy',checked_at=excluded.checked_at",
                    (candidate.series_id, NOW - timedelta(seconds=1)),
                )
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                c.execute(
                    "UPDATE market.observations SET ingested_at=%s WHERE observation_id=%s",
                    (candidate.available_at + timedelta(milliseconds=1), oid),
                )
            return oid, revision

        write(baseline)
        write(price("QLD", "50", REFERENCE - timedelta(seconds=3)))
        write(price("NVDA", "104", NOW - timedelta(seconds=9)))
        qld_current = price("QLD", "49", NOW - timedelta(seconds=1))
        write(qld_current)
        assert set(result()["excluded"].values()) == {"observation_skew"}
        current = price("NVDA", "104", NOW - timedelta(seconds=2))
        current_id, _ = write(current)
        complete = result()
        assert complete["quality"] == "committed_regular_prices"
        assert complete["valid_count"] == 2 and complete["weight_coverage"] == "100"
        assert complete["metrics"]["GROUP_AVG_RETURN"] == "1"
        assert complete["metrics"]["GROUP_WEIGHTED_RETURN"] == "2.5"
        assert complete["metrics"]["GROUP_RETURN_SPEED"] is None
        assert complete["pairs"]["XNAS:NVDA:equity"]["current"]["observation_id"] == current_id
        with psycopg.connect(reader) as c:
            assert intraday.preview(c, definition, REFERENCE).model_dump(mode="json") == complete
        if halted_control:
            assert_halted_valid_candidate_is_not_committed(
                writer, reader, definition, complete, result, write
            )
            return
        # Current health, no stale fallback and no after-reference revision.
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute(
                "UPDATE ops.collector_health SET checked_at=%s WHERE series_id=%s",
                (NOW - timedelta(seconds=11), "QLD_REGULAR_PRICE"),
            )
        partial = result()
        assert partial["valid_count"] == 1 and partial["weight_coverage"] == "75"
        assert partial["metrics"]["GROUP_AVG_RETURN"] is None
        assert partial["excluded"]["ARCX:QLD:etf"] == "collector_health_unverified"
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute("UPDATE ops.collector_health SET checked_at=%s", (NOW,))
        write(
            replace(
                baseline,
                value="101",
                received_at=REFERENCE + timedelta(seconds=1),
                available_at=REFERENCE + timedelta(seconds=1),
            )
        )
        corrected = result()
        assert corrected["quality"] == "UNKNOWN"
        assert corrected["excluded"]["XNAS:NVDA:equity"] == "missing_or_unverified_price_pair"
        write(
            replace(
                qld_current, value=None, quality=Quality.UNKNOWN, metadata={"invalidated": True}
            )
        )
        invalidated = result()
        assert invalidated["valid_count"] == 0
        assert invalidated["excluded"]["ARCX:QLD:etf"] == "missing_or_unverified_price_pair"
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c, SOURCE, approved=False, evidence="revoked", fetch=False, storage=False
            )
        assert set(result()["excluded"].values()) == {"source_permission_denied"}


def assert_halted_valid_candidate_is_not_committed(
    writer, reader, definition, complete, result, write
):
    nvda, qld = "XNAS:NVDA:equity", "ARCX:QLD:etf"
    previous = complete["pairs"][nvda]["current"]
    assert datetime.fromisoformat(previous["source_event_at"]) < NOW
    assert (
        NOW - datetime.fromisoformat(previous["source_event_at"])
    ).total_seconds() < intraday.TTL
    successor = price("NVDA", "106", NOW - timedelta(milliseconds=500))
    barred = replace(successor, metadata={**successor.metadata, "halted": True})
    assert barred.quality is Quality.VALID and barred.value == "106"
    assert (barred.source_event_at, barred.key) == (successor.source_event_at, successor.key)
    assert {k for k in barred.metadata if barred.metadata[k] != successor.metadata[k]} == {"halted"}

    tables = (
        "catalog.source_registry",
        "catalog.permission_versions",
        "market.observations",
        "market.source_events",
        "market.series_versions",
        "market.latest_observations",
        "ops.outbox",
        "market.publisher_journal_events",
        "market.publisher_commit_counter",
        "ops.collector_health",
        "ops.jobs",
    )

    def market_state(conn):
        return {
            table: [
                r[0]
                for r in conn.execute(
                    sql.SQL("SELECT to_jsonb(r) FROM {} r ORDER BY to_jsonb(r)::text").format(
                        sql.Identifier(*table.split("."))
                    )
                ).fetchall()
            ]
            for table in tables
        }

    def durable():
        with psycopg.connect(writer) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            return market_state(conn)

    before = durable()
    [registry] = [row for row in before["catalog.source_registry"] if row["source_id"] == SOURCE]
    assert registry["enabled"] and registry["permission_status"] == "approved"
    assert registry["allow_fetch"] and registry["allow_storage"]
    assert not registry["allow_trading"] and not registry["allow_redistribution"]
    assert not before["ops.jobs"]
    version = previous["series_version"]
    assert {
        row["series_id"]: (row["observation_id"], row["aggregate_version"])
        for row in before["market.latest_observations"]
    }[successor.series_id] == (previous["observation_id"], version)

    with psycopg.connect(writer) as conn:
        assert conn.execute("SELECT current_database(), current_user").fetchone() == (
            "autoaxe_market",
            "autoaxe_market_runtime",
        )
        assert (
            gate(conn, successor.series_id, "storage")["permission_version"]
            == previous["permission_version"]
        )
        assert (
            gate(conn, successor.series_id, "fetch")["permission_version"]
            == previous["permission_version"]
        )
        with pytest.raises(ValueError, match="^unverified regular price contract$"):
            ingest(conn, barred)
        assert conn.info.transaction_status == TransactionStatus.INTRANS
        assert market_state(conn) == before
        with psycopg.connect(writer) as independent:
            assert independent.info.backend_pid != conn.info.backend_pid
            independent.execute("SET TRANSACTION READ ONLY")
            assert market_state(independent) == before
        # Commit normally after catching the adapter's ValueError. A rollback
        # cannot hide an accidental provisional append from these assertions.
        conn.commit()
    assert durable() == before
    assert result() == complete
    with psycopg.connect(reader) as conn:
        assert intraday.preview(conn, definition, REFERENCE).model_dump(mode="json") == complete

    oid, revision = write(successor)
    assert oid != previous["observation_id"] and revision == 1
    after = durable()

    def appended(table):
        [new] = [row for row in after[table] if row not in before[table]]
        assert [row for row in after[table] if row != new] == before[table]
        return new

    assert {t for t in before if after[t] != before[t]} == {
        "market.observations",
        "market.source_events",
        "market.series_versions",
        "market.latest_observations",
        "ops.outbox",
        "market.publisher_journal_events",
        "market.publisher_commit_counter",
    }
    observation = appended("market.observations")
    assert (
        observation["series_id"],
        observation["source_event_key"],
        observation["observation_id"],
        observation["series_version"],
        observation["revision"],
        observation["permission_version"],
        observation["mapping_version"],
        observation["quality"],
        str(observation["value"]),
        observation["metadata"],
    ) == (
        successor.series_id,
        successor.key,
        oid,
        version + 1,
        1,
        previous["permission_version"],
        previous["mapping_version"],
        "valid",
        successor.value,
        successor.metadata,
    )
    assert datetime.fromisoformat(observation["source_event_at"]) == successor.source_event_at
    assert datetime.fromisoformat(observation["available_at"]) == successor.available_at
    source = appended("market.source_events")
    assert (source["source_event_key"], source["observation_id"], source["revision"]) == (
        successor.key,
        oid,
        1,
    )
    assert source["payload_hash"] == canonical_sha256(
        {
            "value": successor.value,
            "source_event_at": utc_string(successor.source_event_at),
            "quality": "valid",
            "metadata": successor.metadata,
            "mapping_version": successor.mapping_version,
        }
    )
    versions = {row["series_id"]: row["version"] for row in before["market.series_versions"]}
    assert {row["series_id"]: row["version"] for row in after["market.series_versions"]} == {
        **versions,
        successor.series_id: version + 1,
    }
    heads = {row["series_id"]: row for row in before["market.latest_observations"]}
    assert {row["series_id"]: row for row in after["market.latest_observations"]} == {
        **heads,
        successor.series_id: {
            **heads[successor.series_id],
            "observation_id": oid,
            "aggregate_version": version + 1,
            "partition_at": observation["partition_at"],
        },
    }
    outbox = appended("ops.outbox")
    assert (outbox["event_type"], outbox["aggregate_id"], outbox["aggregate_version"]) == (
        "market.observation.recorded",
        successor.series_id,
        version + 1,
    )
    assert outbox["envelope"]["payload"] == {
        "observation_id": oid,
        "revision": 1,
        "quality": "valid",
    }
    publication = appended("market.publisher_journal_events")
    assert (publication["event_id"], publication["envelope"]) == (
        outbox["event_id"],
        outbox["envelope"],
    )
    assert publication["envelope_hash"] == publication["observed_hash"]
    [counter] = before["market.publisher_commit_counter"]
    assert publication["ordinal"] == counter["last_ordinal"] + 1
    assert after["market.publisher_commit_counter"] == [
        {**counter, "last_ordinal": publication["ordinal"]}
    ]

    recovered = result()
    assert recovered["quality"] == "committed_regular_prices" and not recovered["excluded"]
    assert recovered["pairs"][qld] == complete["pairs"][qld]
    assert recovered["pairs"][nvda] == {
        **complete["pairs"][nvda],
        "current": {
            **previous,
            "observation_id": oid,
            "series_version": version + 1,
            "revision": 1,
            "source_event_at": utc_string(successor.source_event_at),
            "available_at": utc_string(successor.available_at),
            "ingested_at": utc_string(successor.available_at + timedelta(milliseconds=1)),
        },
        "current_price": "106",
        "return_pct": "6",
    }
    assert recovered["metrics"]["GROUP_AVG_RETURN"] == "2"
    assert recovered["metrics"]["GROUP_WEIGHTED_RETURN"] == "4"
    assert recovered["snapshot_hash"] != complete["snapshot_hash"]
    with psycopg.connect(writer) as conn:
        assert ingest(conn, successor) == (oid, 1, False)
    assert durable() == after and result() == recovered

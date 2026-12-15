"""Fixed-data authorized history contract; disposable PG17, never provider traffic.

The bulk rows deliberately bypass ingestion only in the isolated test database:
this is a read/PIT test, not a collector/outbox test. Both ledger tables and the
series version watermark are populated consistently, with explicit timestamps
to exercise visibility independently of the local wall clock.
"""

import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from testcontainers.postgres import PostgresContainer

from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session, revoke

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
PREFIX = "/api/v1/dashboard/authorized/market/"
BASE = datetime(2024, 1, 1, tzinfo=UTC)
EVIDENCE = "isolated synthetic R15 history pagination fixture only"
COUNT = 1105


def _stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def _grant(conn, approved=True):
    set_permission(
        conn,
        "yfinance",
        approved=approved,
        fetch=approved,
        storage=approved,
        redistribution=False,
        trading=False,
        evidence=EVIDENCE,
    )


def _append(conn, series, key, revision, version, stamp, seen, value, quality, metadata=None):
    """Insert an explicit synthetic revision with its matching source ledger."""
    partition = stamp or seen
    row = conn.execute(
        """INSERT INTO market.observations
        (partition_at,observation_id,series_id,source_event_key,revision,mapping_version,
         permission_version,series_version,source_event_at,available_at,received_at,
         ingested_at,value,quality,metadata)
        SELECT %s,gen_random_uuid(),s.series_id,%s,%s,s.mapping_version,
         r.permission_version,%s,%s,%s,%s,%s,%s,%s,%s
        FROM catalog.series s JOIN catalog.source_registry r USING(source_id)
        WHERE s.series_id=%s RETURNING observation_id""",
        (
            partition,
            key,
            revision,
            version,
            stamp,
            seen,
            seen,
            seen,
            value,
            quality,
            Jsonb(metadata or {}),
            series,
        ),
    ).fetchone()
    assert row is not None
    conn.execute(
        """INSERT INTO market.source_events
        (series_id,source_event_key,revision,payload_hash,partition_at,observation_id)
        VALUES (%s,%s,%s,%s,%s,%s)""",
        (series, key, revision, f"fixture:{key}:{revision}", partition, row[0]),
    )
    conn.execute(
        """INSERT INTO market.series_versions VALUES (%s,%s)
        ON CONFLICT(series_id) DO UPDATE SET version=EXCLUDED.version""",
        (series, version),
    )


def _bulk(conn):
    # Three events per timestamp; series_version must break these ties.
    conn.execute(
        """WITH inserted AS (
          INSERT INTO market.observations
          (partition_at,observation_id,series_id,source_event_key,revision,mapping_version,
           permission_version,series_version,source_event_at,available_at,received_at,
           ingested_at,value,quality,metadata)
          SELECT stamp,gen_random_uuid(),s.series_id,'tick-'||i,1,s.mapping_version,
           r.permission_version,i,stamp,%s,%s,%s,i,
           CASE WHEN i=1 THEN 'unknown' ELSE 'valid' END,'{}'::jsonb
          FROM catalog.series s JOIN catalog.source_registry r USING(source_id)
          CROSS JOIN generate_series(1,%s) AS g(i)
          CROSS JOIN LATERAL (SELECT %s::timestamptz + (i/3)*interval '1 minute' AS stamp) t
          WHERE s.series_id='VIX'
          RETURNING series_id,source_event_key,revision,partition_at,observation_id
        ) INSERT INTO market.source_events
          (series_id,source_event_key,revision,payload_hash,partition_at,observation_id)
          SELECT series_id,source_event_key,revision,'fixture:'||source_event_key||':1',
           partition_at,observation_id FROM inserted""",
        (BASE + timedelta(days=2), BASE + timedelta(days=2), BASE + timedelta(days=2), COUNT, BASE),
    )
    conn.execute("INSERT INTO market.series_versions VALUES ('VIX',%s)", (COUNT,))


def _page(api, series="VIX", **params):
    response = api.get(PREFIX + series, params={"paged": "true", **params})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    meta = body["meta"]
    assert meta["series_id"] == series
    assert isinstance(meta["snapshot_version"], str)
    assert meta["snapshot_version"].isdigit()
    assert 0 <= meta["scanned_count"] <= 1000
    assert meta["time_basis"]
    assert {"next_cursor", "range_start", "range_end", "quality_filter"} <= meta.keys()
    return body


@pytest.mark.integration
@pytest.mark.parametrize("pool_enabled", [False, True], ids=["direct", "pool"])
def test_history_pagination_pit_quality_and_authority(monkeypatch, pool_enabled):
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **address, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role):
            return psycopg.conninfo.make_conninfo(
                **address, dbname=db, user=role, password=passwords[role]
            )

        app = dsn("autoaxe_app", "autoaxe_app_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|history-owner", issuer + "|history-other"
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            expires = conn.execute("SELECT clock_timestamp()").fetchone()[0] + timedelta(hours=1)
            sid, _ = create_session(conn, owner, issuer, expires)
            other_sid, _ = create_session(conn, other, issuer, expires)
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            _grant(conn)
            cutoff = conn.execute("SELECT clock_timestamp()").fetchone()[0] - timedelta(days=1)
            assert cutoff > BASE + timedelta(days=4)
            _bulk(conn)
            # Latest revision moves tick-2 out of its former range and changes quality.
            _append(
                conn,
                "VIX",
                "tick-2",
                2,
                COUNT + 1,
                BASE + timedelta(days=1),
                BASE + timedelta(days=3),
                "2002",
                "stale",
            )
            # This revision is already committed but is not visible at the PIT cutoff.
            _append(
                conn,
                "VIX",
                f"tick-{COUNT}",
                2,
                COUNT + 2,
                BASE + timedelta(days=1),
                cutoff + timedelta(seconds=1),
                "9000",
                "valid",
            )
            for i, age in enumerate((10, 11), 1):
                _append(
                    conn,
                    "VIX_YAHOO_WS",
                    f"vix-{age}",
                    1,
                    i,
                    cutoff - timedelta(seconds=age),
                    cutoff,
                    "20",
                    "unknown",
                )
            for i, age in enumerate((300, 301), 1):
                _append(
                    conn,
                    "UST_5Y",
                    f"yield-{age}",
                    1,
                    i,
                    cutoff - timedelta(seconds=age),
                    cutoff,
                    "4",
                    "valid",
                )
            day = "2024-01-02"
            bar = dict(
                session_date=day,
                interval="1d",
                price_basis="adjusted",
                bar_closed=True,
                provider_final=True,
                calendar_verified=True,
                close_confirmation="provider_final_and_scheduled_close",
                open="10",
                high="12",
                low="9",
                close="11",
                volume="100",
            )
            _append(
                conn,
                "NVDA_DAILY_OHLCV",
                day,
                1,
                1,
                BASE + timedelta(days=1, hours=21),
                BASE + timedelta(days=2),
                "11",
                "valid",
                bar,
            )
            _append(
                conn,
                "NVDA_DAILY_OHLCV",
                day,
                2,
                2,
                BASE + timedelta(days=1, hours=21),
                BASE + timedelta(days=3),
                "11",
                "valid",
                {**bar, "invalidated": True},
            )

        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        # Optional pool is exercised only in this disposable functional fixture.
        # This is not a throughput or clock-qualification benchmark.
        monkeypatch.setenv("AUTOAXE_BFF_POOL_ENABLED", str(pool_enabled).lower())
        params = {"as_of": _stamp(cutoff), "limit": 200}
        application = create_app()
        with TestClient(application, base_url="https://testserver") as api:
            assert (application.state.bff_pool is not None) == pool_enabled
            assert api.get(PREFIX + "VIX", params={"paged": "true"}).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", other_sid)
            assert api.get(PREFIX + "VIX", params={"paged": "true"}).status_code == 403
            api.cookies.set("__Host-autoaxe-sid", sid)
            first = _page(api, **params)
            assert len(first["data"]) == 200
            assert first["meta"]["snapshot_version"] == str(COUNT + 2)
            assert first["meta"]["next_cursor"]
            legacy = api.get(PREFIX + "VIX", params=params)
            assert legacy.status_code == 200
            assert legacy.json()["data"] == first["data"]

            cursor = first["meta"]["next_cursor"]
            for extra in (
                {"limit": 199},
                {"quality": "valid"},
                {"range_days": 30},
                {"as_of": _stamp(cutoff - timedelta(seconds=1))},
            ):
                response = api.get(
                    PREFIX + "VIX", params={"paged": "true", **params, "cursor": cursor, **extra}
                )
                assert response.status_code == 400
            assert (
                api.get(
                    PREFIX + "VIX_YAHOO_WS", params={"paged": "true", **params, "cursor": cursor}
                ).status_code
                == 400
            )
            assert (
                api.get(
                    PREFIX + "VIX",
                    params={"paged": "true", **params, "cursor": "not-a-valid-cursor!"},
                ).status_code
                == 400
            )
            for invalid_range in (
                {"range_days": 1, "start": _stamp(BASE)},
                {"start": _stamp(BASE), "end": _stamp(BASE)},
                {"end": _stamp(cutoff + timedelta(seconds=1))},
                {"start": _stamp(cutoff - timedelta(days=3651)), "end": _stamp(cutoff)},
            ):
                assert (
                    api.get(
                        PREFIX + "VIX", params={"paged": "true", **params, **invalid_range}
                    ).status_code
                    == 400
                )

            # Simulate a later transaction with an earlier ingest timestamp. The
            # version watermark, not wall timestamps alone, must hide this revision.
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                _append(
                    conn,
                    "VIX",
                    "tick-1",
                    2,
                    COUNT + 3,
                    BASE,
                    BASE + timedelta(days=3),
                    "8000",
                    "valid",
                )

            rows = list(first["data"])
            seen_cursors = set()
            while cursor is not None:
                assert cursor not in seen_cursors and len(seen_cursors) < 10
                seen_cursors.add(cursor)
                page = _page(api, cursor=cursor, **params)
                assert page["meta"]["snapshot_version"] == str(COUNT + 2)
                assert page["meta"]["as_of"] == first["meta"]["as_of"]
                rows.extend(page["data"])
                cursor = page["meta"]["next_cursor"]
            expected = ["tick-2", *[f"tick-{i}" for i in range(COUNT, 2, -1)], "tick-1"]
            assert [r["event_key"] for r in rows] == expected
            assert rows[0]["revision"] == 2 and rows[0]["value"] == "2002"
            assert rows[1]["revision"] == 1 and rows[-1]["revision"] == 1

            # An old PIT cutoff retains the prior revision, but the current
            # cutoff never resurrects that revision through period/quality filters.
            bounds = {"start": _stamp(BASE), "end": _stamp(BASE + timedelta(minutes=1))}
            before = _page(api, as_of=_stamp(BASE + timedelta(days=2)), **bounds)
            assert [r["event_key"] for r in before["data"]] == ["tick-2", "tick-1"]
            after = _page(api, as_of=_stamp(cutoff), **bounds)
            assert [r["event_key"] for r in after["data"]] == ["tick-1"]
            assert after["data"][0]["revision"] == 2
            assert after["meta"]["range_start"] == bounds["start"]
            assert after["meta"]["range_end"] == bounds["end"]
            stale = _page(api, as_of=_stamp(cutoff), quality="stale")
            assert [r["event_key"] for r in stale["data"]] == ["tick-2"]
            assert stale["meta"]["quality_filter"] == "stale"
            # All unknowns have been superseded. Even an empty filtered page
            # needs a continuation if the 1000-candidate budget is exhausted.
            empty = _page(api, as_of=_stamp(cutoff), quality="unknown")
            assert empty["data"] == [] and empty["meta"]["scanned_count"] == 1000
            assert empty["meta"]["next_cursor"]
            final = _page(
                api, as_of=_stamp(cutoff), quality="unknown", cursor=empty["meta"]["next_cursor"]
            )
            assert final["data"] == [] and final["meta"]["next_cursor"] is None

            for series, old_age, new_age, label in (
                ("VIX_YAHOO_WS", 11, 10, "vix"),
                ("UST_5Y", 301, 300, "yield"),
            ):
                for quality, age in (("stale", old_age), ("unknown", new_age)):
                    filtered = _page(api, series, as_of=_stamp(cutoff), quality=quality)
                    assert [(r["event_key"], r["quality"]) for r in filtered["data"]] == [
                        (f"{label}-{age}", quality)
                    ]
            invalid = _page(api, "NVDA_DAILY_OHLCV", as_of=_stamp(cutoff), quality="unknown")
            assert len(invalid["data"]) == 1
            assert invalid["data"][0]["revision"] == 2
            assert invalid["data"][0]["bar"] is None and invalid["data"][0]["value"] is None
            # Daily range membership is the canonical session day, not the
            # source close at 21:00 UTC.
            daily_range = _page(
                api,
                "NVDA_DAILY_OHLCV",
                as_of=_stamp(cutoff),
                quality="unknown",
                start=_stamp(BASE + timedelta(days=1)),
                end=_stamp(BASE + timedelta(days=1, hours=1)),
            )
            assert daily_range["data"] == invalid["data"]
            assert (
                _page(api, "NVDA_DAILY_OHLCV", as_of=_stamp(cutoff), quality="valid")["data"] == []
            )
            recent = _page(api, as_of=_stamp(cutoff), range_days=1)
            assert recent["data"] == []
            assert recent["meta"]["range_start"] == _stamp(cutoff - timedelta(days=1))
            assert recent["meta"]["range_end"] == _stamp(cutoff)

            # Source revocation, permission rotation and session revocation all
            # invalidate continuation authority, not just the first request.
            cursor = first["meta"]["next_cursor"]
            continuation = {"paged": "true", **params, "cursor": cursor}
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                _grant(conn, False)
            assert api.get(PREFIX + "VIX", params=continuation).status_code == 403
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                _grant(conn)
            assert api.get(PREFIX + "VIX", params=continuation).status_code == 400
            assert _page(api, **params)["data"]
            with psycopg.connect(app) as conn:
                revoke(conn, sid)
            assert api.get(PREFIX + "VIX", params=continuation).status_code == 401
        assert application.state.bff_pool is None


@pytest.mark.parametrize(
    "params",
    [
        {"range_days": 0},
        {"range_days": 3651},
        {"quality": "not-a-quality"},
        {"start": "2024-01-01T00:00:00"},
        {"limit": 201},
    ],
)
def test_history_query_schema_rejects_invalid_values(params):
    # FastAPI/Pydantic boundary validation occurs before any DB authority access.
    api = TestClient(create_app())
    response = api.get(PREFIX + "VIX", params={"paged": "true", **params})
    assert response.status_code == 422

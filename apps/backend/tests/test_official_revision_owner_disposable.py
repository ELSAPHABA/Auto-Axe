"""R04: real disposable PostgreSQL revision ledger with fixture-only official HTTP."""

import os
import secrets
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from r15_selection_browser import selection_browser
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.adapters.macro_sources import BLS_IDS
from autoaxe.application.official_poll import TASKS, fetch_release, poll_once
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
EVIDENCE = "R04 disposable synthetic official HTTP; not a provider entitlement"


@pytest.mark.integration
def test_official_revisions_owner_pit(monkeypatch, tmp_path):
    browser_enabled = os.getenv("AUTOAXE_R15_OFFICIAL_BROWSER") == "1"
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    for key in ("AUTOAXE_BEA_API_KEY", "AUTOAXE_CENSUS_API_KEY", "AUTOAXE_FRED_API_KEY"):
        monkeypatch.setenv(key, "fixture-only-not-a-real-credential")

    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **address, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, ROOT / "apps/backend/alembic.ini")

        def dsn(db, role):
            return psycopg.conninfo.make_conninfo(
                **address, dbname=db, user=role, password=passwords[role]
            )

        writer = dsn("autoaxe_market", "autoaxe_market_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        app = dsn("autoaxe_app", "autoaxe_app_runtime")

        def now():
            with psycopg.connect(reader) as conn:
                return conn.execute("SELECT clock_timestamp()").fetchone()[0]

        def grant(source, approved=True):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    source,
                    approved=approved,
                    fetch=approved,
                    storage=approved,
                    redistribution=False,
                    trading=False,
                    evidence=EVIDENCE,
                )

        def due(task):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.official_poll_slots SET next_requested_at=clock_timestamp() "
                    "WHERE task_id=%s",
                    (task,),
                )

        def payloads(revised=False):
            v = "2.5" if revised else "2.4"
            return {
                "bls_actual": {
                    "status": "REQUEST_SUCCEEDED",
                    "Results": {
                        "series": [
                            {
                                "seriesID": sid,
                                "data": [
                                    {
                                        "year": "2026",
                                        "period": "M10",
                                        "value": ("321.75" if revised else "321.5")
                                        if sid == "CUUR0000SA0"
                                        else ("159000" if sid == "CES0000000001" else "4.2"),
                                    }
                                ],
                            }
                            for sid in BLS_IDS
                        ]
                    },
                },
                "bea_gdp": {
                    "BEAAPI": {
                        "Results": {
                            "Data": [
                                {
                                    "TableName": "T10101",
                                    "LineNumber": "1",
                                    "TimePeriod": "2026Q3",
                                    "LineDescription": "Gross domestic product",
                                    "DataValue": v,
                                }
                            ]
                        }
                    }
                },
                "bea_pce": {
                    "BEAAPI": {
                        "Results": {
                            "Data": [
                                {
                                    "TableName": "T20807",
                                    "LineNumber": "1",
                                    "TimePeriod": "2026M10",
                                    "LineDescription": "Personal consumption expenditures",
                                    "DataValue": "0.4" if revised else "0.3",
                                }
                            ]
                        }
                    }
                },
                "census_retail": [
                    [
                        "cell_value",
                        "time",
                        "category_code",
                        "data_type_code",
                        "seasonally_adj",
                        "error_data",
                    ],
                    ["-0.2" if revised else "-0.3", "2026-10", "44X72", "MPCSM", "yes", "no"],
                ],
                "fred_lower": {
                    "observations": [
                        {
                            "date": "2026-11-26",
                            "value": "3.25" if revised else "3.5",
                            "realtime_start": "2026-11-27",
                            "realtime_end": "2026-11-27",
                        }
                    ]
                },
                "fred_upper": {
                    "observations": [
                        {
                            "date": "2026-11-26",
                            "value": "3.5" if revised else "3.75",
                            "realtime_start": "2026-11-27",
                            "realtime_end": "2026-11-27",
                        }
                    ]
                },
            }

        calls = []

        def run(task, payload, *, captured=None, status=200):
            def respond(req):
                calls.append(task)
                if task == "bls_actual":
                    assert req.method == "POST" and req.url.host == "api.bls.gov"
                else:
                    assert str(req.url).split("?", 1)[0] == TASKS[task].url
                if isinstance(payload, bytes):
                    return httpx.Response(
                        status, content=payload, headers={"content-type": "text/calendar"}
                    )
                return httpx.Response(status, json=payload)

            with httpx.Client(transport=httpx.MockTransport(respond), trust_env=False) as client:
                return poll_once(
                    writer,
                    task,
                    lambda permit: fetch_release(
                        task, client, permit, clock=lambda: captured or now()
                    ),
                )

        assert run("bls_actual", payloads()["bls_actual"]) == "blocked"
        assert calls == []
        for source in ("bls", "bea", "census", "fred"):
            grant(source)

        calendar = (
            b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:r04-cpi\r\n"
            b"DTSTART:20261117T133000Z\r\nSUMMARY:Consumer Price Index for October 2026\r\n"
            b"STATUS:CONFIRMED\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|r04-owner", issuer + "|r04-other"
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            session, _ = create_session(conn, owner, issuer, datetime.now(UTC) + timedelta(hours=1))
            other_session, _ = create_session(
                conn, other, issuer, datetime.now(UTC) + timedelta(hours=1)
            )
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        path = "/api/v1/dashboard/official-events"
        with TestClient(create_app(), base_url="https://testserver") as api, ExitStack() as stack:
            assert api.get(path).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", other_session)
            assert api.get(path).json()["data"] == []
            api.cookies.set("__Host-autoaxe-sid", session)

            def read(**params):
                response = api.get(path, params={"limit": 100, **params})
                assert response.status_code == 200, response.text
                return {row["event_key"]: row for row in response.json()["data"]}

            check = (
                stack.enter_context(
                    selection_browser(
                        monkeypatch,
                        tmp_path,
                        session,
                        label="OFFICIAL_MACRO",
                        script="r15-official.mjs",
                        stage_timeout=100,
                    )
                )
                if browser_enabled
                else lambda *a, **kw: None
            )
            ids = [
                "US_ECONOMIC_CALENDAR",
                "US_CPI",
                "US_GDP",
                "US_NONFARM_PAYROLL",
                "US_PCE",
                "US_RETAIL_SALES",
                "US_UNEMPLOYMENT",
                "US_FED_TARGET_RANGE",
            ]

            def snapshot(previous=None):
                return read_snapshot(
                    session, "official-macro-fixture", touch=False, previous=previous
                )

            def stage(name, data, **kwargs):
                check(
                    name,
                    [{"expected": list(data.values()), "ids": ids if name == "EMPTY" else []}],
                    **kwargs,
                )

            empty = snapshot()
            assert read() == {}
            stage("EMPTY", {})
            assert run("bls_calendar", calendar) == "stored"
            for task, payload in payloads().items():
                assert run(task, payload) == "stored"
                assert run(task, payload) == "not_due"
            first_cutoff = now()
            first = read()
            assert len(first) == 9
            assert first["US_CPI:2026-10"]["period_match"]["event_key"] == "r04-cpi"
            assert first["US_CPI:2026-10"]["actual"] == "321.5"
            assert first["US_NONFARM_PAYROLL:2026-10"]["unit"] == "thousand"
            assert all(row["released_at"] is None for row in first.values())
            assert first["FED_TARGET_LOWER:2026-11-26"]["fred_realtime_start"] == "2026-11-27"
            assert first["FED_TARGET_LOWER:2026-11-26"]["link_status"] == "not_applicable"
            assert all(row["forecast"] is None for row in first.values())
            initial = snapshot(empty)
            assert initial.official_revision_counts == {"bls": 4, "bea": 2, "census": 1, "fred": 2}
            assert initial.snapshot.meta.versions == empty.snapshot.meta.versions
            assert changes(empty, initial)[0].startswith("event: market.refresh")
            stage("INITIAL", first, refresh=True)
            for task, payload in payloads().items():
                due(task)
                assert run(task, payload) == "stored"
            assert read() == first, "identical response must not change PIT timestamps"
            assert changes(initial, snapshot(initial)) == []
            for task, payload in payloads(True).items():
                due(task)
                assert run(task, payload) == "stored"
            revised = read()
            expected = {
                "US_CPI:2026-10": "321.75",
                "US_GDP:2026Q3": "2.5",
                "US_PCE:2026M10": "0.4",
                "US_RETAIL_SALES:2026-10": "-0.2",
                "FED_TARGET_LOWER:2026-11-26": "3.25",
                "FED_TARGET_UPPER:2026-11-26": "3.5",
            }
            for key, value in expected.items():
                assert revised[key]["actual"] == value and revised[key]["revision"] == 2
                assert revised[key]["first_seen_at"] > first[key]["first_seen_at"]
                assert revised[key]["released_at"] is None
            assert read(as_of=first_cutoff.isoformat()) == first
            latest = snapshot(initial)
            assert sum(latest.official_revision_counts.values()) == 15
            assert changes(initial, latest)[0].startswith("event: market.refresh")
            stage("REVISED", revised, refresh=True)
            # A delayed, older observation cannot overwrite the latest revision.
            due("bea_gdp")
            assert run("bea_gdp", payloads()["bea_gdp"], captured=first_cutoff) == "failed"
            assert read()["US_GDP:2026Q3"]["actual"] == "2.5"
            grant("fred", False)
            assert read(source_id="fred") == {}
            assert run("fred_lower", payloads()["fred_lower"]) == "blocked"
            assert "authorization_changed" in changes(latest, snapshot(latest))[0]
            stage("FRED_REVOKED", read(), resync="authorization_changed")
            api.cookies.set("__Host-autoaxe-sid", other_session)
            assert read() == {}
            api.cookies.set("__Host-autoaxe-sid", session)
            for source in ("bls", "bea", "census"):
                grant(source, False)
            assert read(as_of=first_cutoff.isoformat()) == {}
            stage("ALL_REVOKED", {}, resync="authorization_changed")

        with psycopg.connect(reader) as conn:
            assert (
                conn.execute("SELECT count(*) FROM indicators.event_calendar").fetchone()[0] == 15
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM indicators.event_calendar "
                    "WHERE provenance->>'content_hash' IS NOT NULL"
                ).fetchone()[0]
                == 15
            )
        print("R04_OFFICIAL_FIXTURE_E2E 9 identities; 6 revisions; no external HTTP", flush=True)

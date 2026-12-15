"""Opt-in actual public BLS v1 response -> existing poll -> PG17 -> HTTPS UI.

One bounded public query, no credentials or operating grant. The archived CPI
value is independently observed historical evidence, not a backdated ledger row.
No synthetic corrections are attributed to BLS. No repeated live request.
"""

import hashlib
import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from r15_selection_browser import selection_browser
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.macro_sources import BLS_IDS
from autoaxe.application.official_macro import BLS_ENDPOINT, MAX_RESPONSE_BYTES, OfficialSourceError
from autoaxe.application.official_poll import fetch_release, poll_once
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
ARCHIVE_KEY = "US_CPI:2026-11"
ARCHIVE_INDEX = Decimal("336.040")
ARCHIVE_SHA = "c2695ca1b91c7db17593d57c91713566b9d3a89ad6665a96ca060413f10f7c73"
PATH = "/api/v1/dashboard/official-events"


class ObservedStream(httpx.SyncByteStream):
    def __init__(self, inner):
        self.inner = inner
        self.body = bytearray()
        self.complete = False

    def __iter__(self):
        for chunk in self.inner:
            if len(self.body) + len(chunk) > MAX_RESPONSE_BYTES:
                raise OfficialSourceError("fixture raw evidence budget exceeded")
            self.body.extend(chunk)
            yield chunk
        self.complete = True
        print(
            "BLS_ACTUAL_BYTES_SHA256",
            len(self.body),
            hashlib.sha256(self.body).hexdigest(),
            flush=True,
        )

    def close(self):
        self.inner.close()


class ObservedTransport(httpx.BaseTransport):
    """Observe actual transport without altering its responses or allowing retries."""

    def __init__(self):
        self.inner = httpx.HTTPTransport(retries=0, trust_env=False)
        self.calls = 0
        self.capture = None

    def handle_request(self, request):
        self.calls += 1
        assert self.calls == 1
        assert request.method == "POST" and str(request.url) == BLS_ENDPOINT
        assert json.loads(request.content) == {"seriesid": list(BLS_IDS)}
        assert "authorization" not in request.headers and "cookie" not in request.headers
        assert request.headers["accept-encoding"] == "identity"
        response = self.inner.handle_request(request)
        print(
            "BLS_ACTUAL_HTTP",
            json.dumps(
                {
                    "status": response.status_code,
                    "date": response.headers.get("date"),
                    "media": response.headers.get("content-type"),
                    "encoding": response.headers.get("content-encoding", "identity"),
                    "etag": response.headers.get("etag"),
                    "last_modified": response.headers.get("last-modified"),
                }
            ),
            flush=True,
        )
        self.capture = ObservedStream(response.stream)
        response.stream = self.capture
        return response

    def close(self):
        self.inner.close()


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_TEST_BLS_LIVE") != "1", reason="explicit public query opt-in"
)
def test_actual_bls_archive_comparison_and_browser(monkeypatch, tmp_path):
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
        passwords = provision(admin, ROOT / "apps/backend/alembic.ini")

        def dsn(db, suffix):
            role = db + "_" + suffix
            return psycopg.conninfo.make_conninfo(
                **address, dbname=db, user=role, password=passwords[role]
            )

        market = dsn("autoaxe_market", "runtime")
        reader = dsn("autoaxe_market", "read")
        app = dsn("autoaxe_app", "runtime")
        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|bls-owner", issuer + "|bls-other"

        def grant(approved):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    "bls",
                    approved=approved,
                    fetch=approved,
                    storage=approved,
                    trading=False,
                    redistribution=False,
                    evidence="disposable BLS public API v1 fixture; no operating entitlement",
                )

        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            stamp = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            session, _ = create_session(conn, owner, issuer, stamp + timedelta(hours=1))
            other_session, _ = create_session(conn, other, issuer, stamp + timedelta(hours=1))
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        transport = ObservedTransport()
        receipts = []

        def receipt():
            stamp = datetime.now(UTC)
            receipts.append(stamp)
            print("BLS_ACTUAL_RECEIPT", stamp.isoformat(), flush=True)
            return stamp

        with (
            httpx.Client(transport=transport, trust_env=False, follow_redirects=False) as upstream,
            TestClient(create_app(), base_url="https://testserver") as api,
        ):

            def run():
                return poll_once(
                    market,
                    "bls_actual",
                    lambda permit: fetch_release("bls_actual", upstream, permit, clock=receipt),
                )

            assert run() == "blocked" and transport.calls == 0
            grant(True)
            assert api.get(PATH).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", session)

            def read(**params):
                result = api.get(PATH, params={"limit": 30, "source_id": "bls", **params})
                assert result.status_code == 200
                return result.json()["data"]

            with psycopg.connect(reader) as conn:
                before = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            assert read() == []
            with selection_browser(
                monkeypatch,
                tmp_path,
                session,
                label="BLS_ACTUAL",
                script="r15-official.mjs",
                stage_timeout=100,
            ) as check:
                check(
                    "EMPTY",
                    [
                        {
                            "expected": [],
                            "ids": ["US_CPI", "US_NONFARM_PAYROLL", "US_UNEMPLOYMENT"],
                        }
                    ],
                )
                outcome = run()
                print("BLS_ACTUAL_POLL", outcome, flush=True)
                assert outcome == "stored"
                assert transport.calls == 1 and transport.capture.complete
                assert len(receipts) == 1 and receipts[0] > before
                # Independently inspect exact returned wire bytes (identity encoding).
                original = json.loads(transport.capture.body)
                expected = {}
                for series in original["Results"]["series"]:
                    metric, unit = BLS_IDS[series["seriesID"]]
                    for row in series["data"]:
                        key = f"{metric}:{row['year']}-{row['period'][1:]}"
                        assert key not in expected
                        expected[key] = (
                            None if row["value"] == "-" else Decimal(row["value"]),
                            unit,
                        )
                with psycopg.connect(reader) as conn:
                    after = conn.execute("SELECT clock_timestamp()").fetchone()[0]
                    assert before < receipts[0] <= after, "receipt/DB clock incompatibility"
                    records = conn.execute(
                        "SELECT event_uid,actual,unit,released_at,first_seen_at,available_at,"
                        "revision,provenance FROM indicators.event_calendar WHERE source_id='bls'"
                    ).fetchall()
                    assert len(records) == len(expected)
                    for key, actual, unit, released, first, available, revision, proof in records:
                        assert (actual, unit) == expected[key]
                        assert released is None and first == available == receipts[0]
                        assert revision == 1 and len(proof["content_hash"]) == 64
                    old_first = conn.execute(
                        "SELECT event_uid FROM indicators.event_calendar WHERE source_id='bls' "
                        "ORDER BY available_at DESC,source_id,event_uid LIMIT 30"
                    ).fetchall()
                print(
                    "BLS_ACTUAL_COUNTS",
                    len(records),
                    "old_page_metrics",
                    sorted({key.split(":")[0] for (key,) in old_first}),
                    flush=True,
                )
                assert ARCHIVE_KEY in expected and expected[ARCHIVE_KEY][0] is not None
                print(
                    "BLS_ARCHIVE_COMPARISON",
                    json.dumps(
                        {
                            "key": ARCHIVE_KEY,
                            "archived_value": str(ARCHIVE_INDEX),
                            "archive_sha256": ARCHIVE_SHA,
                            "current_api_value": str(expected[ARCHIVE_KEY][0]),
                            "same_value": expected[ARCHIVE_KEY][0] == ARCHIVE_INDEX,
                            "historical_first_availability_verified": False,
                        }
                    ),
                    flush=True,
                )
                assert read(as_of=before.isoformat()) == []
                rows = read()
                # Available_at primary; same-batch periods newest first, then stable key.
                ordered = sorted(
                    sorted(expected), key=lambda key: key.rsplit(":", 1)[1], reverse=True
                )[:30]
                assert [r["event_key"] for r in rows] == ordered
                for metric, _ in BLS_IDS.values():
                    latest = max(key for key in expected if key.startswith(metric + ":"))
                    assert latest in ordered
                for row in rows:
                    value, unit = expected[row["event_key"]]
                    assert (Decimal(row["actual"]) if row["actual"] is not None else None) == value
                    assert row["unit"] == unit and row["released_at"] is None
                assert run() == "not_due" and transport.calls == 1
                check("ACTUAL_VISIBLE", [{"expected": rows}], refresh=True)
                api.cookies.set("__Host-autoaxe-sid", other_session)
                assert read() == []
                api.cookies.set("__Host-autoaxe-sid", session)
                grant(False)
                assert run() == "blocked" and transport.calls == 1
                assert read() == [] and read(as_of=after.isoformat()) == []
                check("SOURCE_REVOKED", [{"expected": []}], resync="authorization_changed")
                print("BLS_ACTUAL_E2E_PASS", len(records), flush=True)

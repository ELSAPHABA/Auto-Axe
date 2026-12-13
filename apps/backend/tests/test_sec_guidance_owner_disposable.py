"""R06: synthetic SEC discovery/exhibit/review chain with actual isolated PG17."""

import hashlib
import json
import os
import secrets
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from r15_selection_browser import selection_browser
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.application.document_scheduler import scan_once
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.reviewed_documents import CompanyGuidance
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.document_store import candidate_payload, promote_review, record_review
from autoaxe.infrastructure.market_store import PermissionDenied, set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
CIK = "0001045810"
EVIDENCE = "R06 synthetic SEC transport only"


@pytest.mark.integration
def test_sec_scan_review_history_and_owner(monkeypatch, tmp_path):
    browser_enabled = os.getenv("AUTOAXE_R15_GUIDANCE_BROWSER") == "1"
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

        def grant(approved):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    "sec_edgar",
                    approved=approved,
                    fetch=approved,
                    storage=approved,
                    redistribution=False,
                    trading=False,
                    evidence=EVIDENCE,
                )

        def due():
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.official_poll_slots SET next_requested_at=clock_timestamp() "
                    "WHERE task_id='document:sec_edgar'"
                )

        base = now()
        acceptances = [base - timedelta(days=2), base - timedelta(days=1)]
        accessions = ["0001045810-26-000901", "0001045810-26-000902"]
        calls = []
        count = 1
        bodies = [
            "<h2>Second Quarter of Fiscal 2027 Outlook</h2>"
            "<p>Outlook for the second quarter of fiscal 2027 is as follows:</p>"
            "<p>GAAP and non-GAAP gross margins are expected to be 70.0% and 72.5%, "
            "respectively, plus or minus 50 basis points.</p>"
            "<p>FY2027Q2 GAAP revenue outlook: 10 to 12 USD billion.</p>"
            "<p>FY2027Q2 adjusted EPS guidance: 0.5 to 0.8 USD/share.</p>",
            "<p>FY2027Q2 GAAP revenue outlook: 11 to 13 USD billion.</p>",
        ]

        def response(req):
            calls.append(str(req.url))
            if req.url.host == "data.sec.gov":
                assert req.url.path == f"/submissions/CIK{CIK}.json"
                raw = json.dumps(
                    {
                        "cik": 1045810,
                        "filings": {
                            "recent": {
                                "form": ["8-K", "8-K/A"][:count],
                                "items": ["2.02,9.01", "9.01, 2.02"][:count],
                                "accessionNumber": accessions[:count],
                                "acceptanceDateTime": [v.isoformat() for v in acceptances[:count]],
                            }
                        },
                    }
                ).encode()
                media = "application/json"
            else:
                assert req.url.host == "www.sec.gov"
                i = next(i for i, a in enumerate(accessions) if a.replace("-", "") in req.url.path)
                if req.url.path.endswith("-index.htm"):
                    raw = (
                        b'<tr><td>2</td><td>Report</td><td><a href="outlook.htm">File</a></td>'
                        b"<td>EX-99.1</td><td>100</td></tr>"
                    )
                else:
                    assert req.url.path.endswith("/outlook.htm")
                    raw = bodies[i].encode()
                media = "text/html"
            return httpx.Response(
                200, stream=httpx.ByteStream(raw), headers={"content-type": media}
            )

        def scan():
            # The official_documents module shares Python's time module with
            # the HTTPS harness. Limit the fixture's skipped delays to scans.
            with (
                monkeypatch.context() as patch,
                httpx.Client(transport=httpx.MockTransport(response), trust_env=False) as client,
            ):
                patch.setattr("autoaxe.adapters.official_documents.time.sleep", lambda _: None)
                return scan_once(
                    writer,
                    client,
                    "sec_edgar",
                    ciks=(CIK,),
                    contact="fixture@example.test",
                    clock=now,
                )

        with pytest.raises(PermissionDenied):
            scan()
        assert calls == []
        grant(True)
        first_scan = scan()
        assert first_scan.capture is not None and first_scan.capture.parse_status == "parsed"
        assert len(calls) == 3
        with pytest.raises(PermissionDenied, match="not due"):
            scan()
        assert len(calls) == 3

        def candidate(accession):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                row = conn.execute(
                    "SELECT id,candidate,raw_sha256 FROM ops.official_document_inbox "
                    "WHERE document_key=%s",
                    (f"{CIK}:{accession}",),
                ).fetchone()
            policy = CompanyGuidance.model_validate({**row[1], "capture_id": row[0]})
            return policy, row[2]

        first, raw_hash = candidate(accessions[0])
        assert raw_hash == hashlib.sha256(bodies[0].encode()).hexdigest()
        assert len(first.values) == 4
        legacy = first.model_copy(update={"capture_id": None})
        expected = legacy.model_dump(mode="json")
        expected.pop("capture_id")
        assert candidate_payload(legacy) == expected

        def review(item):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                return record_review(
                    conn,
                    item,
                    expected_hash=canonical_sha256(candidate_payload(item)),
                    reviewer_ref="fixture independent reviewer",
                    evidence_ref=EVIDENCE,
                )

        def promote(rid):
            with psycopg.connect(writer) as conn:
                return promote_review(conn, rid)

        with pytest.raises(PermissionDenied, match="capture evidence mismatch"):
            review(first.model_copy(update={"capture_id": uuid4()}))
        with pytest.raises(PermissionDenied, match="capture evidence mismatch"):
            review(first.model_copy(update={"document_sha256": "0" * 64}))
        with pytest.raises(PermissionDenied, match="capture candidate mismatch"):
            review(first.model_copy(update={"issued_at": None}))

        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|r06-owner", issuer + "|r06-other"
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            sid, _ = create_session(conn, owner, issuer, now() + timedelta(hours=1))
            other_sid, _ = create_session(conn, other, issuer, now() + timedelta(hours=1))
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)

        path = "/api/v1/dashboard/corporate-guidance"
        with TestClient(create_app(), base_url="https://testserver") as api, ExitStack() as stack:
            assert api.get(path).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", sid)

            def read(**params):
                result = api.get(path, params=params)
                assert result.status_code == 200, result.text
                return result.json()["data"]

            assert read() == []
            check = (
                stack.enter_context(
                    selection_browser(
                        monkeypatch,
                        tmp_path,
                        sid,
                        label="SEC_GUIDANCE",
                        script="r15-guidance.mjs",
                        stage_timeout=100,
                    )
                )
                if browser_enabled
                else lambda *a, **kw: None
            )

            def snapshot(previous=None):
                return read_snapshot(sid, "sec-guidance-fixture", touch=False, previous=previous)

            empty = snapshot()
            assert empty.guidance_counts == {"sec_edgar": 0}
            check("CAPTURE_HIDDEN", [])
            rid = review(first)
            before_promotion = now()
            assert read() == []
            assert snapshot(empty).guidance_counts == empty.guidance_counts
            check("REVIEW_HIDDEN", [])
            assert promote(rid) == "promoted"
            assert promote(rid) == "duplicate"
            initial = read()
            assert len(initial) == 4
            assert read(as_of=before_promotion.isoformat()) == []
            for row in initial:
                assert row["review_id"] == rid and row["raw_sha256"] == raw_hash
                assert row["capture_id"] == str(first.capture_id)
                assert row["document_sha256"] == first.document_sha256
                assert datetime.fromisoformat(row["sec_accepted_at"]) == acceptances[0]
            assert {(r["metric"], r["basis"], r["low"], r["high"]) for r in initial} == {
                ("gross_margin", "GAAP", "69.5", "70.5"),
                ("gross_margin", "ADJUSTED", "72", "73"),
                ("revenue", "GAAP", "10000000000", "12000000000"),
                ("eps", "ADJUSTED", "0.5", "0.8"),
            }
            published = snapshot(empty)
            assert published.guidance_counts == {"sec_edgar": 4}
            assert published.snapshot.meta.versions == empty.snapshot.meta.versions
            assert changes(empty, published)[0].startswith("event: market.refresh")
            check("PUBLISHED", initial, refresh=True)
            prior = now()
            count = 2
            due()
            second_scan = scan()
            assert second_scan.capture is not None
            assert len(calls) == 6
            second, _ = candidate(accessions[1])
            second_id = review(second)
            assert read() == initial
            assert snapshot(published).guidance_counts == published.guidance_counts
            check("AMENDMENT_HIDDEN", initial)
            assert promote(second_id) == "promoted"
            all_rows = read()
            assert len(all_rows) == 5
            assert read(as_of=prior.isoformat()) == initial
            assert [r["low"] for r in all_rows if r["metric"] == "revenue"] == [
                "11000000000",
                "10000000000",
            ]
            amended = snapshot(published)
            assert amended.guidance_counts == {"sec_edgar": 5}
            assert changes(published, amended)[0].startswith("event: market.refresh")
            check("AMENDED", all_rows, refresh=True)
            due()
            assert scan().capture is None
            assert len(calls) == 7  # discovery only; already-seen exhibits not fetched
            # An independent review cannot silently overwrite the same filing scope.
            conflicting_value = first.values[-1].model_copy(update={"low": "0.6"})
            conflict = first.model_copy(update={"values": [conflicting_value]})
            conflicting_review = review(conflict)
            with pytest.raises(ValueError, match="conflicting guidance"):
                promote(conflicting_review)
            assert read() == all_rows
            assert changes(amended, snapshot(amended)) == []
            api.cookies.set("__Host-autoaxe-sid", other_sid)
            assert read() == []
            api.cookies.set("__Host-autoaxe-sid", sid)
            grant(False)
            assert read() == []
            assert read(as_of=prior.isoformat()) == []
            assert "authorization_changed" in changes(amended, snapshot(amended))[0]
            check("REVOKED", [], resync="authorization_changed")
            with pytest.raises(PermissionDenied):
                promote(second_id)

        with psycopg.connect(reader) as conn:
            assert (
                conn.execute("SELECT count(*) FROM indicators.corporate_guidance").fetchone()[0]
                == 5
            )

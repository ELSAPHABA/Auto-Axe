"""R15-B: independent issuer and exchange evidence, no live provider calls."""

import hashlib
import json
import os
import secrets
import sys
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from r15_selection_browser import selection_browser
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.application.document_scheduler import capture_ir_once, parse_ir_plan, scan_once
from autoaxe.domain.calendars import FamilyState, third_friday
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.expiry_evidence import ET, ExpiryClaim
from autoaxe.domain.reviewed_documents import GuidanceValue, IssuerGuidance, validate_ir_url
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.document_review_cli import main as review_cli
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.document_store import candidate_payload, promote_review, record_review
from autoaxe.infrastructure.expiry_session_store import review_calendar, submit_calendar
from autoaxe.infrastructure.expiry_store import review_expiry, submit_expiry
from autoaxe.infrastructure.market_store import PermissionDenied, set_permission
from autoaxe.infrastructure.sessions import create_session

IR = (
    "https://nvidianews.nvidia.com/news/"
    "nvidia-announces-financial-results-for-third-quarter-fiscal-2026"
)
CBOE = "https://www.cboe.com/tradable-products/sp-500/spx-options/spx-specifications/"
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"


def claim(target):
    return ExpiryClaim(
        target,
        "INDEX_OPTION",
        "cboe_expiry",
        "synthetic-spx",
        FamilyState.YES,
        target,
        "SPX-FIXTURE",
        target,
        None,
        None,
        None,
        "AM",
        CBOE,
        "synthetic contract-specific proof",
        False,
        last_trade_date=target - timedelta(days=1),
        settlement_date=target,
    )


def test_new_source_identity_boundaries():
    validate_ir_url(IR)
    assert parse_ir_plan([IR]) == (IR,)
    for invalid in ([], [IR, IR], [None], [IR + "?x=1"]):
        with pytest.raises(ValueError):
            parse_ir_plan(invalid)
    for url in (
        IR + "?x=1",
        IR.replace("https://", "http://"),
        IR.replace("nvidianews.nvidia.com", "example.test"),
    ):
        with pytest.raises(ValueError):
            validate_ir_url(url)
    target = third_friday(2027, 3)
    item = claim(target)
    with pytest.raises(ValueError, match="wrong official source"):
        replace(item, family="INDEX_FUTURE")
    with pytest.raises(ValueError, match="market-wide absence"):
        replace(item, family_coverage=True)
    with pytest.raises(ValueError, match="market-wide absence"):
        replace(
            item,
            status=FamilyState.NO,
            contract_ref=None,
            nominal_expiry_date=None,
            last_trade_date=None,
            settlement_date=None,
            settlement_basis=None,
        )
    with pytest.raises(ValueError, match="official document URL"):
        replace(item, source_url="https://www.theocc.com/fixture")


@pytest.mark.integration
def test_independent_ir_and_cboe_owner_evidence(monkeypatch, tmp_path, capsys):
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
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role):
            user = db + "_" + role
            return psycopg.conninfo.make_conninfo(
                **address, dbname=db, user=user, password=passwords[user]
            )

        writer, reader = dsn("autoaxe_market", "runtime"), dsn("autoaxe_market", "read")
        app = dsn("autoaxe_app", "runtime")

        def now():
            with psycopg.connect(reader) as conn:
                return conn.execute("SELECT clock_timestamp()").fetchone()[0]

        def capture_clock():
            # Synthetic transport and PIT assertions share the disposable DB clock.
            # Measure, but do not alter or assume the host/DB clock relationship.
            before = datetime.now(UTC)
            db_time = now()
            after = datetime.now(UTC)
            with capsys.disabled():
                print(
                    f"R15-B capture clock: host_before={before.isoformat()} "
                    f"db={db_time.isoformat()} host_after={after.isoformat()} "
                    f"host_before_minus_db_s={(before - db_time).total_seconds():+.6f} "
                    f"host_after_minus_db_s={(after - db_time).total_seconds():+.6f}"
                )
            return db_time

        def grant(source, approved=True):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    source,
                    approved=approved,
                    fetch=approved and source != "cboe_expiry",
                    storage=approved,
                    redistribution=False,
                    trading=False,
                    evidence="synthetic R15-B",
                )
                return conn.execute(
                    "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                    (source,),
                ).fetchone()[0]

        def due():
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.official_poll_slots SET next_requested_at="
                    "clock_timestamp()-interval '1 second' WHERE task_id='document:nvda_ir'"
                )

        def capture(low, *, scheduled=False):
            raw = f"<p>Synthetic issuer GAAP revenue outlook {low}</p>".encode()
            calls = []

            def response(req):
                calls.append(str(req.url))
                assert str(req.url) == IR
                return httpx.Response(
                    200, stream=httpx.ByteStream(raw), headers={"content-type": "text/html"}
                )

            with httpx.Client(trust_env=False, transport=httpx.MockTransport(response)) as client:
                result = (
                    scan_once(writer, client, "nvda_ir", ir_plan=(IR,), clock=capture_clock).capture
                    if scheduled
                    else capture_ir_once(writer, client, IR, clock=capture_clock).capture
                )
                assert result is not None and result.candidate is None
                assert result.parse_status == "review_required"
                with pytest.raises(PermissionDenied, match="not due"):
                    capture_ir_once(writer, client, IR, clock=capture_clock)
                assert calls == [IR]
            with psycopg.connect(writer) as conn:
                row = conn.execute(
                    "SELECT id,captured_at,permission_version FROM ops.official_document_inbox "
                    "WHERE source_id='nvda_ir' AND raw_sha256=%s "
                    "ORDER BY captured_at DESC LIMIT 1",
                    (result.raw_sha256,),
                ).fetchone()
                assert row[1:] == (result.captured_at, ir_version)
            return IssuerGuidance(
                capture_id=row[0],
                source_url=IR,
                document_sha256=hashlib.sha256(result.text.encode()).hexdigest(),
                first_seen_at=result.captured_at,
                values=[
                    GuidanceValue(
                        fiscal_period="FY2026Q4",
                        metric="revenue",
                        basis="GAAP",
                        low=low,
                        high="20",
                        unit="USD",
                    )
                ],
            )

        def approve(candidate):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                # Mirror the production grant predicate for diagnostic evidence;
                # record_review below still independently enforces it under lock.
                eligible = conn.execute(
                    "SELECT permission_version,clock_timestamp() FROM catalog.source_registry "
                    "WHERE source_id='nvda_ir' AND permission_status='approved' AND enabled "
                    "AND free_only AND allow_fetch AND allow_storage "
                    "AND verified_at IS NOT NULL AND length(trim(evidence_ref))>0"
                ).fetchone()
                assert eligible is not None and eligible[0] == ir_version
                delta = (eligible[1] - candidate.first_seen_at).total_seconds()
                with capsys.disabled():
                    print(
                        f"R15-B review evidence: version={eligible[0]} "
                        f"capture={candidate.first_seen_at.isoformat()} "
                        f"db={eligible[1].isoformat()} "
                        f"db_minus_capture_s={delta:+.6f}"
                    )
                assert candidate.first_seen_at <= eligible[1]
                return record_review(
                    conn,
                    candidate,
                    expected_hash=canonical_sha256(candidate_payload(candidate)),
                    reviewer_ref="independent fixture",
                    evidence_ref="synthetic",
                )

        def promote(review_id):
            with psycopg.connect(writer) as conn:
                return promote_review(conn, review_id)

        with psycopg.connect(reader) as conn:
            rows = conn.execute(
                "SELECT source_id,permission_status,enabled,allow_fetch,allow_storage "
                "FROM catalog.source_registry "
                "WHERE source_id IN ('nvda_ir','cboe_expiry') ORDER BY source_id"
            ).fetchall()
            assert rows == [
                ("cboe_expiry", "unverified", False, False, False),
                ("nvda_ir", "unverified", False, False, False),
            ]
        grant("sec_edgar")
        with httpx.Client(
            trust_env=False,
            transport=httpx.MockTransport(
                lambda _: pytest.fail("SEC grant must not authorize direct IR")
            ),
        ) as client:
            with pytest.raises(PermissionDenied):
                capture_ir_once(writer, client, IR, clock=capture_clock)
        ir_version = grant("nvda_ir")
        candidate = capture("10", scheduled=True)
        due()
        with httpx.Client(
            trust_env=False,
            transport=httpx.MockTransport(
                lambda _: pytest.fail("seen issuer document must not refetch")
            ),
        ) as client:
            assert (
                scan_once(writer, client, "nvda_ir", ir_plan=(IR,), clock=capture_clock).capture
                is None
            )
        values_file = tmp_path / "values.json"
        values_file.write_text(
            json.dumps([v.model_dump(mode="json") for v in candidate.values]), encoding="utf-8"
        )
        monkeypatch.setenv(
            "AUTOAXE_DOCUMENT_REVIEW_ADMIN_DSN",
            psycopg.conninfo.make_conninfo(admin, dbname="autoaxe_market"),
        )
        monkeypatch.setattr(
            sys, "argv", ["review", "prepare-ir", str(candidate.capture_id), str(values_file)]
        )
        capsys.readouterr()
        review_cli()
        prepared = IssuerGuidance.model_validate_json(capsys.readouterr().out)
        assert prepared == candidate
        with pytest.raises(PermissionDenied, match="issuer capture evidence"):
            approve(candidate.model_copy(update={"capture_id": uuid4()}))
        with pytest.raises(PermissionDenied, match="issuer capture evidence"):
            approve(candidate.model_copy(update={"document_sha256": "0" * 64}))
        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|r15b-owner", issuer + "|r15b-other"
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
        today = now().astimezone(ET).date()
        target = min(
            third_friday(y, m)
            for y in (today.year, today.year + 1)
            for m in (3, 6, 9, 12)
            if third_friday(y, m) > today + timedelta(days=3)
        )
        item = claim(target)
        with psycopg.connect(writer) as conn:
            with pytest.raises(PermissionDenied):
                submit_expiry(conn, item, submitter_ref="fixture", expected_permission_version=1)
        version = grant("cboe_expiry")
        with TestClient(create_app(), base_url="https://testserver") as api, ExitStack() as stack:
            path = "/api/v1/dashboard/corporate-guidance"
            expiry = "/api/v1/dashboard/expiry-calendar"
            assert api.get(path).status_code == api.get(expiry).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", sid)

            def read(path, **params):
                response = api.get(path, params=params)
                assert response.status_code == 200, response.text
                return response.json()

            assert not read(path)["data"]
            browser_dir = tmp_path / "guidance-web"
            browser_dir.mkdir()
            check = (
                stack.enter_context(
                    selection_browser(
                        monkeypatch,
                        browser_dir,
                        sid,
                        label="IR_GUIDANCE",
                        script="r15-guidance.mjs",
                        stage_timeout=100,
                    )
                )
                if browser_enabled
                else lambda *a, **kw: None
            )

            def snapshot(previous=None):
                return read_snapshot(sid, "ir-guidance-fixture", touch=False, previous=previous)

            empty = snapshot()
            assert empty.guidance_counts == {"sec_edgar": 0, "nvda_ir": 0}
            check("CAPTURE_HIDDEN", [])
            rid = approve(candidate)
            before = now()
            assert not read(path)["data"]
            assert snapshot(empty).guidance_counts == empty.guidance_counts
            check("REVIEW_HIDDEN", [])
            assert promote(rid) == "promoted" and promote(rid) == "duplicate"
            first = read(path)["data"]
            assert len(first) == 1 and first[0]["source_id"] == "nvda_ir"
            assert first[0]["accession"] is first[0]["sec_accepted_at"] is None
            assert len(first[0]["document_ref"]) == 64 and first[0]["issued_at"] is None
            assert not read(path, as_of=before.isoformat())["data"]
            assert (
                first[0]["raw_sha256"]
                == hashlib.sha256(b"<p>Synthetic issuer GAAP revenue outlook 10</p>").hexdigest()
            )
            assert first[0]["capture_id"] == str(candidate.capture_id)
            assert first[0]["review_id"] == rid
            assert (first[0]["low"], first[0]["high"], first[0]["basis"]) == ("10", "20", "GAAP")
            published = snapshot(empty)
            assert published.guidance_counts == {"sec_edgar": 0, "nvda_ir": 1}
            assert published.snapshot.meta.versions == empty.snapshot.meta.versions
            assert changes(empty, published)[0].startswith("event: market.refresh")
            check("PUBLISHED", first, refresh=True)
            cutoff = now()
            due()
            revised = capture("11")
            second_rid = approve(revised)
            assert read(path)["data"] == first
            assert snapshot(published).guidance_counts == published.guidance_counts
            check("CORRECTION_HIDDEN", first)
            assert promote(second_rid) == "promoted"
            all_rows = read(path)["data"]
            assert len(all_rows) == 2
            assert [r["low"] for r in all_rows] == ["11", "10"]
            assert len({r["document_ref"] for r in all_rows}) == 2
            assert all(r["accession"] is None and r["issued_at"] is None for r in all_rows)
            assert read(path, as_of=cutoff.isoformat())["data"] == first
            amended = snapshot(published)
            assert amended.guidance_counts == {"sec_edgar": 0, "nvda_ir": 2}
            assert changes(published, amended)[0].startswith("event: market.refresh")
            check("AMENDED", all_rows, refresh=True)
            conflict = candidate.model_copy(
                update={"values": [candidate.values[0].model_copy(update={"low": "12"})]}
            )
            with pytest.raises(ValueError, match="immutable IR document"):
                promote(approve(conflict))
            assert read(path)["data"] == all_rows
            assert changes(amended, snapshot(amended)) == []
            params = {"candidate_date": target.isoformat()}
            assert not read(expiry, **params)["evidence"]
            with psycopg.connect(writer) as conn:
                eid, rev, created = submit_expiry(
                    conn, item, submitter_ref="fixture", expected_permission_version=version
                )
                assert (rev, created) == (1, True)
            assert not read(expiry, **params)["evidence"]
            with psycopg.connect(writer) as conn:
                assert review_expiry(
                    conn,
                    eid,
                    "checked",
                    reviewer_ref="different reviewer",
                    reason="synthetic",
                    expected_permission_version=version,
                )
            expiry_rows = read(expiry, **params)
            assert expiry_rows["evidence"][0]["claim"]["source_id"] == "cboe_expiry"
            assert expiry_rows["sessions"][0]["event_type"] == "PENDING_VERIFICATION"
            assert expiry_rows["evidence"][0]["trading_days_to_expiry"] is None
            sessions = tuple(
                today + timedelta(days=i)
                for i in range(1, (target - today).days + 1)
                if (today + timedelta(days=i)).weekday() < 5
            )
            with psycopg.connect(writer) as conn:
                cid, _, _ = submit_calendar(
                    conn,
                    source_id="cboe_expiry",
                    family="INDEX_OPTION",
                    contract_ref=item.contract_ref,
                    coverage_start=today,
                    coverage_end=target,
                    sessions=sessions,
                    source_url=CBOE,
                    evidence_ref="synthetic",
                    submitter_ref="fixture",
                    permission_version=version,
                )
                assert review_calendar(
                    conn,
                    cid,
                    "checked",
                    reviewer_ref="different reviewer",
                    reason="synthetic",
                    permission_version=version,
                )
            assert read(expiry, **params)["evidence"][0]["trading_days_to_expiry"] == len(sessions)
            api.cookies.set("__Host-autoaxe-sid", other_sid)
            assert not read(path)["data"] and not read(expiry, **params)["evidence"]
            api.cookies.set("__Host-autoaxe-sid", sid)
            grant("nvda_ir")
            assert not read(path)["data"] and not read(path, as_of=cutoff.isoformat())["data"]
            rotated = snapshot(amended)
            assert rotated.guidance_counts == {"sec_edgar": 0, "nvda_ir": 0}
            assert "authorization_changed" in changes(amended, rotated)[0]
            check("GRANT_ROTATED", [], resync="authorization_changed")
            grant("nvda_ir", False)
            grant("cboe_expiry", False)
            assert not read(path)["data"] and not read(expiry, **params)["evidence"]
            assert "authorization_changed" in changes(rotated, snapshot(rotated))[0]
            check("REVOKED", [], resync="authorization_changed")
            with pytest.raises(PermissionDenied):
                promote(rid)

"""Actual scheduler, disposable PG17, fixed synthetic HTTP discovery responses."""

import hashlib
import os
import secrets
from datetime import date, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from testcontainers.postgres import PostgresContainer

from autoaxe.application.document_scheduler import scan_once
from autoaxe.application.official_macro import OfficialSourceError
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.reviewed_documents import GuidanceValue, IssuerGuidance, PolicyDecision
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.document_store import candidate_payload, promote_review, record_review
from autoaxe.infrastructure.market_store import PermissionDenied, set_permission
from autoaxe.infrastructure.sessions import create_session

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
INDEX = {
    "fed": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
    "boe": "https://www.bankofengland.co.uk/monetary-policy-summary-and-minutes",
    "ecb": "https://www.ecb.europa.eu/rss/press.html",
    "nvda_ir": "https://nvidianews.nvidia.com/cats/press_release.xml",
}
URL = {
    "fed": "https://www.federalreserve.gov/newsevents/pressreleases/monetary20251210a.htm",
    "boe": "https://www.bankofengland.co.uk/monetary-policy-summary-and-minutes/2025/december-2025",
    "ecb": "https://www.ecb.europa.eu/press/pr/date/2025/html/ecb.mp251218~58b0e415a6.en.html",
    "nvda_ir": "https://nvidianews.nvidia.com/news/"
    "nvidia-announces-financial-results-for-third-quarter-fiscal-2025",
}
DAYS = {"fed": date(2025, 12, 10), "boe": date(2025, 12, 17), "ecb": date(2025, 12, 18)}
IR_TITLE = "NVIDIA Announces Financial Results for Third Quarter Fiscal 2025"
BODY = {
    "fed": b"<h1>Federal Reserve issues FOMC statement</h1><p>December 10, 2025</p>"
    b"<p>Synthetic federal funds rate context.</p>",
    "boe": b"<h1>Monetary Policy Summary and minutes</h1><p>17 December 2025</p>"
    b"<p>Synthetic Bank Rate context.</p>",
    "ecb": b"<h1>Monetary policy decisions</h1><p>18 December 2025</p>"
    b"<p>Synthetic deposit facility rate context.</p>",
    "nvda_ir": f"<h1>{IR_TITLE}</h1><p>Synthetic quarterly revenue results body.</p>".encode(),
}


def index_body(source):
    title = {
        "fed": "FOMC statement",
        "boe": "Monetary Policy Summary and minutes — 17 December 2025",
        "ecb": "Monetary policy decisions",
        "nvda_ir": IR_TITLE,
    }[source]
    if source in ("ecb", "nvda_ir"):
        entry = f"<item><title>{title}</title><link>{URL[source]}</link></item>"
        return f'<rss version="2.0"><channel>{entry}{entry}</channel></rss>'.encode()
    entry = f'<a href="{URL[source]}">{title}</a>'
    return (entry * 2).encode()


@pytest.mark.integration
def test_automatic_document_discovery_four_sources(monkeypatch):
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

        def dsn(db, suffix):
            user = db + "_" + suffix
            return psycopg.conninfo.make_conninfo(
                **address, dbname=db, user=user, password=passwords[user]
            )

        writer, reader = dsn("autoaxe_market", "runtime"), dsn("autoaxe_market", "read")
        app = dsn("autoaxe_app", "runtime")

        def now():
            with psycopg.connect(reader) as conn:
                return conn.execute("SELECT clock_timestamp()").fetchone()[0]

        def grant(source, enabled=True):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    source,
                    approved=enabled,
                    fetch=enabled,
                    storage=enabled,
                    redistribution=False,
                    trading=False,
                    evidence="synthetic discovery fixture",
                )
                return conn.execute(
                    "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                    (source,),
                ).fetchone()[0]

        def due(source, *, clear_circuit=False):
            # Test-only advance of the disposable slot; no host clock change.
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.official_poll_slots SET next_requested_at="
                    "clock_timestamp()-interval '1 second' WHERE task_id=%s",
                    ("document:" + source,),
                )
                if clear_circuit:
                    conn.execute("DELETE FROM ops.poll_circuits WHERE source_id=%s", (source,))

        def inbox(source):
            with psycopg.connect(writer) as conn:
                return conn.execute(
                    "SELECT id,document_key,source_url,raw_sha256,rendered_text,captured_at,"
                    "permission_version,parse_status,candidate,candidate_hash "
                    "FROM ops.official_document_inbox WHERE source_id=%s ORDER BY id",
                    (source,),
                ).fetchall()

        def reservation(source):
            with psycopg.connect(writer) as conn:
                return conn.execute(
                    "SELECT last_requested_at,next_requested_at,permission_version "
                    "FROM ops.official_poll_slots WHERE task_id=%s",
                    ("document:" + source,),
                ).fetchone()

        def circuit(source):
            with psycopg.connect(reader) as conn:
                return conn.execute(
                    "SELECT permission_version,blocked,retry_at,reason "
                    "FROM ops.poll_circuits WHERE source_id=%s",
                    (source,),
                ).fetchone()

        def cursor(source):
            with psycopg.connect(writer) as conn:
                return conn.execute(
                    "SELECT last_scope,checked_at FROM ops.official_document_scan_cursor "
                    "WHERE source_id=%s",
                    (source,),
                ).fetchone()

        def call(source, *, expected, error=None, fault=None, automatic=True, recheck=False):
            calls = []

            def handler(req):
                url = str(req.url)
                calls.append(url)
                assert len(calls) <= len(expected) and url == expected[len(calls) - 1]
                assert req.method == "GET" and req.headers["accept-encoding"] == "identity"
                if fault is not None and (replacement := fault(url)) is not None:
                    return replacement
                raw = index_body(source) if url == INDEX[source] else BODY[source]
                media = (
                    "application/rss+xml"
                    if url == INDEX[source] and source in ("ecb", "nvda_ir")
                    else "text/html"
                )
                return httpx.Response(
                    200, stream=httpx.ByteStream(raw), headers={"content-type": media}
                )

            plan = (
                {}
                if automatic
                else (
                    {"ir_plan": (URL[source],)}
                    if source == "nvda_ir"
                    else {"policy_plan": ((DAYS[source], URL[source]),)}
                )
            )
            with httpx.Client(trust_env=False, transport=httpx.MockTransport(handler)) as client:
                if error is None:
                    result = scan_once(
                        writer,
                        client,
                        source,
                        automatic=automatic,
                        recheck_revisions=recheck,
                        clock=now,
                        **plan,
                    )
                else:
                    with pytest.raises(error):
                        scan_once(
                            writer,
                            client,
                            source,
                            automatic=automatic,
                            recheck_revisions=recheck,
                            clock=now,
                            **plan,
                        )
                    result = None
            assert calls == expected
            return result

        def reserved(source):
            last, nxt, version = reservation(source)
            # The INSERT evaluates two separate clock_timestamp() calls.
            # A tiny positive SQL evaluation delay is valid; never accept a
            # shorter reservation or conceal a large clock discontinuity.
            assert timedelta(hours=6) <= nxt - last <= timedelta(hours=6, milliseconds=100)
            return version

        def approve(candidate):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                return record_review(
                    conn,
                    candidate,
                    expected_hash=canonical_sha256(candidate_payload(candidate)),
                    reviewer_ref="independent fixture reviewer",
                    evidence_ref="synthetic source",
                )

        # Default denied; even a matching index cannot be contacted without the grant.
        for source in INDEX:
            call(source, expected=[], error=PermissionDenied)
            assert inbox(source) == [] and reservation(source) is None
            grant(source)

        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|owner", issuer + "|other"
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            owner_sid, _ = create_session(conn, owner, issuer, now() + timedelta(hours=1))
            other_sid, _ = create_session(conn, other, issuer, now() + timedelta(hours=1))
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        candidates = []
        for source in INDEX:
            result = call(source, expected=[INDEX[source], URL[source]])
            capture = result.capture
            assert capture is not None and capture.candidate is None
            assert capture.parse_status == "review_required"
            expected_key = (
                hashlib.sha256(URL[source].encode()).hexdigest()
                if source == "nvda_ir"
                else DAYS[source].isoformat()
            )
            (row,) = inbox(source)
            assert row[1:] == (
                expected_key,
                URL[source],
                hashlib.sha256(BODY[source]).hexdigest(),
                capture.text,
                capture.captured_at,
                reserved(source),
                "review_required",
                None,
                None,
            )
            call(source, expected=[], error=PermissionDenied)
            due(source)
            assert call(source, expected=[INDEX[source]]).capture is None
            assert inbox(source) == [row]
            # Explicit plan must remain index-free, and must not recapture a seen URL.
            due(source)
            assert call(source, expected=[], automatic=False).capture is None
            assert inbox(source) == [row]
            if source == "fed":
                candidates.append(
                    PolicyDecision(
                        kind="fed_policy",
                        capture_id=row[0],
                        source_url=URL[source],
                        document_sha256=hashlib.sha256(capture.text.encode()).hexdigest(),
                        first_seen_at=capture.captured_at,
                        decision_date=DAYS[source],
                        low="3.5",
                        high="3.75",
                    )
                )
            elif source == "nvda_ir":
                candidates.append(
                    IssuerGuidance(
                        capture_id=row[0],
                        source_url=URL[source],
                        document_sha256=hashlib.sha256(capture.text.encode()).hexdigest(),
                        first_seen_at=capture.captured_at,
                        values=[
                            GuidanceValue(
                                fiscal_period="FY2025Q4",
                                metric="revenue",
                                basis="GAAP",
                                low="10",
                                high="20",
                                unit="USD",
                            )
                        ],
                    )
                )

        with TestClient(create_app(), base_url="https://testserver") as api:
            events, guidance = (
                "/api/v1/dashboard/official-events",
                "/api/v1/dashboard/corporate-guidance",
            )
            assert api.get(events).status_code == api.get(guidance).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", owner_sid)

            def read(path, **params):
                response = api.get(path, params=params)
                assert response.status_code == 200, response.text
                return response.json()["data"]

            assert not read(events) and not read(guidance)
            before_review = now()
            reviews = [approve(candidate) for candidate in candidates]
            assert not read(events) and not read(guidance)
            before_promote = now()
            for rid in reviews:
                with psycopg.connect(writer) as conn:
                    assert promote_review(conn, rid) == "promoted"
                    assert promote_review(conn, rid) == "duplicate"
            official = read(events)
            assert {row["event_key"]: row["actual"] for row in official} == {
                "FED_DECISION_TARGET_LOWER:2025-12-10": "3.5",
                "FED_DECISION_TARGET_UPPER:2025-12-10": "3.75",
            }
            assert all(
                row["released_at"] is None and row["rate_effective_date"] is None
                for row in official
            )
            (ir,) = read(guidance)
            assert ir["source_id"] == "nvda_ir" and ir["low"] == "10" and ir["high"] == "20"
            assert ir["accession"] is ir["sec_accepted_at"] is ir["issued_at"] is None
            # Rechecks are opt-in and retain the same version and review boundary.
            # A -> B -> B -> A: only the previously unseen body hash is appended.
            for source in INDEX:
                old = inbox(source)
                version = reserved(source)
                expected = [INDEX[source], URL[source]]
                scope = "revision:" + hashlib.sha256(URL[source].encode()).hexdigest()
                due(source)
                assert call(source, expected=expected, recheck=True).capture is None
                assert cursor(source)[0] == scope and inbox(source) == old
                changed_body = BODY[source] + b"<p>Synthetic corrected document.</p>"

                def changed(url, source=source, changed_body=changed_body):
                    if url == URL[source]:
                        return httpx.Response(
                            200,
                            stream=httpx.ByteStream(changed_body),
                            headers={"content-type": "text/html"},
                        )

                due(source)
                revision = call(source, expected=expected, recheck=True, fault=changed).capture
                assert revision is not None and revision.candidate is None
                assert revision.parse_status == "review_required"
                new = inbox(source)
                assert len(new) == len(old) + 1 and all(row in new for row in old)
                (added,) = [row for row in new if row not in old]
                assert added[1:4] == (
                    old[0][1],
                    URL[source],
                    hashlib.sha256(changed_body).hexdigest(),
                )
                assert added[5:] == (revision.captured_at, version, "review_required", None, None)
                for fault in (changed, None):
                    due(source)
                    assert (
                        call(source, expected=expected, recheck=True, fault=fault).capture is None
                    )
                    assert inbox(source) == new and cursor(source)[0] == scope
                assert reserved(source) == version
                # No implicit review or publication, despite a different body hash.
                assert read(events) == official and read(guidance) == [ir]

            # Two visible canonical IR release identities: unseen discovery takes
            # priority; once both are captured, recheck rotates in fiscal order.
            previous_url = URL["nvda_ir"].replace("third-quarter", "second-quarter")
            previous_title = IR_TITLE.replace("Third Quarter", "Second Quarter")
            previous_body = BODY["nvda_ir"].replace(b"Third Quarter", b"Second Quarter")
            both_index = (
                f'<rss version="2.0"><channel><item><title>{IR_TITLE}</title>'
                f"<link>{URL['nvda_ir']}</link></item><item><title>{previous_title}</title>"
                f"<link>{previous_url}</link></item></channel></rss>"
            ).encode()

            def two_issuer_documents(url):
                if url == INDEX["nvda_ir"]:
                    return httpx.Response(
                        200,
                        stream=httpx.ByteStream(both_index),
                        headers={"content-type": "application/rss+xml"},
                    )
                if url == previous_url:
                    return httpx.Response(
                        200,
                        stream=httpx.ByteStream(previous_body),
                        headers={"content-type": "text/html"},
                    )

            due("nvda_ir")
            discovered = call(
                "nvda_ir",
                expected=[INDEX["nvda_ir"], previous_url],
                recheck=True,
                fault=two_issuer_documents,
            ).capture
            assert discovered is not None and discovered.source_url == previous_url
            assert cursor("nvda_ir")[0] == "NVDA"
            issuer_rows = inbox("nvda_ir")
            for url in (URL["nvda_ir"], previous_url, URL["nvda_ir"]):
                due("nvda_ir")
                assert (
                    call(
                        "nvda_ir",
                        expected=[INDEX["nvda_ir"], url],
                        recheck=True,
                        fault=two_issuer_documents,
                    ).capture
                    is None
                )
                assert (
                    cursor("nvda_ir")[0] == "revision:" + hashlib.sha256(url.encode()).hexdigest()
                )
                assert inbox("nvda_ir") == issuer_rows

            # The next recheck targets the older release. Failed body and
            # mid-flight grant revocation cannot advance durable rotation.
            old_cursor = cursor("nvda_ir")

            def bad_revision(url):
                if url == previous_url:
                    return httpx.Response(
                        200,
                        stream=httpx.ByteStream(b"<p>Wrong document.</p>"),
                        headers={"content-type": "text/html"},
                    )
                return two_issuer_documents(url)

            due("nvda_ir")
            call(
                "nvda_ir",
                expected=[INDEX["nvda_ir"], previous_url],
                recheck=True,
                error=OfficialSourceError,
                fault=bad_revision,
            )
            assert cursor("nvda_ir") == old_cursor and inbox("nvda_ir") == issuer_rows
            assert circuit("nvda_ir") is not None
            assert read(guidance) == [ir]

            def revoked_revision(url):
                if url == previous_url:
                    grant("nvda_ir", False)
                return two_issuer_documents(url)

            due("nvda_ir", clear_circuit=True)
            call(
                "nvda_ir",
                expected=[INDEX["nvda_ir"], previous_url],
                recheck=True,
                error=PermissionDenied,
                fault=revoked_revision,
            )
            assert cursor("nvda_ir") == old_cursor and inbox("nvda_ir") == issuer_rows
            assert not read(guidance)
            for cutoff in (before_review, before_promote):
                assert not read(events, as_of=cutoff.isoformat())
                assert not read(guidance, as_of=cutoff.isoformat())
            api.cookies.set("__Host-autoaxe-sid", other_sid)
            assert not read(events) and not read(guidance)
            api.cookies.set("__Host-autoaxe-sid", owner_sid)
            grant("fed", False)
            grant("nvda_ir", False)
            assert not read(events) and not read(guidance)
            for rid in reviews:
                with psycopg.connect(writer) as conn, pytest.raises(PermissionDenied):
                    promote_review(conn, rid)

        # An existing reviewed-plan/automatic capture for BoE's month-only URL
        # must not be reinterpreted as a different exact decision date.
        old = inbox("boe")
        due("boe")

        def conflicting_boe_index(url):
            assert url == INDEX["boe"]
            raw = index_body("boe").replace(b"17 December 2025", b"18 December 2025")
            return httpx.Response(
                200, stream=httpx.ByteStream(raw), headers={"content-type": "text/html"}
            )

        call("boe", expected=[INDEX["boe"]], error=OfficialSourceError, fault=conflicting_boe_index)
        assert inbox("boe") == old and circuit("boe") is not None
        due("boe", clear_circuit=True)

        # Renew permission so old captures do not satisfy the new grant version.
        # Rotate or revoke during actual index/body transport; never persist the result.
        for source, stage, enable in (
            ("fed", "index", True),
            ("boe", "index", False),
            ("ecb", "body", True),
            ("nvda_ir", "body", False),
        ):
            old = inbox(source)
            version = grant(source)
            due(source)
            target = INDEX[source] if stage == "index" else URL[source]

            def change_grant(url, target=target, source=source, enable=enable):
                if url == target:
                    grant(source, enable)

            call(
                source,
                expected=[INDEX[source]] if stage == "index" else [INDEX[source], URL[source]],
                error=PermissionDenied,
                fault=change_grant,
            )
            assert inbox(source) == old and reserved(source) == version
            call(source, expected=[], error=PermissionDenied)

        # Per-source errors reserve the slot, persist no candidate or capture, and
        # open the existing circuit. Clear only disposable circuit between cases.
        for source, stage, status, malformed in (
            ("fed", "index", 429, None),
            ("boe", "body", 403, None),
            ("ecb", "index", 302, None),
            ("nvda_ir", "body", 200, b"<h1>Wrong document</h1>"),
            ("fed", "index", 200, b"<html>malformed index</html>"),
            ("nvda_ir", "index", 200, b"<rss>broken"),
        ):
            old = inbox(source)
            version = grant(source)
            due(source, clear_circuit=True)
            target = INDEX[source] if stage == "index" else URL[source]

            def fail(
                url, target=target, source=source, stage=stage, status=status, malformed=malformed
            ):
                if url != target:
                    return None
                headers = {
                    "content-type": "application/rss+xml"
                    if source == "nvda_ir" and stage == "index"
                    else "text/html"
                }
                if status == 429:
                    headers["retry-after"] = "25200"
                if status == 302:
                    headers["location"] = "https://example.test/not-allowed"
                return httpx.Response(
                    status, stream=httpx.ByteStream(malformed or b"fixture error"), headers=headers
                )

            call(
                source,
                expected=[INDEX[source]] if stage == "index" else [INDEX[source], URL[source]],
                error=OfficialSourceError,
                fault=fail,
            )
            assert inbox(source) == old and reserved(source) == version
            cv, blocked, retry_at, reason = circuit(source)
            assert cv == version and blocked == (status == 403)
            assert reason == "document_http_" + str(status if status != 200 else "error")
            assert (
                (retry_at is None)
                if blocked
                else (retry_at is not None and retry_at > reservation(source)[0])
            )
            if status == 429:
                assert retry_at - reservation(source)[0] >= timedelta(hours=7)
            due(source)  # Slot is now due; durable circuit still prevents HTTP.
            call(source, expected=[], error=PermissionDenied)
            assert inbox(source) == old

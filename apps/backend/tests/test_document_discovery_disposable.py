"""Actual scheduler, disposable PG17, fixed synthetic HTTP discovery responses."""

import hashlib
import os
import secrets
from datetime import date, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import URL as DatabaseURL
from sqlalchemy import create_engine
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
    "boe": "https://www.bankofengland.co.uk/rss/news",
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
    "boe": b"<h1>December 2025 Monetary Policy Summary and minutes</h1>"
    b"<p>Published on 18 December 2025</p><h2>Monetary Policy Summary, December 2025</h2>"
    b"<p>At its meeting ending on 17 December 2025, the MPC voted to maintain Bank Rate.</p>"
    b"<h2>Minutes of the Monetary Policy Committee meeting ending on 17 December 2025</h2>"
    b"<p>Synthetic Bank Rate context.</p>",
    "ecb": b"<h1>Monetary policy decisions</h1><p>18 December 2025</p>"
    b"<p>Synthetic deposit facility rate context.</p>",
    "nvda_ir": f"<h1>{IR_TITLE}</h1><p>Synthetic quarterly revenue results body.</p>".encode(),
}


def index_body(source):
    title = {
        "fed": "FOMC statement",
        "boe": "December 2025 Monetary Policy Summary and minutes",
        "ecb": "Monetary policy decisions",
        "nvda_ir": IR_TITLE,
    }[source]
    if source in ("boe", "ecb", "nvda_ir"):
        published = "<pubDate>Thu, 18 Dec 2025 12:00:00 GMT</pubDate>" if source == "boe" else ""
        entry = f"<item><title>{title}</title><link>{URL[source]}</link>{published}</item>"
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
        migrations = Path(__file__).resolve().parents[1] / "alembic.ini"
        upgrade = command.upgrade

        def provision_previous_market(config, revision):
            connection = config.attributes["connection"]
            if (
                connection.exec_driver_sql("SELECT current_database()").scalar_one()
                == "autoaxe_market"
            ):
                assert revision == "head"
                revision = "0075_nq_delayed_reference"
            return upgrade(config, revision)

        # Exercise the real upgrade from the populated previous schema, without
        # downgrading a database or changing the production bootstrap contract.
        with monkeypatch.context() as patch:
            patch.setattr(command, "upgrade", provision_previous_market)
            passwords = provision(admin, migrations)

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

        def schema_revision():
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                return conn.execute("SELECT version_num FROM ops.alembic_version").fetchone()[0]

        def reject_scope(source, scope):
            with (
                psycopg.connect(writer) as conn,
                pytest.raises(psycopg.errors.CheckViolation) as failure,
            ):
                conn.execute(
                    "UPDATE ops.official_document_scan_cursor SET last_scope=%s WHERE source_id=%s",
                    (scope, source),
                )
            assert failure.value.diag.constraint_name == (
                "official_document_scan_cursor_last_scope_check"
            )

        def call(
            source,
            *,
            expected,
            error=None,
            fault=None,
            automatic=True,
            recheck=False,
            policy_day=None,
            policy_url=None,
        ):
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
                    if url == INDEX[source] and source in ("boe", "ecb", "nvda_ir")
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
                    else {"policy_plan": ((policy_day or DAYS[source], policy_url or URL[source]),)}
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

        # Existing captures and legacy cursors must survive the actual migration.
        assert schema_revision() == "0075_nq_delayed_reference"
        with psycopg.connect(writer) as conn:
            conn.execute(
                "INSERT INTO ops.official_document_scan_cursor(source_id,last_scope) "
                "VALUES ('boj','2025'),('sec_edgar','0001045810')"
            )
        scopes_before = {source: cursor(source) for source in (*INDEX, "boj", "sec_edgar")}
        captures_before = {source: inbox(source) for source in INDEX}
        revision_scope = "revision:" + hashlib.sha256(URL["ecb"].encode()).hexdigest()
        reject_scope("ecb", revision_scope)
        engine = create_engine(
            DatabaseURL.create(
                "postgresql+psycopg",
                username="autoaxe_market_migration",
                password=passwords["autoaxe_market_migration"],
                host=address["host"],
                port=int(address["port"]),
                database="autoaxe_market",
            ),
            connect_args={"options": "-c role=autoaxe_market_owner"},
        )
        try:
            with engine.begin() as connection:
                config = Config(str(migrations))
                config.attributes["connection"] = connection
                command.upgrade(config, "0076_document_revision_cursor")
        finally:
            engine.dispose()
        assert schema_revision() == "0076_document_revision_cursor"
        for source, old_cursor in scopes_before.items():
            assert cursor(source) == old_cursor
        for source, old_rows in captures_before.items():
            assert inbox(source) == old_rows
        for source in ("boj", "sec_edgar"):
            reject_scope(source, revision_scope)
        for scope in (
            "",
            "x" * 17,
            "revision:" + "a" * 63,
            "revision:" + "a" * 65,
            "revision:" + "A" * 64,
            "revision:" + "g" * 64,
        ):
            reject_scope("ecb", scope)
        for source, old_cursor in scopes_before.items():
            assert cursor(source) == old_cursor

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

            # A valid rolling ECB feed may contain no decision at all. It must
            # not recheck a stored URL that has disappeared from the current feed.
            older_ecb = (
                "https://www.ecb.europa.eu/press/pr/date/2025/html/ecb.mp251030~0123456789.en.html"
            )
            older_day = "2025-10-30"
            older_body = BODY["ecb"].replace(b"18 December 2025", b"30 October 2025")

            def ecb_feed(*urls):
                items = "".join(
                    f"<item><title>Monetary policy decisions</title><link>{url}</link></item>"
                    for url in urls
                ) or (
                    "<item><title>Synthetic unrelated press release</title>"
                    "<link>https://www.ecb.europa.eu/press/pr/date/2025/html/"
                    "ecb.pr251218~0123456789.en.html</link></item>"
                )
                raw = f'<rss version="2.0"><channel>{items}</channel></rss>'.encode()

                def response(url):
                    if url == INDEX["ecb"]:
                        return httpx.Response(
                            200,
                            stream=httpx.ByteStream(raw),
                            headers={"content-type": "application/rss+xml"},
                        )
                    if url == older_ecb:
                        return httpx.Response(
                            200,
                            stream=httpx.ByteStream(older_body),
                            headers={"content-type": "text/html"},
                        )

                return response

            def ecb_scan(urls, body_url=None, *, recheck=True):
                due("ecb")
                result = call(
                    "ecb",
                    expected=[INDEX["ecb"]] + ([body_url] if body_url else []),
                    recheck=recheck,
                    fault=ecb_feed(*urls),
                )
                assert circuit("ecb") is None
                reserved("ecb")
                return result

            original = inbox("ecb")
            newest_ecb = URL["ecb"]
            both_ecb = (older_ecb, newest_ecb)  # Deliberately oldest first in RSS.
            assert ecb_scan(()).capture is None
            assert cursor("ecb")[0] == str(now().year) and inbox("ecb") == original
            capture = ecb_scan(both_ecb, older_ecb).capture
            assert capture is not None and capture.document_key == older_day
            assert capture.source_url == older_ecb and capture.candidate is None
            rows = inbox("ecb")
            assert len(rows) == len(original) + 1 and all(row in rows for row in original)

            def check_ecb_recheck(urls, selected):
                old_rows = inbox("ecb")
                assert ecb_scan(urls, selected).capture is None
                assert (
                    cursor("ecb")[0] == "revision:" + hashlib.sha256(selected.encode()).hexdigest()
                )
                assert inbox("ecb") == old_rows

            check_ecb_recheck(both_ecb, newest_ecb)
            check_ecb_recheck(both_ecb, older_ecb)
            # Current cursor refers to a URL which is no longer present.
            check_ecb_recheck((newest_ecb,), newest_ecb)
            check_ecb_recheck(both_ecb, older_ecb)
            assert ecb_scan(()).capture is None and inbox("ecb") == rows
            check_ecb_recheck(both_ecb, newest_ecb)

            # A fresh grant cannot inherit prior captures or their revision
            # deduplication. Both current documents are unseen again.
            version = grant("ecb")
            for url in (newest_ecb, older_ecb):
                capture = ecb_scan(both_ecb, url).capture
                assert capture is not None and capture.source_url == url
                assert capture.parse_status == "review_required" and capture.candidate is None
            new_rows = inbox("ecb")
            assert len(new_rows) == len(rows) + 2 and all(row in new_rows for row in rows)
            assert {row[2] for row in new_rows if row[6] == version} == set(both_ecb)
            assert all(row[7:] == ("review_required", None, None) for row in new_rows)
            check_ecb_recheck(both_ecb, newest_ecb)
            check_ecb_recheck(both_ecb, older_ecb)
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

        # Publication day in the feed and page is not the meeting-ending day.
        # A known URL skips the body by default; opt-in recheck must never allow
        # a stored document to be reinterpreted as a different decision day.
        old = inbox("boe")
        assert {row[1] for row in old} == {"2025-12-17"}

        def boe_index(raw):
            def response(url):
                if url == INDEX["boe"]:
                    return httpx.Response(
                        200,
                        stream=httpx.ByteStream(raw),
                        headers={"content-type": "application/rss+xml"},
                    )

            return response

        def boe_body(raw):
            def response(url):
                if url == URL["boe"]:
                    return httpx.Response(
                        200, stream=httpx.ByteStream(raw), headers={"content-type": "text/html"}
                    )

            return response

        # A rolling general news feed can contain no policy candidate. A
        # mismatched candidate title/URL, however, must open the circuit.
        unrelated = (
            b'<rss version="2.0"><channel><item><title>Synthetic unrelated news</title>'
            b"<link>https://www.bankofengland.co.uk/news/2025/december/fixture</link>"
            b"</item></channel></rss>"
        )
        due("boe")
        assert (
            call(
                "boe",
                expected=[INDEX["boe"]],
                recheck=True,
                fault=boe_index(unrelated),
            ).capture
            is None
        )
        assert inbox("boe") == old and circuit("boe") is None
        assert cursor("boe")[0] == str(now().year)
        old_cursor = cursor("boe")
        due("boe")
        call(
            "boe",
            expected=[INDEX["boe"]],
            error=OfficialSourceError,
            fault=boe_index(index_body("boe").replace(b"December 2025", b"November 2025")),
        )
        assert inbox("boe") == old and cursor("boe") == old_cursor
        assert circuit("boe") is not None

        due("boe", clear_circuit=True)
        call(
            "boe",
            expected=[INDEX["boe"], URL["boe"]],
            recheck=True,
            error=OfficialSourceError,
            fault=boe_body(BODY["boe"].replace(b"17 December 2025", b"18 December 2025")),
        )
        assert inbox("boe") == old and cursor("boe") == old_cursor
        assert circuit("boe") is not None

        # Fresh grants make the original URL unseen again. Malformed or
        # inconsistent meeting identity must fail before persistence.
        version = grant("boe")
        for raw in (
            b"<h1>Unrelated news</h1><p>Published on 18 December 2025</p>",
            BODY["boe"].replace(b"17 December 2025", b"December 2025"),
            BODY["boe"].replace(b"17 December 2025", b"17 November 2025"),
            BODY["boe"].replace(
                b"Committee meeting ending on 17 December",
                b"Committee meeting ending on 18 December",
            ),
        ):
            due("boe", clear_circuit=True)
            call(
                "boe",
                expected=[INDEX["boe"], URL["boe"]],
                error=OfficialSourceError,
                fault=boe_body(raw),
            )
            assert inbox("boe") == old and cursor("boe") == old_cursor
            assert reserved("boe") == version and circuit("boe") is not None

        due("boe", clear_circuit=True)
        fresh = call("boe", expected=[INDEX["boe"], URL["boe"]], recheck=True).capture
        assert fresh is not None and fresh.document_key == "2025-12-17"
        new = inbox("boe")
        assert len(new) == len(old) + 1 and all(row in new for row in old)
        (added,) = [row for row in new if row not in old]
        assert added[1:4] == ("2025-12-17", URL["boe"], hashlib.sha256(BODY["boe"]).hexdigest())
        assert added[6:] == (version, "review_required", None, None)
        due("boe")
        assert call("boe", expected=[INDEX["boe"]]).capture is None
        due("boe")
        assert call("boe", expected=[INDEX["boe"], URL["boe"]], recheck=True).capture is None
        assert inbox("boe") == new and circuit("boe") is None

        # Two canonical monthly URLs: the new, older URL wins over a revision
        # fetch; after discovery, rotation follows newest-first month order.
        older_boe = URL["boe"].replace("december-2025", "november-2025")
        older_body = BODY["boe"].replace(b"December 2025", b"November 2025")
        both_boe = (
            '<rss version="2.0"><channel>'
            f"<item><title>November 2025 Monetary Policy Summary and minutes</title>"
            f"<link>{older_boe}</link></item>"
            f"<item><title>December 2025 Monetary Policy Summary and minutes</title>"
            f"<link>{URL['boe']}</link></item></channel></rss>"
        ).encode()

        def two_boe_documents(url):
            if url == older_boe:
                return httpx.Response(
                    200,
                    stream=httpx.ByteStream(older_body),
                    headers={"content-type": "text/html"},
                )
            return boe_index(both_boe)(url)

        due("boe")
        older = call(
            "boe",
            expected=[INDEX["boe"], older_boe],
            recheck=True,
            fault=two_boe_documents,
        ).capture
        assert older is not None and older.document_key == "2025-11-17"
        assert older.source_url == older_boe and older.candidate is None
        new_pair = inbox("boe")
        assert len(new_pair) == len(new) + 1 and all(row in new_pair for row in new)
        for selected in (URL["boe"], older_boe, URL["boe"]):
            due("boe")
            assert (
                call(
                    "boe",
                    expected=[INDEX["boe"], selected],
                    recheck=True,
                    fault=two_boe_documents,
                ).capture
                is None
            )
            assert cursor("boe")[0] == "revision:" + hashlib.sha256(selected.encode()).hexdigest()
            assert inbox("boe") == new_pair and circuit("boe") is None
        due("boe")
        assert call("boe", expected=[INDEX["boe"]], fault=two_boe_documents).capture is None
        assert inbox("boe") == new_pair

        # Explicit operator plans remain index-free, even if the specified day
        # differs from the body. Automatic recheck must reject that conflict.
        version = grant("boe")
        due("boe")
        wrong_day = date(2025, 12, 18)
        explicit = call(
            "boe",
            expected=[URL["boe"]],
            automatic=False,
            policy_day=wrong_day,
        ).capture
        assert explicit is not None and explicit.document_key == wrong_day.isoformat()
        old = inbox("boe")
        (explicit_row,) = [row for row in old if row[6] == version]
        assert explicit_row[1:4] == (
            wrong_day.isoformat(),
            URL["boe"],
            hashlib.sha256(BODY["boe"]).hexdigest(),
        )
        assert explicit_row[7:] == ("review_required", None, None)
        due("boe")
        assert call("boe", expected=[], automatic=False, policy_day=wrong_day).capture is None
        due("boe")
        assert call("boe", expected=[INDEX["boe"]]).capture is None
        old_cursor = cursor("boe")
        due("boe")
        call("boe", expected=[INDEX["boe"], URL["boe"]], recheck=True, error=OfficialSourceError)
        assert inbox("boe") == old and cursor("boe") == old_cursor
        assert circuit("boe") is not None

        # Same-day alternate URL cannot be a valid BoE identity: its exact
        # canonical URL is determined by year/month. No HTTP or reservation.
        before = reservation("boe")
        call(
            "boe",
            expected=[],
            automatic=False,
            policy_day=wrong_day,
            policy_url=URL["boe"].replace("december-2025", "november-2025"),
            error=ValueError,
        )
        assert reservation("boe") == before and inbox("boe") == old
        # Legacy explicit captures can contain two operator-selected days for
        # one monthly URL. Detect this historical ambiguity at the index stage.
        due("boe", clear_circuit=True)
        explicit = call(
            "boe",
            expected=[URL["boe"]],
            automatic=False,
        ).capture
        assert explicit is not None and explicit.document_key == DAYS["boe"].isoformat()
        new = inbox("boe")
        assert len(new) == len(old) + 1 and all(row in new for row in old)
        old_cursor = cursor("boe")
        due("boe")
        call("boe", expected=[INDEX["boe"]], error=OfficialSourceError)
        assert inbox("boe") == new and cursor("boe") == old_cursor
        assert circuit("boe") is not None

        # An older permission version's ambiguous legacy dates cannot poison
        # the current version's independently verified body identity.
        version = grant("boe")
        due("boe", clear_circuit=True)
        fresh = call("boe", expected=[INDEX["boe"], URL["boe"]], recheck=True).capture
        assert fresh is not None and fresh.document_key == DAYS["boe"].isoformat()
        final = inbox("boe")
        assert len(final) == len(new) + 1 and all(row in final for row in new)
        (added,) = [row for row in final if row[6] == version]
        assert added[1:4] == (
            DAYS["boe"].isoformat(),
            URL["boe"],
            hashlib.sha256(BODY["boe"]).hexdigest(),
        )
        assert added[7:] == ("review_required", None, None)
        assert circuit("boe") is None

        # Renew permission so old captures do not satisfy the new grant version.
        # Rotate or revoke during actual index/body transport; never persist the result.
        for source, stage, enable in (
            ("fed", "index", True),
            ("boe", "index", False),
            ("boe", "body", True),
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

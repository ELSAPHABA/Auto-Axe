"""R15-A explicit decision intake, independent review and PIT; no external HTTP."""

import hashlib
import os
import secrets
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.official_documents import capture_policy_document
from autoaxe.application.document_scheduler import capture_policy_once, parse_policy_plan, scan_once
from autoaxe.domain.calendars import EventRevision, PolicyReviewEvidence
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.policy_decision_scope import METRICS, validate_decision_url
from autoaxe.domain.reviewed_documents import PolicyDecision
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.document_store import candidate_payload, promote_review, record_review
from autoaxe.infrastructure.event_store import persist_event, query_events
from autoaxe.infrastructure.market_store import PermissionDenied, set_permission
from autoaxe.infrastructure.sessions import create_session

SOURCES = {
    "fed": (
        date(2025, 12, 10),
        "https://www.federalreserve.gov/newsevents/pressreleases/monetary20251210a.htm",
        "3.5",
        "3.75",
    ),
    "boe": (
        date(2025, 12, 17),
        "https://www.bankofengland.co.uk/monetary-policy-summary-and-minutes/2025/december-2025",
        "3.75",
        "3.75",
    ),
    "ecb": (
        date(2025, 12, 18),
        "https://www.ecb.europa.eu/press/pr/date/2025/html/ecb.mp251218~58b0e415a6.en.html",
        "2",
        "2",
    ),
}
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 12, tzinfo=UTC)


@pytest.mark.parametrize("source", SOURCES)
def test_explicit_url_and_quarantine(source):
    day, url, _, _ = SOURCES[source]
    validate_decision_url(source, url, day)
    calls = []
    with httpx.Client(
        trust_env=False,
        transport=httpx.MockTransport(
            lambda req: (
                calls.append(str(req.url))
                or httpx.Response(
                    200,
                    stream=httpx.ByteStream(b"<p>Fixture document</p>"),
                    headers={"content-type": "text/html"},
                )
            )
        ),
    ) as client:
        for invalid in (
            url + "?x=1",
            url.replace("https://", "http://"),
            url.replace("www.", "www.evil.test/"),
            url + "/",
        ):
            with pytest.raises(ValueError, match="URL/date"):
                capture_policy_document(
                    client, source, invalid, day, lambda: None, clock=lambda: NOW
                )
        assert not calls
        with pytest.raises(ValueError, match="URL/date"):
            capture_policy_document(
                client, source, url, date(2024, 12, 1), lambda: None, clock=lambda: NOW
            )
        item = capture_policy_document(client, source, url, day, lambda: None, clock=lambda: NOW)
    assert calls == [url]
    assert item.candidate is None and item.parse_status == "review_required"
    assert item.captured_at == NOW and item.document_key == day.isoformat()
    assert item.raw_sha256 == hashlib.sha256(b"<p>Fixture document</p>").hexdigest()


def test_policy_plan_rejects_unreviewed_scope_and_duplicates():
    day, url, _, _ = SOURCES["fed"]
    entry = {"source": "fed", "decision_date": day.isoformat(), "url": url}
    assert parse_policy_plan([entry]) == {"fed": ((day, url),)}
    for invalid in (
        [],
        [entry, entry],
        [entry | {"source": "boj"}],
        [entry | {"url": url + "?x=1"}],
        [entry | {"extra": True}],
    ):
        with pytest.raises(ValueError):
            parse_policy_plan(invalid)


@pytest.mark.integration
def test_three_decisions_review_revision_and_owner_api(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **address, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, ROOT / "alembic.ini")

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
                    evidence="synthetic R15-A",
                )

        def approve(candidate):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                return record_review(
                    conn,
                    candidate,
                    expected_hash=canonical_sha256(candidate_payload(candidate)),
                    reviewer_ref="fixture reviewer",
                    evidence_ref="fixture reviewed explicit dates",
                )

        def capture(source, low, high, *, scheduled=False):
            day, url, _, _ = SOURCES[source]
            raw = f"<p>Synthetic adopted rates {low} {high}; {day}.</p>".encode()
            calls = []

            def response(req):
                calls.append(str(req.url))
                assert str(req.url) == url
                return httpx.Response(
                    200, stream=httpx.ByteStream(raw), headers={"content-type": "text/html"}
                )

            with httpx.Client(trust_env=False, transport=httpx.MockTransport(response)) as client:
                item = (
                    scan_once(writer, client, source, policy_plan=((day, url),), clock=now).capture
                    if scheduled
                    else capture_policy_once(writer, client, source, url, day, clock=now).capture
                )
                assert item is not None and item.candidate is None
                with pytest.raises(PermissionDenied, match="not due"):
                    capture_policy_once(writer, client, source, url, day, clock=now)
                assert calls == [url]
            with psycopg.connect(writer) as conn:
                row = conn.execute(
                    "SELECT id FROM ops.official_document_inbox "
                    "WHERE source_id=%s AND raw_sha256=%s",
                    (source, item.raw_sha256),
                ).fetchone()
            return PolicyDecision(
                kind=source + "_policy",
                capture_id=row[0],
                source_url=url,
                document_sha256=hashlib.sha256(item.text.encode()).hexdigest(),
                first_seen_at=item.captured_at,
                decision_date=day,
                low=low,
                high=high,
            )

        day, url, _, _ = SOURCES["fed"]
        with httpx.Client(
            trust_env=False,
            transport=httpx.MockTransport(lambda _: pytest.fail("unapproved fetch")),
        ) as client:
            with pytest.raises(PermissionDenied):
                capture_policy_once(writer, client, "fed", url, day)
        for source in SOURCES:
            grant(source)
        before = now()
        for source, (day, url, low, high) in SOURCES.items():
            candidate = capture(source, low, high, scheduled=True)
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.official_poll_slots SET next_requested_at="
                    "clock_timestamp()-interval '1 second' WHERE task_id=%s",
                    ("document:" + source,),
                )
            with httpx.Client(
                trust_env=False,
                transport=httpx.MockTransport(
                    lambda _: pytest.fail("already captured document must not refetch")
                ),
            ) as client:
                assert (
                    scan_once(writer, client, source, policy_plan=((day, url),), clock=now).capture
                    is None
                )
            # The disposable DB clock is the authority for review/PIT checks.
            # Explicitly retain future-capture rejection without relying on host skew.
            with pytest.raises(PermissionDenied, match="source permission or capture time invalid"):
                approve(candidate.model_copy(update={"first_seen_at": now() + timedelta(days=1)}))
            with pytest.raises(PermissionDenied, match="capture evidence"):
                approve(candidate.model_copy(update={"capture_id": uuid4()}))
            with pytest.raises(PermissionDenied, match="capture evidence"):
                approve(candidate.model_copy(update={"document_sha256": "0" * 64}))
            with psycopg.connect(writer) as conn:
                with pytest.raises(PermissionDenied, match="independent policy review"):
                    persist_event(
                        conn,
                        EventRevision(
                            next(iter(METRICS[source])) + ":" + day.isoformat(),
                            source,
                            None,
                            None,
                            candidate.first_seen_at,
                            now(),
                            low,
                            None,
                            None,
                            "percent",
                            1,
                            url,
                        ),
                    )
            candidate = candidate.model_copy(
                update={
                    "effective_date": day + timedelta(days=1),
                    "issued_at": datetime.combine(day, datetime.min.time(), tzinfo=UTC)
                    + timedelta(hours=14),
                }
            )
            rid = approve(candidate)
            with psycopg.connect(writer) as conn:
                assert promote_review(conn, rid) == "promoted"
                assert promote_review(conn, rid) == "duplicate"
                proof = PolicyReviewEvidence(
                    rid,
                    canonical_sha256(candidate_payload(candidate)),
                    candidate.document_sha256,
                    candidate.effective_date,
                )
                with pytest.raises(PermissionDenied, match="candidate mismatch"):
                    persist_event(
                        conn,
                        EventRevision(
                            next(iter(METRICS[source])) + ":" + day.isoformat(),
                            source,
                            None,
                            candidate.issued_at,
                            candidate.first_seen_at,
                            now(),
                            "99",
                            None,
                            None,
                            "percent",
                            1,
                            url,
                            policy_review=proof,
                        ),
                    )
        cutoff = now()
        with psycopg.connect(reader) as conn:
            assert len(query_events(conn, cutoff=cutoff, private_use=True)) == 4
            assert not query_events(conn, cutoff=before, private_use=True)
        # A new raw document with the same decision date is a revision, not a new series.
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "UPDATE ops.official_poll_slots SET next_requested_at="
                "clock_timestamp()-interval '1 second' WHERE task_id='document:fed'"
            )
        corrected = capture("fed", "3.5", "4")
        rid = approve(corrected)
        with psycopg.connect(writer) as conn:
            assert promote_review(conn, rid) == "promoted"
        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|owner"
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (owner,),
            )
        with psycopg.connect(app) as conn:
            session, _ = create_session(conn, owner, issuer, now() + timedelta(hours=1))
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        with TestClient(create_app(), base_url="https://testserver") as api:
            path = "/api/v1/dashboard/official-events"
            assert api.get(path).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", session)

            def read(**params):
                res = api.get(path, params=params)
                assert res.status_code == 200, res.text
                return {x["event_key"]: x for x in res.json()["data"]}

            current = read()
            assert len(current) == 4 and all(
                x["rate_date_role"] == "decision_date" for x in current.values()
            )
            key = "FED_DECISION_TARGET_UPPER:2025-12-10"
            assert current[key]["actual"] == "4" and current[key]["revision"] == 2
            assert (
                current[key]["released_at"] is None and current[key]["rate_effective_date"] is None
            )
            historical = read(as_of=cutoff.isoformat())
            assert (
                historical[key]["actual"] == "3.75"
                and historical[key]["rate_effective_date"] == "2025-12-11"
            )
            grant("fed", False)
            assert not read(source_id="fed")
            with psycopg.connect(writer) as conn:
                with pytest.raises(PermissionDenied):
                    promote_review(conn, rid)

"""Malformed current source grants must fail closed across official ledgers."""

import os
import secrets
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock

import psycopg
import pytest
from testcontainers.postgres import PostgresContainer

from autoaxe.application.document_fetch import capture_once
from autoaxe.application.official_poll import poll_once
from autoaxe.domain.calendars import CalendarEvidence, EventRevision
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.reviewed_documents import extract_guidance
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.document_store import (
    candidate_payload,
    promote_review,
    query_guidance,
    record_review,
)
from autoaxe.infrastructure.event_store import (
    persist_event,
    query_event_links,
    query_events,
    require_event_permission,
)
from autoaxe.infrastructure.market_store import PermissionDenied, set_permission

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"


@pytest.mark.parametrize("source", ["bls", "fed", "sec_edgar", "nvda_ir"])
@pytest.mark.parametrize(
    "verified,evidence", [(False, "evidence"), (True, " \t\n\r "), (True, "\u2003\u00a0")]
)
def test_official_write_grant_rejects_future_verification_and_blank_evidence(
    source, verified, evidence
):
    conn = MagicMock()
    conn.execute.return_value.fetchone.side_effect = [
        ("autoaxe_market", "autoaxe_market_runtime"),
        ("approved", True, True, True, True, verified, evidence, 2),
    ]
    with pytest.raises(PermissionDenied, match="source not approved"):
        require_event_permission(conn, source)


def test_official_write_grant_retains_valid_version():
    conn = MagicMock()
    conn.execute.return_value.fetchone.side_effect = [
        ("autoaxe_market", "autoaxe_market_runtime"),
        ("approved", True, True, True, True, True, "\tfixture evidence\n", 7),
    ]
    assert require_event_permission(conn, "fed") == 7


@pytest.mark.integration
def test_malformed_current_grants_fence_official_read_capture_review_and_poll(monkeypatch):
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

        def dsn(suffix):
            user = "autoaxe_market_" + suffix
            return psycopg.conninfo.make_conninfo(
                **address, dbname="autoaxe_market", user=user, password=passwords[user]
            )

        writer, reader = dsn("runtime"), dsn("read")

        def admin_market():
            return psycopg.connect(admin, dbname="autoaxe_market")

        def now():
            with admin_market() as conn:
                return conn.execute("SELECT clock_timestamp()").fetchone()[0]

        with admin_market() as conn:
            for source in ("bls", "sec_edgar", "fed"):
                set_permission(
                    conn,
                    source,
                    approved=True,
                    fetch=True,
                    storage=True,
                    redistribution=False,
                    evidence="fixture evidence",
                )
        stamp = now() - timedelta(seconds=1)
        actual = EventRevision(
            "US_CPI:2026-10",
            "bls",
            None,
            None,
            stamp,
            stamp,
            "321.5",
            None,
            None,
            "index",
            1,
            "https://api.bls.gov/publicAPI/v1/timeseries/data/",
        )
        schedule = EventRevision(
            "fixture-cpi",
            "bls",
            stamp - timedelta(days=1),
            None,
            stamp,
            stamp,
            None,
            None,
            None,
            "event",
            1,
            "https://www.bls.gov/schedule/news_release/cpi.htm",
            CalendarEvidence("Consumer Price Index for October 2026", None, "confirmed"),
        )
        with psycopg.connect(writer) as conn:
            assert persist_event(conn, actual)[1]
            assert persist_event(conn, schedule)[1]

        def candidate(n):
            accession = f"0001045810-24-{n:06d}"
            url = (
                "https://www.sec.gov/Archives/edgar/data/1045810/"
                f"{accession.replace('-', '')}/x.htm"
            )
            return extract_guidance(
                "FY2027Q2 GAAP revenue outlook: 10 to 12 USD billion.",
                url,
                "0001045810",
                accession,
                stamp,
            )

        def review(item):
            with admin_market() as conn:
                return record_review(
                    conn,
                    item,
                    expected_hash=canonical_sha256(candidate_payload(item)),
                    reviewer_ref="fixture reviewer",
                    evidence_ref="fixture review evidence",
                )

        def promote(rid):
            with psycopg.connect(writer) as conn:
                return promote_review(conn, rid)

        assert promote(review(candidate(1))) == "promoted"
        pending = review(candidate(2))
        cutoff = now()

        def read():
            with psycopg.connect(reader) as conn:
                events = query_events(conn, cutoff=cutoff, private_use=True)
                # Deliberately pass a previously read actual to the independent
                # schedule context query: it must also check current authority.
                link = query_event_links(
                    conn,
                    events=[actual],
                    cutoff=cutoff,
                    private_use=True,
                )[(actual.source_id, actual.event_key)]
                guidance = query_guidance(conn, cutoff=cutoff, private_use=True)
                return events, link, guidance

        initial = read()
        assert len(initial[0]) == 2 and initial[1].status == "period_match"
        assert len(initial[2]) == 1

        def forbidden(_):
            pytest.fail("malformed grant dispatched provider callback")

        for kind in ("future", "blank", "whitespace"):
            # Corrupt only the disposable current registry row, not the grant
            # history; enabled/status/version remain otherwise admissible.
            with admin_market() as conn:
                conn.execute(
                    "UPDATE catalog.source_registry SET verified_at=clock_timestamp()+"
                    "make_interval(days=>%s),evidence_ref=%s WHERE source_id=ANY(%s)",
                    (
                        1 if kind == "future" else 0,
                        {"future": "fixture evidence", "blank": "", "whitespace": " \t\n\r "}[kind],
                        ["bls", "sec_edgar", "fed"],
                    ),
                )
            assert poll_once(writer, "bls_actual", forbidden) == "blocked"
            for source in ("sec_edgar", "fed"):
                with pytest.raises(PermissionDenied):
                    capture_once(writer, source, forbidden)
            with pytest.raises(PermissionDenied):
                review(candidate(3))
            with pytest.raises(PermissionDenied):
                promote(pending)
            with psycopg.connect(writer) as conn, pytest.raises(PermissionDenied):
                persist_event(conn, actual)
            hidden = read()
            assert hidden[0] == [] and hidden[1].status == "unmatched" and hidden[2] == []
            with admin_market() as conn:
                assert (
                    conn.execute("SELECT count(*) FROM ops.official_poll_slots").fetchone()[0] == 0
                )
                assert (
                    conn.execute("SELECT count(*) FROM ops.official_api_quota").fetchone()[0] == 0
                )
                assert (
                    conn.execute("SELECT count(*) FROM ops.official_document_reviews").fetchone()[0]
                    == 2
                )
                assert (
                    conn.execute(
                        "SELECT count(*) FROM ops.official_document_promotions"
                    ).fetchone()[0]
                    == 1
                )

        # Restore the same fixture registry grant without rewriting any PIT
        # row. Historical read cutoff must use current grant validity.
        with admin_market() as conn:
            conn.execute(
                "UPDATE catalog.source_registry SET verified_at=clock_timestamp(),"
                "evidence_ref='fixture evidence' WHERE source_id=ANY(%s)",
                (["bls", "sec_edgar", "fed"],),
            )
        assert read() == initial
        assert promote(pending) == "promoted"
        assert read() == initial

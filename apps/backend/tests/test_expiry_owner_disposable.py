"""R07: reviewed expiry and exact contract calendars through Owner API, no HTTP."""

import os
import secrets
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from r15_selection_browser import selection_browser
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.domain.calendars import FAMILIES, FamilyState, third_friday
from autoaxe.domain.expiry_evidence import ET, ExpiryClaim
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.expiry_session_store import review_calendar, submit_calendar
from autoaxe.infrastructure.expiry_store import review_expiry, submit_expiry
from autoaxe.infrastructure.market_store import PermissionDenied, set_permission
from autoaxe.infrastructure.sessions import create_session

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
URLS = {
    "occ": "https://www.optionseducation.org/referencelibrary/expiration-calendar",
    "cme": "https://www.cmegroup.com/trading/equity-index/rolldates.html",
}


@pytest.mark.integration
def test_reviewed_expiry_owner_and_contract_calendar_pit(monkeypatch, tmp_path):
    browser_enabled = os.getenv("AUTOAXE_R15_EXPIRY_BROWSER") == "1"
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    monkeypatch.delenv("AUTOAXE_EQUITY_CALENDAR_MANIFEST", raising=False)
    monkeypatch.delenv("AUTOAXE_EQUITY_CALENDAR_SHA256", raising=False)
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

        writer = dsn("autoaxe_market", "autoaxe_market_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        app = dsn("autoaxe_app", "autoaxe_app_runtime")

        def now():
            with psycopg.connect(reader) as conn:
                return conn.execute("SELECT clock_timestamp()").fetchone()[0]

        today = now().astimezone(ET).date()
        target = min(
            third_friday(y, m)
            for y in (today.year, today.year + 1)
            for m in (3, 6, 9, 12)
            if third_friday(y, m) > today + timedelta(days=7)
        )
        # Explicit synthetic product sessions, not official schedules.
        sessions = tuple(
            today + timedelta(days=i)
            for i in range(1, (target - today).days + 1)
            if (today + timedelta(days=i)).weekday() < 5
        )
        versions = {}

        def grant(source, approved=True):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    source,
                    approved=approved,
                    fetch=False,
                    storage=approved,
                    redistribution=False,
                    trading=False,
                    evidence="R07 synthetic local evidence",
                )
                versions[source] = conn.execute(
                    "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                    (source,),
                ).fetchone()[0]

        def claim(family, yes=True):
            source = "occ" if family.endswith("_OPTION") else "cme"
            return ExpiryClaim(
                target,
                family,
                source,
                "quarterly-fixture",
                FamilyState.YES if yes else FamilyState.NO,
                target,
                "FIXTURE-" + family if yes else None,
                target if yes else None,
                None,
                None,
                None,
                "AM" if yes and family == "INDEX_OPTION" else None,
                URLS[source],
                "Synthetic evidence only",
                not yes,
                last_trade_date=target - timedelta(days=1)
                if yes and family == "INDEX_OPTION"
                else None,
                settlement_date=target if yes else None,
            )

        def submit(c):
            with psycopg.connect(writer) as conn:
                return submit_expiry(
                    conn,
                    c,
                    submitter_ref="fixture submitter",
                    expected_permission_version=versions[c.source_id],
                )

        def review(c, identifier, decision="checked"):
            with psycopg.connect(writer) as conn:
                return review_expiry(
                    conn,
                    identifier,
                    decision,
                    reviewer_ref="fixture reviewer",
                    reason="synthetic review",
                    expected_permission_version=versions[c.source_id],
                )

        with psycopg.connect(writer) as conn:
            with pytest.raises(PermissionDenied):
                submit_expiry(
                    conn,
                    claim(FAMILIES[0]),
                    submitter_ref="fixture submitter",
                    expected_permission_version=1,
                )
        for source in URLS:
            grant(source)
        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|r07-owner", issuer + "|r07-other"
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            sid, _ = create_session(conn, owner, issuer, datetime.now(UTC) + timedelta(hours=1))
            other_sid, _ = create_session(
                conn, other, issuer, datetime.now(UTC) + timedelta(hours=1)
            )
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        path = "/api/v1/dashboard/expiry-calendar"
        with TestClient(create_app(), base_url="https://testserver") as api, ExitStack() as stack:
            assert api.get(path).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", sid)

            def read(**params):
                r = api.get(path, params={"candidate_date": target.isoformat(), **params})
                assert r.status_code == 200, r.text
                return r.json()

            def kind(data):
                return data["sessions"][0]["event_type"]

            check = (
                stack.enter_context(
                    selection_browser(
                        monkeypatch,
                        tmp_path,
                        sid,
                        label="EXPIRY",
                        script="r15-expiry.mjs",
                        stage_timeout=100,
                    )
                )
                if browser_enabled
                else lambda *a, **kw: None
            )

            state = read_snapshot(sid, "expiry-fixture", touch=False)
            assert state.expiry_counts == {"occ": (0, 0, 0, 0), "cme": (0, 0, 0, 0)}

            def stage(name, *, refresh=False, resync=None):
                nonlocal state
                current = read_snapshot(sid, "expiry-fixture", touch=False, previous=state)
                assert current.snapshot.meta.versions == state.snapshot.meta.versions
                if refresh:
                    assert changes(state, current)[0].startswith("event: market.refresh")
                if resync:
                    assert resync in changes(state, current)[0]
                state = current
                check(name, [read()], refresh=refresh, resync=resync)

            assert kind(read()) == "PENDING_VERIFICATION"
            stage("EMPTY")
            for family in FAMILIES[:3]:
                c = claim(family)
                eid, revision, created = submit(c)
                assert (revision, created) == (1, True)
                assert submit(c) == (eid, 1, False)
                if family == FAMILIES[0]:
                    with (
                        psycopg.connect(writer) as conn,
                        pytest.raises(ValueError, match="self-review"),
                    ):
                        review_expiry(
                            conn,
                            eid,
                            "checked",
                            reviewer_ref=" fixture submitter ",
                            reason="fixture",
                            expected_permission_version=versions[c.source_id],
                        )
                    assert not read()["evidence"]
                    stage("CLAIM_PENDING", refresh=True)
                assert review(c, eid)
            assert kind(read()) == "PENDING_VERIFICATION"
            assert read()["sessions"][0]["family_status"][FAMILIES[3]] == "UNKNOWN"
            stage("THREE_CHECKED", refresh=True)
            no = claim(FAMILIES[3], False)
            eid, _, _ = submit(no)
            assert review(no, eid)
            triple = read()
            assert kind(triple) == "TRIPLE_WITCHING"
            assert triple["sessions"][0]["calendar_days_to_session"] == (target - today).days
            assert triple["sessions"][0]["trading_days_to_session"] is None
            stage("TRIPLE", refresh=True)
            triple_cutoff = now()
            yes = claim(FAMILIES[3])
            eid, revision, _ = submit(yes)
            assert revision == 2 and kind(read()) == "PENDING_VERIFICATION"
            assert kind(read(as_of=triple_cutoff.isoformat())) == "TRIPLE_WITCHING"
            stage("FOURTH_REVISION_PENDING", refresh=True)
            assert review(yes, eid)
            assert kind(read()) == "QUADRUPLE_WITCHING"
            stage("QUADRUPLE", refresh=True)

            def calendar(c, days=sessions):
                with psycopg.connect(writer) as conn:
                    return submit_calendar(
                        conn,
                        source_id=c.source_id,
                        family=c.family,
                        contract_ref=c.contract_ref,
                        coverage_start=today,
                        coverage_end=target,
                        sessions=days,
                        source_url=c.source_url,
                        evidence_ref="fixture sessions",
                        submitter_ref="fixture submitter",
                        permission_version=versions[c.source_id],
                    )

            def check_calendar(c, cid, decision="checked"):
                with psycopg.connect(writer) as conn:
                    return review_calendar(
                        conn,
                        cid,
                        decision,
                        reviewer_ref="fixture reviewer",
                        reason="synthetic check",
                        permission_version=versions[c.source_id],
                    )

            for family in FAMILIES:
                c = claim(family)
                cid, _, _ = calendar(c)
                if family == FAMILIES[0]:
                    with (
                        psycopg.connect(writer) as conn,
                        pytest.raises(ValueError, match="self-review"),
                    ):
                        review_calendar(
                            conn,
                            cid,
                            "checked",
                            reviewer_ref=" fixture submitter ",
                            reason="fixture",
                            permission_version=versions[c.source_id],
                        )
                    assert read()["sessions"][0]["trading_days_to_session"] is None
                    stage("CALENDAR_PENDING", refresh=True)
                assert check_calendar(c, cid)
            complete = read()
            assert complete["sessions"][0]["trading_days_to_session"] == len(sessions)
            assert all(
                row["trading_calendar_evidence_ref"] == "fixture sessions"
                for row in complete["evidence"]
            )
            stage("DTE_CHECKED", refresh=True)
            prior = now()
            c = claim("INDEX_OPTION")
            cid, revision, _ = calendar(c, sessions[1:])
            assert revision == 2
            assert read()["sessions"][0]["trading_days_to_session"] is None
            stage("CALENDAR_REVISION_PENDING", refresh=True)
            assert check_calendar(c, cid)
            assert read()["sessions"][0]["trading_days_to_session"] is None
            assert read(as_of=prior.isoformat())["sessions"][0]["trading_days_to_session"] == len(
                sessions
            )
            stage("DTE_CONFLICT", refresh=True)
            # Same-session contradictory family claim blocks classification.
            from dataclasses import replace

            conflict = replace(no, evidence_key="conflicting-fixture")
            cid, _, _ = submit(conflict)
            assert review(conflict, cid)
            assert kind(read()) == "PENDING_VERIFICATION"
            assert read()["sessions"][0]["conflicted"]
            stage("FAMILY_CONFLICT", refresh=True)
            api.cookies.set("__Host-autoaxe-sid", other_sid)
            assert read()["evidence"] == []
            api.cookies.set("__Host-autoaxe-sid", sid)
            grant("cme", False)
            assert kind(read(as_of=triple_cutoff.isoformat())) == "PENDING_VERIFICATION"
            assert all(row["claim"]["source_id"] == "occ" for row in read()["evidence"])
            stage("CME_REVOKED", resync="authorization_changed")
            grant("occ", False)
            assert not read()["evidence"] and not read(as_of=prior.isoformat())["evidence"]
            stage("ALL_REVOKED", resync="authorization_changed")

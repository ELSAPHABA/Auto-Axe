"""Independent pinned expiry evidence versus actual reviewed ledger and input boundary."""

import hashlib
import json
import secrets
import sys
from dataclasses import asdict, replace
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_expiry_cross_document import AS_OF, DAY, evidence
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.entrypoints import expiry_evidence_audit as audit
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.expiry_cli import CalendarInput, parse_submission
from autoaxe.entrypoints.expiry_evidence_audit import compare_ledger, qualify
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.expiry_session_store import (
    query_calendar,
    review_calendar,
    submit_calendar,
)
from autoaxe.infrastructure.expiry_store import query_expiry, review_expiry, submit_expiry
from autoaxe.infrastructure.market_store import PermissionDenied, set_permission
from autoaxe.infrastructure.sessions import create_session


def pack(value):
    return json.dumps(value, default=lambda obj: obj.isoformat()).encode()


def pinned(records, calendar, cutoff):
    raw = pack(
        {
            "version": 1,
            "as_of": cutoff,
            "records": [asdict(r) for r in records],
            "calendar": asdict(calendar),
        }
    )
    return raw, hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("calendar", [False, True])
def test_operator_input_rejects_ambiguous_json(calendar):
    for raw in (b'{"x":1,"x":2}', b'{"x":NaN}', b"\xff", b" " * 32769):
        with pytest.raises(ValueError):
            parse_submission(raw, calendar=calendar)


def test_operator_strict_types_and_round_trip():
    records, calendar = evidence()
    claim = records[0].claim
    assert parse_submission(pack(asdict(claim)), calendar=False) == claim
    bad = asdict(claim)
    bad["family_coverage"] = 0
    with pytest.raises(ValueError):
        parse_submission(pack(bad), calendar=False)
    bad = asdict(claim)
    bad["last_trade_at"] = 1797544800
    with pytest.raises(ValueError):
        parse_submission(pack(bad), calendar=False)
    cal = asdict(calendar)
    del cal["available_at"], cal["permission_version"]
    cal["source_url"] = "https://www.cboe.com/synthetic/calendar"
    assert isinstance(parse_submission(pack(cal), calendar=True), CalendarInput)


def test_compare_flag_requires_explicit_read_authority(monkeypatch, tmp_path, capsys):
    records, calendar = evidence()
    raw, digest = pinned(records, calendar, AS_OF)
    path = tmp_path / "private-bundle.json"
    path.write_bytes(raw)
    monkeypatch.delenv("AUTOAXE_MARKET_READ_DSN", raising=False)
    monkeypatch.setattr(
        sys,
        "argv",
        ["audit", "--evidence-file", str(path), "--evidence-sha256", digest, "--compare-ledger"],
    )
    with pytest.raises(SystemExit) as err:
        audit.main()
    assert err.value.code == 1
    captured = capsys.readouterr()
    assert not captured.out and "SYNTHETIC" not in captured.err


@pytest.mark.integration
def test_pinned_bundle_matches_actual_ledger_then_rejects_pending_and_revoked(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    image = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
    with PostgresContainer(
        image, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(suffix):
            role = f"autoaxe_market_{suffix}"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname="autoaxe_market", user=role, password=passwords[role]
            )

        def grant(approved):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    "cboe_expiry",
                    approved=approved,
                    evidence="synthetic audited contract",
                    fetch=False,
                    storage=approved,
                )
                return conn.execute(
                    "SELECT permission_version FROM catalog.source_registry "
                    "WHERE source_id='cboe_expiry'"
                ).fetchone()[0]

        version = grant(True)
        original, cal = evidence()
        with psycopg.connect(dsn("runtime")) as conn:
            for record in original:
                identifier, _, _ = submit_expiry(
                    conn,
                    record.claim,
                    submitter_ref="submitter",
                    expected_permission_version=version,
                )
                review_expiry(
                    conn,
                    identifier,
                    "checked",
                    reviewer_ref="reviewer",
                    reason="synthetic",
                    expected_permission_version=version,
                )
            identifier, _, _ = submit_calendar(
                conn,
                source_id=cal.source_id,
                family=cal.family,
                contract_ref=cal.contract_ref,
                coverage_start=cal.coverage_start,
                coverage_end=cal.coverage_end,
                sessions=cal.sessions,
                source_url="https://www.cboe.com/synthetic/calendar",
                evidence_ref=cal.evidence_ref,
                submitter_ref="submitter",
                permission_version=version,
            )
            review_calendar(
                conn,
                identifier,
                "checked",
                reviewer_ref="reviewer",
                reason="synthetic",
                permission_version=version,
            )
        with psycopg.connect(dsn("read")) as conn:
            cutoff = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            records = query_expiry(conn, candidate_date=DAY, cutoff=cutoff, private_use=True)
            calendar = query_calendar(
                conn,
                source_id=cal.source_id,
                family=cal.family,
                contract_ref=cal.contract_ref,
                cutoff=cutoff,
                private_use=True,
            )
        assert len(records) == 2 and calendar is not None
        raw, digest = pinned(records, calendar, cutoff)
        assert qualify(raw, digest)["consistent_and_complete"]
        compare_ledger(raw, digest, dsn("read"))
        path = tmp_path / "private-bundle.json"
        path.write_bytes(raw)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", dsn("read"))
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "audit",
                "--evidence-file",
                str(path),
                "--evidence-sha256",
                digest,
                "--compare-ledger",
            ],
        )
        audit.main()
        report = json.loads(capsys.readouterr().out)
        assert report["ledger_match"] and not report["current_rights_verified"]
        assert not report["promotion_authorized"] and not report["source_authenticity_verified"]
        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|expiry-audit-owner"
        app_dsn = psycopg.conninfo.make_conninfo(
            **opts,
            dbname="autoaxe_app",
            user="autoaxe_app_runtime",
            password=passwords["autoaxe_app_runtime"],
        )
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (owner,),
            )
        with psycopg.connect(app_dsn) as conn:
            sid, _ = create_session(conn, owner, issuer, cutoff + timedelta(hours=1))
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app_dsn)
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_BFF_POOL_ENABLED", "false")
        baseline = read_snapshot(sid, "fixture", touch=False)
        assert baseline.expiry_permissions == {"cboe_expiry": version}
        with TestClient(create_app(), base_url="https://testserver") as client:
            client.cookies.set("__Host-autoaxe-sid", sid)
            result = client.get(
                "/api/v1/dashboard/expiry-calendar",
                params={"candidate_date": DAY.isoformat(), "as_of": cutoff.isoformat()},
            )
            assert result.status_code == 200 and len(result.json()["evidence"]) == 2
        # A damaged registry or a backwards DB clock must not turn a future
        # approval or whitespace-only evidence into a current authorization.
        with psycopg.connect(admin, dbname="autoaxe_market") as control:
            previous = control.execute(
                "SELECT verified_at,evidence_ref FROM catalog.source_registry "
                "WHERE source_id='cboe_expiry'"
            ).fetchone()
        assert previous is not None
        for statement in (
            "UPDATE catalog.source_registry SET verified_at=clock_timestamp()+interval '1 day' "
            "WHERE source_id='cboe_expiry'",
            "UPDATE catalog.source_registry SET evidence_ref='   ' WHERE source_id='cboe_expiry'",
        ):
            with psycopg.connect(admin, dbname="autoaxe_market") as control:
                control.execute(statement)
            try:
                with pytest.raises(ValueError):
                    compare_ledger(raw, digest, dsn("read"))
                hidden = read_snapshot(sid, "fixture", touch=False)
                assert not hidden.expiry_permissions
                assert any("authorization_changed" in event for event in changes(baseline, hidden))
                with psycopg.connect(dsn("runtime")) as conn, pytest.raises(PermissionDenied):
                    submit_expiry(
                        conn,
                        original[0].claim,
                        submitter_ref="submitter",
                        expected_permission_version=version,
                    )
            finally:
                with psycopg.connect(admin, dbname="autoaxe_market") as control:
                    control.execute(
                        "UPDATE catalog.source_registry SET verified_at=%s,evidence_ref=%s "
                        "WHERE source_id='cboe_expiry'",
                        previous,
                    )
        compare_ledger(raw, digest, dsn("read"))
        with pytest.raises(ValueError):
            compare_ledger(raw, digest, dsn("runtime"))
        altered = [
            replace(
                records[0], claim=replace(records[0].claim, evidence_ref="other checked document")
            ),
            records[1],
        ]
        with pytest.raises(ValueError):
            compare_ledger(*pinned(altered, calendar, cutoff), dsn("read"))
        with psycopg.connect(dsn("runtime")) as conn:
            identifier, _, _ = submit_expiry(
                conn,
                replace(original[0].claim, evidence_ref="pending revision"),
                submitter_ref="submitter",
                expected_permission_version=version,
            )
        with pytest.raises(ValueError):
            compare_ledger(raw, digest, dsn("read"))
        with psycopg.connect(dsn("runtime")) as conn:
            review_expiry(
                conn,
                identifier,
                "checked",
                reviewer_ref="reviewer",
                reason="synthetic",
                expected_permission_version=version,
            )
        with pytest.raises(ValueError):
            compare_ledger(raw, digest, dsn("read"))
        grant(False)
        with pytest.raises(ValueError):
            compare_ledger(raw, digest, dsn("read"))

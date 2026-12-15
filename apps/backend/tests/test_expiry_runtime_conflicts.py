"""Runtime same-contract contradiction fence; no exchange requests."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from test_expiry_cross_document import AS_OF, DAY, LAST, SEEN, evidence
from test_phase2_expiry_evidence import claim

from autoaxe.domain.calendars import FAMILIES, FamilyState, Witching
from autoaxe.domain.expiry_dte import calendar_witching_dte, product_session_dte
from autoaxe.domain.expiry_evidence import ReviewedExpiry, classify_reviewed


def core(at=SEEN, version=2):
    return [ReviewedExpiry(claim(f), 1, at, at, version) for f in FAMILIES if f != "INDEX_OPTION"]


@pytest.mark.parametrize(
    "change",
    [
        {"last_trade_date": DAY},
        {"nominal_expiry_date": LAST},
        {"settlement_basis": "PM"},
        {"settlement_at": datetime(2026, 12, 18, 21, tzinfo=UTC)},
        {"processing_date": LAST},
    ],
)
def test_explicit_contradiction_prevents_confirmed_witching(change):
    records, _ = evidence()
    a, b = records
    if "settlement_basis" in change or "settlement_at" in change or "processing_date" in change:
        a = replace(a, claim=replace(a.claim, **change))
    else:
        b = replace(b, claim=replace(b.claim, **change))
    result = classify_reviewed(DAY, [*core(), a, b], AS_OF)[0]
    assert result.conflicted and result.event_type == Witching.PENDING
    assert result.family_status["INDEX_OPTION"] == FamilyState.UNKNOWN
    assert calendar_witching_dte(result, AS_OF) is None


def test_conflict_is_pit_scoped_and_correction_restores_consistency():
    records, _ = evidence()
    a, b = records
    later = AS_OF + timedelta(seconds=1)
    bad = replace(b, claim=replace(b.claim, last_trade_date=DAY), available_at=later)
    fixed = replace(b, revision=2, first_seen_at=later, available_at=later + timedelta(seconds=1))
    rows = [*core(), a, bad, fixed]
    assert classify_reviewed(DAY, rows, AS_OF)[0].event_type == Witching.QUADRUPLE
    assert classify_reviewed(DAY, rows, later)[0].conflicted
    assert classify_reviewed(DAY, rows, fixed.available_at)[0].event_type == Witching.QUADRUPLE


def test_same_contract_displaced_session_conflicts_both_days_not_distinct_contracts():
    records, _ = evidence()
    a, b = records
    moved = replace(a, claim=replace(a.claim, session_date=LAST))
    result = classify_reviewed(DAY, [*core(), moved, b], AS_OF)
    assert len(result) == 2 and all(row.conflicted for row in result)
    different = replace(moved, claim=replace(moved.claim, contract_ref="DIFFERENT"))
    assert not any(row.conflicted for row in classify_reviewed(DAY, [*core(), different, b], AS_OF))


def test_legacy_missing_precision_not_a_conflict_and_calendar_explicit_contradiction():
    records, calendar = evidence()
    assert classify_reviewed(DAY, [*core(), records[0]], AS_OF)[0].event_type == Witching.QUADRUPLE
    calendar = replace(calendar, coverage_start=AS_OF.date())
    assert product_session_dte(records[0], calendar, AS_OF) == 2
    assert product_session_dte(records[0], replace(calendar, sessions=(DAY,)), AS_OF) is None
    # Last trade is outside calendar coverage: not a contradiction, and
    # coverage of today..target is still independently required.
    assert product_session_dte(records[0], calendar, AS_OF + timedelta(days=3)) == 0


def test_runtime_api_suppresses_per_contract_dte_and_calendar_contradiction(monkeypatch):
    from autoaxe.adapters import expiry_api

    records, calendar = evidence()
    a, b = records
    visible = [*core(), a, b]
    calendar = replace(calendar, coverage_start=AS_OF.date())
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.execute.return_value.fetchone.return_value = (AS_OF,)
    monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", "synthetic")
    monkeypatch.setattr(expiry_api, "identity_dsn", lambda: "synthetic")
    monkeypatch.setattr(expiry_api.psycopg, "connect", lambda *args, **kw: conn)
    monkeypatch.setattr(
        expiry_api, "authorize", lambda *args, **kw: SimpleNamespace(subject_ref="fixture")
    )
    monkeypatch.setattr(expiry_api, "query_expiry", lambda *args, **kw: visible)
    monkeypatch.setattr(expiry_api, "query_calendar", lambda *args, **kw: calendar)

    def read():
        return expiry_api.get_expiry_calendar(
            SimpleNamespace(state=SimpleNamespace(request_id="fixture")),
            candidate_date=DAY,
            session_id="fixture",
            as_of=AS_OF,
        )

    def contract_rows(result):
        return [row for row in result.evidence if row.claim.family == "INDEX_OPTION"]

    good = read()
    assert good.sessions[0].event_type == Witching.QUADRUPLE
    assert all(row.trading_days_to_expiry == 2 for row in contract_rows(good))
    visible[-1] = replace(b, claim=replace(b.claim, last_trade_date=DAY))
    bad = read()
    assert bad.sessions[0].conflicted and bad.sessions[0].event_type == Witching.PENDING
    assert all(
        row.calendar_days_to_expiry is None and row.trading_days_to_expiry is None
        for row in contract_rows(bad)
    )
    visible[-1] = replace(b, claim=replace(b.claim, last_trade_date=None))
    calendar = replace(calendar, sessions=(DAY,))
    bad_calendar = read()
    assert bad_calendar.sessions[0].event_type == Witching.QUADRUPLE
    assert all(row.trading_days_to_expiry is None for row in contract_rows(bad_calendar))


@pytest.mark.integration
def test_reviewed_contract_conflict_runtime_pit_and_grant_disposable(monkeypatch):
    """Actual PG ledger submit/review/read, with independently reviewed synthetic facts."""
    import secrets
    from pathlib import Path

    import psycopg
    from testcontainers.postgres import PostgresContainer

    from autoaxe.infrastructure.db_bootstrap import provision
    from autoaxe.infrastructure.expiry_store import query_expiry, review_expiry, submit_expiry
    from autoaxe.infrastructure.market_store import set_permission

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

        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            versions = {}
            for source in ("occ", "cme", "cboe_expiry"):
                set_permission(
                    conn,
                    source,
                    approved=True,
                    evidence="synthetic conflict test",
                    fetch=False,
                    storage=True,
                    trading=False,
                    redistribution=False,
                )
                versions[source] = conn.execute(
                    "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                    (source,),
                ).fetchone()[0]

        def submit(item):
            version = versions[item.source_id]
            with psycopg.connect(dsn("runtime")) as conn:
                identifier, _, _ = submit_expiry(
                    conn,
                    item,
                    submitter_ref="synthetic submitter",
                    expected_permission_version=version,
                )
                assert review_expiry(
                    conn,
                    identifier,
                    "checked",
                    reviewer_ref="independent fixture reviewer",
                    reason="synthetic source-specific review",
                    expected_permission_version=version,
                )

        def now():
            with psycopg.connect(dsn("read")) as conn:
                return conn.execute("SELECT clock_timestamp()").fetchone()[0]

        def state(at, private=True):
            with psycopg.connect(dsn("read")) as conn:
                rows = query_expiry(conn, candidate_date=DAY, cutoff=at, private_use=private)
                return classify_reviewed(DAY, rows, at)[0]

        a, b = [r.claim for r in evidence()[0]]
        for item in [*(r.claim for r in core()), a]:
            submit(item)
        good = now()
        assert state(good).event_type == Witching.QUADRUPLE
        assert state(good, False).event_type == Witching.PENDING
        submit(replace(b, last_trade_date=DAY))
        bad = now()
        assert state(bad).conflicted and state(bad).event_type == Witching.PENDING
        assert state(good).event_type == Witching.QUADRUPLE
        submit(b)
        assert state(now()).event_type == Witching.QUADRUPLE
        assert state(bad).conflicted
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "cboe_expiry",
                approved=False,
                evidence="synthetic revoke",
                fetch=False,
                storage=False,
                trading=False,
                redistribution=False,
            )
        assert state(good).event_type == Witching.PENDING

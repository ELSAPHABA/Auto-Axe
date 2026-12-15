"""Actual disposable PG17; no network fetches, no real source grants."""

import json
import os
import secrets
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import psycopg
import pytest
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.official_releases import parse_release
from autoaxe.application import document_fetch, official_poll, pizzint_poll
from autoaxe.application.collection import FetchError
from autoaxe.application.official_macro import OfficialSourceError
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, set_permission

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"


@pytest.mark.integration
def test_late_results_and_errors_cannot_replace_current_circuits(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    secret = secrets.token_urlsafe(24)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secret, dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")
        dsn = psycopg.conninfo.make_conninfo(
            **opts,
            dbname="autoaxe_market",
            user="autoaxe_market_runtime",
            password=passwords["autoaxe_market_runtime"],
        )

        def admin_market():
            return psycopg.connect(admin, dbname="autoaxe_market")

        def row(sql, params=()):
            with psycopg.connect(dsn) as conn:
                return conn.execute(sql, params).fetchone()

        def approve(source, approved=True):
            with admin_market() as conn:
                set_permission(
                    conn,
                    source,
                    approved=approved,
                    evidence="synthetic only",
                    fetch=approved,
                    storage=approved,
                )

        def circuit(source):
            return row(
                "SELECT permission_version,blocked,retry_at,reason FROM ops.poll_circuits "
                "WHERE source_id=%s",
                (source,),
            )

        def block(source, permanent):
            # Test-owned administrator imposes a new independent denial while
            # the callback is in flight. Keep exact committed bytes for comparison.
            with admin_market() as conn:
                conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("source:" + source,)
                )
                conn.execute(
                    """INSERT INTO ops.poll_circuits
                    SELECT source_id,permission_version,%s,clock_timestamp()+interval '2 days',
                    'independent_fixture_denial' FROM catalog.source_registry WHERE source_id=%s
                    ON CONFLICT(source_id) DO UPDATE SET
                    permission_version=EXCLUDED.permission_version,
                    blocked=EXCLUDED.blocked,retry_at=EXCLUDED.retry_at,reason=EXCLUDED.reason""",
                    (permanent, source),
                )
            return circuit(source)

        def due(mode, clear=False):
            with admin_market() as conn:
                if mode == "pizza":
                    conn.execute(
                        "UPDATE ops.poll_slots SET last_enqueued_at=clock_timestamp()"
                        "-interval '301 seconds' WHERE series_id=%s",
                        (pizzint_poll.SERIES,),
                    )
                else:
                    conn.execute(
                        "UPDATE ops.official_poll_slots SET next_requested_at=clock_timestamp() "
                        "WHERE task_id=%s",
                        ("boj_effective" if mode == "official" else "document:boj",),
                    )
                if clear:
                    conn.execute(
                        "DELETE FROM ops.poll_circuits WHERE source_id=%s",
                        ("pizzint" if mode == "pizza" else "boj",),
                    )

        def forbidden(_permit):
            pytest.fail("blocked or abandoned slot dispatched")

        persist = MagicMock()

        def run(mode, fetch):
            if mode == "official":
                return official_poll.poll_once(dsn, "boj_effective", fetch)
            if mode == "document":
                return document_fetch.capture_once(dsn, "boj", fetch, persist=persist)
            return pizzint_poll.poll_once(dsn, fetch)

        def slot(mode):
            if mode == "pizza":
                return row(
                    "SELECT * FROM ops.poll_slots WHERE series_id=%s", (pizzint_poll.SERIES,)
                )
            return row(
                "SELECT * FROM ops.official_poll_slots WHERE task_id=%s",
                ("boj_effective" if mode == "official" else "document:boj",),
            )

        def candidate(mode):
            now = min(row("SELECT clock_timestamp()")[0], datetime.now(UTC)) - timedelta(seconds=1)
            if mode == "pizza":
                return {
                    "series_id": pizzint_poll.SERIES,
                    "value": "3",
                    "source_event_at": now.isoformat(),
                    "quality": "manual_review_required",
                    "automated_trading_allowed": False,
                }
            if mode == "document":
                return "synthetic document receipt"
            body = {
                "STATUS": 200,
                "NEXTPOSITION": None,
                "PARAMETER": {"DB": "FM01"},
                "RESULTSET": [
                    {
                        "SERIES_CODE": "STRDCLUCON",
                        "UNIT": "percent per annum",
                        "FREQUENCY": "DAILY",
                        "VALUES": {
                            "SURVEY_DATES": [
                                int((now.date() - timedelta(days=1)).strftime("%Y%m%d"))
                            ],
                            "VALUES": [0.7],
                        },
                    }
                ],
            }
            return parse_release("boj_effective", json.dumps(body).encode(), now)

        def counts():
            return row(
                "SELECT (SELECT count(*) FROM indicators.event_calendar WHERE source_id='boj'),"
                "(SELECT count(*) FROM market.observations WHERE series_id=%s)",
                (pizzint_poll.SERIES,),
            )

        approve("boj")
        approve("pizzint")
        for mode in ("official", "document", "pizza"):
            child = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    """
import os, sys
from autoaxe.application import official_poll, document_fetch, pizzint_poll
def abandoned(permit):
    permit()
    print('committed reservation; callback reached', flush=True)
    os._exit(17)
dsn = sys.stdin.read()
mode = sys.argv[1]
if mode == 'official': official_poll.poll_once(dsn, 'boj_effective', abandoned)
elif mode == 'document': document_fetch.capture_once(dsn, 'boj', abandoned)
else: pizzint_poll.poll_once(dsn, abandoned)
""",
                    mode,
                ],
                input=dsn,
                text=True,
                capture_output=True,
                timeout=25,
                check=False,
            )
            assert (
                child.returncode == 17
                and child.stdout.strip() == "committed reservation; callback reached"
            )
            old = slot(mode)
            assert old is not None
            if mode == "document":
                with pytest.raises(PermissionDenied, match="not due"):
                    run(mode, forbidden)
            else:
                assert run(mode, forbidden) == "not_due"
            assert slot(mode) == old
            print(f"{mode}: abrupt exit17, durable reservation retained", flush=True)

        assert counts() == (0, 0)
        # Late failure in one BOJ path must not overwrite a circuit that
        # protects BOTH paths; check both directions and PizzINT independently.
        for mode in ("official", "document", "pizza"):
            source = "pizzint" if mode == "pizza" else "boj"
            due(mode, clear=True)
            expected = []

            def late_error(permit, expected=expected, source=source, mode=mode):
                permit()
                expected.append(block(source, permanent=True))
                if mode == "pizza":
                    raise FetchError(429, "1")
                raise OfficialSourceError("synthetic late error", status=429, retry_header="1")

            if mode == "document":
                with pytest.raises(PermissionDenied, match="circuit"):
                    run(mode, late_error)
            else:
                assert run(mode, late_error) == (
                    "blocked" if mode == "official" else "permission_changed"
                )
            assert circuit(source) == expected[0]
            # Rotate grant; two-day cooldown must still prevent dispatch.
            approve(source)
            due(mode)
            if mode == "document":
                with pytest.raises(PermissionDenied, match="circuit"):
                    run(mode, forbidden)
                assert run("official", forbidden) == "blocked"
            elif mode == "official":
                assert run(mode, forbidden) == "blocked"
                with pytest.raises(PermissionDenied, match="circuit"):
                    run("document", forbidden)
            else:
                assert run(mode, forbidden) == "cooldown"
            assert circuit(source) == expected[0]
            print(
                f"{mode}: late 429 preserved independent two-day denial across grant rotation",
                flush=True,
            )

            due(mode, clear=True)
            expected.clear()

            def late_success(permit, expected=expected, source=source, mode=mode):
                permit()
                value = candidate(mode)
                expected.append(block(source, permanent=False))
                return value

            if mode == "document":
                with pytest.raises(PermissionDenied, match="circuit"):
                    run(mode, late_success)
            else:
                assert run(mode, late_success) == (
                    "blocked" if mode == "official" else "permission_changed"
                )
            assert circuit(source) == expected[0] and counts() == (0, 0)
            persist.assert_not_called()
            print(f"{mode}: late successful candidate denied, no writes", flush=True)

            # Exact reservation identity changes under same current grant.
            due(mode, clear=True)

            def replaced(permit, mode=mode):
                permit()
                value = candidate(mode)
                with admin_market() as conn:
                    if mode == "pizza":
                        conn.execute(
                            "UPDATE ops.poll_slots SET last_enqueued_at=clock_timestamp() "
                            "WHERE series_id=%s",
                            (pizzint_poll.SERIES,),
                        )
                    else:
                        conn.execute(
                            "UPDATE ops.official_poll_slots SET "
                            "last_requested_at=clock_timestamp() "
                            "WHERE task_id=%s",
                            ("boj_effective" if mode == "official" else "document:boj",),
                        )
                return value

            if mode == "document":
                with pytest.raises(PermissionDenied, match="reservation"):
                    run(mode, replaced)
            else:
                assert run(mode, replaced) == (
                    "blocked" if mode == "official" else "permission_changed"
                )
            assert counts() == (0, 0) and circuit(source) is None
            persist.assert_not_called()
            print(f"{mode}: replaced reservation denied", flush=True)

        # Explicitly advance disposable slots only; do not simulate provider
        # uptime or alter real clocks. Healthy sources recover independently.
        for mode in ("official", "document", "pizza"):
            due(mode, clear=True)
            result = run(mode, lambda permit, mode=mode: (permit(), candidate(mode))[1])
            assert result == ("synthetic document receipt" if mode == "document" else "stored")
        persist.assert_called_once()
        assert counts() == (1, 1)
        print("recovery: official rows=1, document persistence=1, pizza observations=1", flush=True)

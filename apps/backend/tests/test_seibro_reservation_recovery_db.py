"""New SEIBro reservation/launch fence proof; synthetic PG17 only, no browser or provider."""

import json
import os
import secrets
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from test_seibro_browser_runner import daily_sample, sample
from testcontainers.postgres import PostgresContainer

from autoaxe.application import seibro_browser_runner as runner
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, set_permission

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"


@pytest.mark.integration
def test_seibro_abandoned_reservation_and_late_result_fences(monkeypatch):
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

        def approve(approved=True):
            with admin_market() as conn:
                set_permission(
                    conn,
                    "seibro",
                    approved=approved,
                    evidence="synthetic only",
                    fetch=approved,
                    storage=approved,
                )
                if approved:
                    conn.execute("""INSERT INTO ops.seibro_adapter_grants
                        (permission_version,adapter_version,schema_version,interval_seconds,
                         reviewer_ref,evidence_ref)
                        SELECT permission_version,1,1,86400,'fixture','fixture'
                        FROM catalog.source_registry WHERE source_id='seibro'""")

        def row(sql):
            with psycopg.connect(dsn) as conn:
                return conn.execute(sql).fetchone()

        def slot():
            return row(
                "SELECT last_requested_at,next_requested_at,permission_version "
                "FROM ops.official_poll_slots WHERE task_id='seibro_browser'"
            )

        def counts():
            return row(
                "SELECT (SELECT count(*) FROM ops.seibro_captures),"
                "(SELECT count(*) FROM ops.seibro_daily_batches),"
                "(SELECT count(*) FROM ops.seibro_validated_promotions),"
                "(SELECT count(*) FROM indicators.seibro_top50_snapshots)"
            )

        def advance_fixture_slot():
            # Advance only this disposable test-owned slot, not the host clock.
            with admin_market() as conn:
                conn.execute(
                    "UPDATE ops.official_poll_slots SET next_requested_at=clock_timestamp() "
                    "WHERE task_id='seibro_browser'"
                )

        def forbidden(_ticket):
            pytest.fail("stale or not-due reservation launched")

        def single(launch):
            return runner.capture_once(dsn, country="US", period="1", basis="4", launch=launch)

        def daily(launch):
            return runner.capture_daily(dsn, launch=launch)

        approve()
        # Actual separate process reserves and commits, then exits abruptly
        # before any launch/result. No DSN in arguments or stdout.
        child = subprocess.run(
            [
                sys.executable,
                "-c",
                """
import json, os, sys, psycopg
from autoaxe.application.seibro_browser_runner import reserve_browser
with psycopg.connect(sys.stdin.read(), connect_timeout=3) as conn:
    ticket = reserve_browser(conn, country='US', period='1', basis='4')
print(json.dumps(ticket), flush=True)
os._exit(17)
""",
            ],
            input=dsn,
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )
        assert child.returncode == 17
        abandoned = json.loads(child.stdout)
        first = slot()
        assert first[1] - first[0] >= timedelta(seconds=86400)
        assert first[2] == abandoned["permission_version"]
        assert single(forbidden) == daily(forbidden) == "not_due"
        assert slot() == first and counts() == (0, 0, 0, 0)
        print(
            "abandoned_process_exit=17; source-wide slot retained; zero launch/result", flush=True
        )

        # Replace reservation using a synthetic due transition. Old ticket
        # cannot launch even though its deadline and grant are still current.
        advance_fixture_slot()
        with psycopg.connect(dsn) as conn:
            replacement = runner.reserve_daily(conn)
        assert replacement and slot() != first
        with monkeypatch.context() as patch:
            patch.setattr(runner, "reserve_browser", lambda *_a, **_k: abandoned)
            with pytest.raises(PermissionDenied, match="reservation changed"):
                single(forbidden)
        assert counts() == (0, 0, 0, 0)

        # Same slot, current grant, but a source-wide cooldown opened after
        # reservation must stop prelaunch, including a previous grant's cooldown.
        with admin_market() as conn:
            conn.execute(
                "INSERT INTO ops.poll_circuits VALUES "
                "('seibro',%s,false,clock_timestamp()+interval '1 hour','fixture_cooldown')",
                (replacement["permission_version"],),
            )
        with monkeypatch.context() as patch:
            patch.setattr(runner, "reserve_daily", lambda *_a, **_k: replacement)
            with pytest.raises(PermissionDenied, match="circuit"):
                daily(forbidden)
        with admin_market() as conn:
            conn.execute("DELETE FROM ops.poll_circuits WHERE source_id='seibro'")

        # Time bounds use actual DB time; create a fixture-only expired slot
        # and matching ticket with no sleep or machine-clock modification.
        with admin_market() as conn:
            expired = conn.execute(
                "UPDATE ops.official_poll_slots SET "
                "last_requested_at=clock_timestamp()-interval '251 seconds' "
                "WHERE task_id='seibro_browser' RETURNING last_requested_at"
            ).fetchone()[0]
        expired_ticket = {**abandoned, "deadline": (expired + timedelta(seconds=250)).isoformat()}
        with monkeypatch.context() as patch:
            patch.setattr(runner, "reserve_browser", lambda *_a, **_k: expired_ticket)
            with pytest.raises(ValueError, match="outside active window"):
                single(forbidden)
        assert counts() == (0, 0, 0, 0)
        print("replacement, circuit, expired slot blocked before launch", flush=True)

        # In-flight revoke/rotation makes even a valid typed result unusable;
        # committed source-wide reservation survives reapproval.
        advance_fixture_slot()

        def revoke_after_launch(ticket):
            stamp = row("SELECT clock_timestamp()")[0]
            approve(False)
            approve()
            return sample() | {"retrieved_at_utc": stamp.isoformat()}

        with pytest.raises(PermissionDenied, match="grant changed"):
            single(revoke_after_launch)
        assert single(forbidden) == daily(forbidden) == "not_due"
        assert counts() == (0, 0, 0, 0)

        # A new circuit after launch also invalidates the result, before any
        # 15-scope stage/snapshot writes; no reissue under the same slot.
        advance_fixture_slot()

        def circuit_after_launch(ticket):
            stamp = row("SELECT clock_timestamp()")[0]
            with admin_market() as conn:
                conn.execute(
                    "INSERT INTO ops.poll_circuits VALUES ('seibro',%s,true,NULL,'fixture_block')",
                    (ticket["permission_version"],),
                )
            return daily_sample(stamp)

        with pytest.raises(PermissionDenied, match="circuit"):
            daily(circuit_after_launch)
        assert counts() == (0, 0, 0, 0)
        with pytest.raises(PermissionDenied, match="circuit"):
            daily(forbidden)
        approve()  # New fixture grant supersedes permanent old-grant block, not slot.
        assert daily(forbidden) == "not_due"
        print(
            "in-flight revoke/regrant and circuit blocked; no partial writes or same-slot retry",
            flush=True,
        )

        # Authorized next slot, one complete synthetic batch only.
        advance_fixture_slot()
        assert daily(lambda _t: daily_sample(row("SELECT clock_timestamp()")[0])).startswith(
            "validated "
        )
        assert counts() == (15, 1, 15, 15)
        assert daily(forbidden) == single(forbidden) == "not_due"
        print("next slot validated: captures=15,batches=1,receipts=15,snapshots=15", flush=True)

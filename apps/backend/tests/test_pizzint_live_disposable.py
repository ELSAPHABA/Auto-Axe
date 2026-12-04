"""Explicit opt-in: real PizzINT API -> dedicated polling -> disposable PostgreSQL.

Never run as the default CI suite or against an operator database. No raw
dashboard response is written to disk, logs or PostgreSQL. The scraper child
is passed no database credentials; it outputs only five normalized fields.
"""

import json
import os
import secrets
import subprocess
from pathlib import Path

import psycopg
import pytest
from testcontainers.postgres import PostgresContainer

from autoaxe.application.pizzint_poll import SERIES, poll_once
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, gate, set_permission

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
MARKER = "PIZZINT_NORMALIZED_CANDIDATE="


@pytest.mark.integration
@pytest.mark.skipif(
    os.environ.get("AUTOAXE_TEST_PIZZINT_LIVE") != "1",
    reason="requires explicit single-API-request opt-in",
)
def test_pizzint_real_json_in_disposable_market_db(monkeypatch):
    scraper = ROOT / "apps" / "scraper" / ".venv" / "Scripts" / "python.exe"
    if not scraper.is_file():
        pytest.skip("scraper virtual environment unavailable")

    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    secret = secrets.token_urlsafe(24)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secret, dbname="postgres"
    ) as pg:
        opts = {"host": pg.get_container_host_ip(), "port": pg.get_exposed_port(5432)}
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, ROOT / "apps" / "backend" / "alembic.ini")

        market = psycopg.conninfo.make_conninfo(
            **opts,
            dbname="autoaxe_market",
            user="autoaxe_market_runtime",
            password=passwords["autoaxe_market_runtime"],
        )
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "pizzint",
                approved=True,
                evidence="TEMPORARY DISPOSABLE PizzINT API TEST ONLY",
                fetch=True,
                storage=True,
                redistribution=False,
                trading=False,
            )

        script = f"""
import json
from autoaxe_scraper.scrapling_chain import fetch_http_document
from autoaxe_scraper.transport import parse_pizzint_json
document = fetch_http_document("pizzint", permit=lambda: None, browser_egress_verified=False)
candidate = parse_pizzint_json(document)
print("{MARKER}" + json.dumps(candidate, separators=(",",":"), ensure_ascii=True))
"""
        # Preserve Python/runtime essentials only, not the backend DSN or
        # connected application credentials in the scraper subprocess.
        allowed_env = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "PYTHONIOENCODING"}
        child_env = {key: value for key, value in os.environ.items() if key.upper() in allowed_env}
        events = []

        def fetch(permit):
            permit()
            captured = subprocess.run(
                [str(scraper), "-c", script],
                cwd=ROOT,
                env=child_env,
                capture_output=True,
                text=True,
                check=True,
                timeout=25,
            )
            lines = [
                line.removeprefix(MARKER)
                for line in captured.stdout.splitlines()
                if line.startswith(MARKER)
            ]
            assert len(lines) == 1, "normalized PizzINT result missing or repeated"
            item = json.loads(lines[0])
            assert set(item) == {
                "series_id",
                "value",
                "source_event_at",
                "quality",
                "automated_trading_allowed",
            }
            assert item["series_id"] == SERIES
            assert item["value"] in ("1", "2", "3", "4", "5")
            assert item["automated_trading_allowed"] is False
            permit()
            events.append(item)
            return item

        assert poll_once(market, fetch) == "stored"
        with psycopg.connect(market) as conn:
            row = conn.execute(
                "SELECT value,source_event_at,metadata FROM market.observations WHERE series_id=%s",
                (SERIES,),
            ).fetchall()
            assert len(row) == 1
            assert str(row[0][0]) == events[0]["value"]
            assert row[0][1].isoformat() == events[0]["source_event_at"]
            assert row[0][2] == {}
            with pytest.raises(PermissionDenied):
                gate(conn, SERIES, "trading")

        assert poll_once(market, lambda permit: pytest.fail("repeat request")) == "not_due"

    # PostgresContainer is disposed before returning; test never uses the
    # operator's actual database or changes its source permission registry.

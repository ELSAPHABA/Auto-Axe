"""BLS explicit CLI and scheduled collection share one authorized poll path."""

import hashlib
import json
import os
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.macro_sources import BLS_IDS
from autoaxe.application.official_macro import collect_bls_v1
from autoaxe.application.official_poll import PollOutcome, fetch_release, poll_once
from autoaxe.entrypoints import official_cli
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.event_store import query_events
from autoaxe.infrastructure.market_store import set_permission

NOW = datetime(2026, 12, 15, tzinfo=UTC)
CPI = "CUUR0000SA0"
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
PAYLOAD = {
    "status": "REQUEST_SUCCEEDED",
    "Results": {
        "series": [
            {"seriesID": CPI, "data": [{"year": "2026", "period": "M10", "value": "321.50"}]}
        ]
    },
}


def test_bls_exact_wire_sha_not_normalized_json_hash():
    raw = json.dumps(PAYLOAD, indent=2).encode() + b"\n"
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=raw, headers={"content-type": "application/json"})
        ),
        trust_env=False,
    ) as client:
        (event,) = collect_bls_v1(
            client, authorize=lambda: None, series_ids=(CPI,), clock=lambda: NOW
        )
    assert event.response_sha256 == hashlib.sha256(raw).hexdigest()
    assert event.capture_permission_version is None
    assert event.actual == "321.5"
    assert event.released_at is None and event.available_at == NOW


def test_explicit_cli_preserves_subset_and_success_output(monkeypatch, capsys):
    monkeypatch.setenv("AUTOAXE_MARKET_RUNTIME_DSN", "fixture-only")
    monkeypatch.setattr(sys, "argv", ["official_cli", "--execute-approved", "--series", CPI])
    seen = []

    def permit():
        pass

    def collect(client, *, authorize, series_ids):
        assert not client.trust_env and not client.follow_redirects
        assert authorize is permit and series_ids == (CPI,)
        seen.append(series_ids)
        return []

    def report(dsn, task_id, fetch):
        assert dsn == "fixture-only" and task_id == "bls_actual"
        assert fetch(permit) == []
        return PollOutcome("stored", 1, 1, 7)

    monkeypatch.setattr(official_cli, "collect_bls_v1", collect)
    monkeypatch.setattr(official_cli, "poll_once_report", report)
    official_cli.main()
    assert seen == [(CPI,)]
    assert json.loads(capsys.readouterr().out) == {
        "source": "bls",
        "observations": 1,
        "new_revisions": 1,
        "daily_requests_used": 7,
    }


@pytest.mark.parametrize("status", ["busy", "blocked", "not_due", "failed"])
def test_explicit_cli_nonstored_outcome_is_not_success(monkeypatch, capsys, status):
    monkeypatch.setenv("AUTOAXE_MARKET_RUNTIME_DSN", "fixture-only")
    monkeypatch.setattr(sys, "argv", ["official_cli", "--execute-approved", "--series", CPI])
    monkeypatch.setattr(official_cli, "poll_once_report", lambda *_: PollOutcome(status))
    with pytest.raises(SystemExit) as failure:
        official_cli.main()
    assert failure.value.code == 1
    capture = capsys.readouterr()
    assert not capture.out and capture.err == f"BLS collection {status}\n"


@pytest.mark.parametrize("args", [["--series", CPI], ["--execute-approved", "--series", CPI, CPI]])
def test_explicit_cli_invalid_optin_or_subset_does_not_reserve(monkeypatch, args):
    monkeypatch.setenv("AUTOAXE_MARKET_RUNTIME_DSN", "fixture-only")
    monkeypatch.setattr(sys, "argv", ["official_cli", *args])
    monkeypatch.setattr(official_cli, "poll_once_report", lambda *_: pytest.fail("reserved"))
    with pytest.raises(SystemExit) as failure:
        official_cli.main()
    assert failure.value.code == 2


@pytest.mark.integration
def test_legacy_bls_cli_shares_slot_circuit_quota_and_provenance(monkeypatch, capsys):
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
        monkeypatch.setenv("AUTOAXE_MARKET_RUNTIME_DSN", writer)

        def row(sql):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                return conn.execute(sql).fetchone()

        def now():
            return row("SELECT clock_timestamp()")[0]

        def grant(approved=True):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    "bls",
                    approved=approved,
                    fetch=approved,
                    storage=approved,
                    evidence="synthetic BLS CLI fixture",
                    redistribution=False,
                )
                return conn.execute(
                    "SELECT permission_version FROM catalog.source_registry WHERE source_id='bls'"
                ).fetchone()[0]

        def due():
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.official_poll_slots SET next_requested_at="
                    "clock_timestamp()-interval '5 seconds' "
                    "WHERE task_id='bls_actual'"
                )

        def quota():
            return row(
                "SELECT sum(requests_used) FROM ops.official_api_quota WHERE source_id='bls'"
            )[0]

        def events(cutoff=None):
            with psycopg.connect(reader) as conn:
                return {
                    e.event_key: e
                    for e in query_events(
                        conn, cutoff=cutoff or now(), source_id="bls", private_use=True
                    )
                }

        calls = []
        client_cls = httpx.Client
        actual_collect = collect_bls_v1

        def invoke_cli(handler, expected_status="stored"):
            capsys.readouterr()

            def client(**kwargs):
                return client_cls(transport=httpx.MockTransport(handler), **kwargs)

            def collect(client, *, authorize, series_ids):
                return actual_collect(client, authorize=authorize, series_ids=series_ids, clock=now)

            with monkeypatch.context() as patch:
                patch.setattr(sys, "argv", ["official_cli", "--execute-approved", "--series", CPI])
                patch.setattr(official_cli.httpx, "Client", client)
                patch.setattr(official_cli, "collect_bls_v1", collect)
                if expected_status == "stored":
                    official_cli.main()
                else:
                    with pytest.raises(SystemExit) as failure:
                        official_cli.main()
                    assert failure.value.code == 1
            capture = capsys.readouterr()
            if expected_status == "stored":
                return json.loads(capture.out)
            assert not capture.out and capture.err.endswith(f"BLS collection {expected_status}\n")
            return None

        def forbidden(_):
            pytest.fail("blocked legacy or scheduled request dispatched")

        def handler(raw, status=200, retry_after=None):
            def respond(request):
                assert request.method == "POST" and request.url.host == "api.bls.gov"
                assert request.headers["accept-encoding"] == "identity"
                calls.append(json.loads(request.content)["seriesid"])
                headers = {"content-type": "application/json"}
                if retry_after:
                    headers["retry-after"] = retry_after
                return httpx.Response(status, content=raw, headers=headers)

            return respond

        invoke_cli(forbidden, "blocked")
        assert quota() is None
        version = grant()
        raw = json.dumps(PAYLOAD, indent=2).encode() + b"\n"
        assert invoke_cli(handler(raw)) == {
            "source": "bls",
            "observations": 1,
            "new_revisions": 1,
            "daily_requests_used": 1,
        }
        cutoff = now()
        first = events(cutoff)["US_CPI:2026-10"]
        assert first.response_sha256 == hashlib.sha256(raw).hexdigest()
        assert first.capture_permission_version == version
        assert first.released_at is None and first.revision == 1
        assert poll_once(writer, "bls_actual", forbidden) == "not_due"
        invoke_cli(forbidden, "not_due")
        assert quota() == 1
        with psycopg.connect(writer) as leader:
            leader.execute("SELECT pg_advisory_lock(hashtextextended('official:bls',0))")
            invoke_cli(forbidden, "busy")
            assert quota() == 1
        interval = row(
            "SELECT extract(epoch FROM next_requested_at-last_requested_at) "
            "FROM ops.official_poll_slots WHERE task_id='bls_actual'"
        )[0]
        # PostgreSQL evaluates two separate clock_timestamp() calls.
        assert 3599 <= interval <= 3601

        # A scheduled batch includes the original subset. A different wire
        # envelope with identical semantic CPI must retain its first proof.
        due()
        values = {CPI: "321.50", "CES0000000001": "159000", "LNS14000000": "4.2"}
        full = {
            "status": "REQUEST_SUCCEEDED",
            "Results": {
                "series": [
                    {
                        "seriesID": sid,
                        "data": [{"year": "2026", "period": "M10", "value": values[sid]}],
                    }
                    for sid in BLS_IDS
                ]
            },
        }
        full_raw = json.dumps(full).encode()
        with client_cls(
            transport=httpx.MockTransport(handler(full_raw)), trust_env=False
        ) as client:
            assert (
                poll_once(
                    writer,
                    "bls_actual",
                    lambda permit: fetch_release("bls_actual", client, permit, clock=now),
                )
                == "stored"
            )
        latest = events()
        assert len(latest) == 3 and latest["US_CPI:2026-10"] == first
        assert all(
            e.response_sha256 == hashlib.sha256(full_raw).hexdigest()
            for key, e in latest.items()
            if key != first.event_key
        )
        assert events(cutoff) == {first.event_key: first}
        assert quota() == 2

        due()
        invoke_cli(handler(b"{}", 429, "7200"), "failed")
        circuit = row(
            "SELECT permission_version,blocked,retry_at,reason FROM ops.poll_circuits "
            "WHERE source_id='bls'"
        )
        assert circuit[0] == version and not circuit[1]
        assert circuit[2] > now() + timedelta(seconds=3600) and circuit[3] == "official_http_429"
        assert quota() == 3
        due()  # Even a due task and a new grant cannot bypass a future cooldown.
        rotated_version = grant()
        invoke_cli(forbidden, "blocked")
        assert poll_once(writer, "bls_actual", forbidden) == "blocked"
        assert quota() == 3 and events() == latest
        assert (
            row(
                "SELECT permission_version,blocked,retry_at,reason FROM ops.poll_circuits "
                "WHERE source_id='bls'"
            )
            == circuit
        )
        assert calls == [[CPI], list(BLS_IDS), [CPI]]

        # A test-owned administrator clears the fixture circuit only; an
        # independent denial installed during the next response must survive.
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute("DELETE FROM ops.poll_circuits WHERE source_id='bls'")
        changed_raw = raw.replace(b"321.50", b"322.50")

        def late_success(request):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('source:bls',0))")
                conn.execute(
                    "INSERT INTO ops.poll_circuits "
                    "SELECT source_id,permission_version,false,clock_timestamp()+interval '2 days',"
                    "'independent_fixture_denial' FROM catalog.source_registry "
                    "WHERE source_id='bls'"
                )
            return handler(changed_raw)(request)

        invoke_cli(late_success, "blocked")
        assert quota() == 4 and events() == latest
        assert row("SELECT reason FROM ops.poll_circuits WHERE source_id='bls'") == (
            "independent_fixture_denial",
        )
        assert calls == [[CPI], list(BLS_IDS), [CPI], [CPI]]

        # A later approved attempt can publish the actual correction with its
        # own response digest and grant, while the old PIT proof is immutable.
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute("DELETE FROM ops.poll_circuits WHERE source_id='bls'")
        due()
        assert invoke_cli(handler(changed_raw))["new_revisions"] == 1
        corrected = events()
        cpi = corrected[first.event_key]
        assert (cpi.actual, cpi.revision) == ("322.5", 2)
        assert cpi.response_sha256 == hashlib.sha256(changed_raw).hexdigest()
        assert cpi.capture_permission_version == rotated_version
        assert cpi.first_seen_at > first.first_seen_at
        assert events(cutoff) == {first.event_key: first}
        assert quota() == 5

        # Exhausting the public daily quota must roll back the slot update.
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute("UPDATE ops.official_api_quota SET requests_used=25 WHERE source_id='bls'")
        due()
        slot_sql = "SELECT * FROM ops.official_poll_slots WHERE task_id='bls_actual'"
        slot = row(slot_sql)
        invoke_cli(forbidden, "blocked")
        assert poll_once(writer, "bls_actual", forbidden) == "blocked"
        assert quota() == 25 and row(slot_sql) == slot and events() == corrected
        assert calls == [[CPI], list(BLS_IDS), [CPI], [CPI], [CPI]]

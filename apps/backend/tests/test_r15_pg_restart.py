"""Opt-in crash recovery of an isolated PostgreSQL 17 container over real SSE.

SIGKILL and start apply only to the fixture's original Docker SDK Container.
Testcontainers stop/start would remove/recreate data, so they are not used for
the fault. Normal context-manager disposal occurs only at the end of the test.
"""

import asyncio
import json
import os
import secrets
import socket
import time
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import BoundedSemaphore

import httpx
import psycopg
import pytest
import uvicorn
from test_r15_sse_db_recovery import DiagnosticServer
from test_r15_typed_manual import csv_text, records
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import authorized_dashboard as live
from autoaxe.adapters.manual import manual_candidates
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, review_manual, set_permission
from autoaxe.infrastructure.sessions import create_session, digest, revoke

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
PATH = "/api/v1/dashboard/authorized/"
MANUAL = "EARNINGS_CONSENSUS"
METADATA = {"schema_version": 1, "mode": "market_read"}
REVIEWER = "fixture-independent-reviewer"
EVIDENCE = "disposable crash recovery fixture"


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("AUTOAXE_R15_PG_RESTART") != "1",
    reason="explicit disposable PostgreSQL SIGKILL/restart opt-in",
)
async def test_pg17_sigkill_same_container_durable_sse_recovery(monkeypatch, caplog):
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    issuer = "https://idp.example.test/realms/fixture"
    owner = issuer + "|crash-recovery-owner"
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
    monkeypatch.setattr(live, "_connections", BoundedSemaphore(8))

    # A Docker-assigned dynamic host port may be reallocated after SIGKILL.
    # Select a free fixture port once and bind it explicitly at creation;
    # keep the application's DSNs unchanged for the entire recovery test.
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        fixture_port = reservation.getsockname()[1]
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ).with_bind_ports(5432, fixture_port) as pg:
        address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        assert address["port"] == fixture_port
        admin = psycopg.conninfo.make_conninfo(
            **address, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")
        container = pg.get_wrapped_container()
        container.reload()
        original_id = container.id
        original_started = container.attrs["State"]["StartedAt"]
        original_ports = container.attrs["NetworkSettings"]["Ports"]["5432/tcp"]
        original_mounts = container.attrs["Mounts"]

        def dsn(db, suffix):
            role = f"{db}_{suffix}"
            return psycopg.conninfo.make_conninfo(
                **address, dbname=db, user=role, password=passwords[role]
            )

        app = dsn("autoaxe_app", "runtime")
        market = dsn("autoaxe_market", "runtime")
        reader = dsn("autoaxe_market", "read")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        with psycopg.connect(admin) as conn:
            system_id, original_postmaster = conn.execute(
                "SELECT system_identifier,pg_postmaster_start_time() FROM pg_control_system()"
            ).fetchone()
            for setting in ("fsync", "synchronous_commit", "full_page_writes"):
                assert conn.execute("SELECT current_setting(%s)", (setting,)).fetchone() == ("on",)
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            for source in ("yfinance", "manual:" + MANUAL):
                set_permission(
                    conn,
                    source,
                    approved=True,
                    fetch=True,
                    storage=True,
                    redistribution=False,
                    trading=False,
                    evidence=EVIDENCE,
                )
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (owner,),
            )
        with psycopg.connect(app) as conn:
            now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            sessions = [
                create_session(conn, owner, issuer, now + timedelta(hours=1)) for _ in range(2)
            ]
            valid_sid, revoked_sid = [sid for sid, _ in sessions]
            revoke(conn, revoked_sid)
        stamp = min(now, datetime.now(UTC)) - timedelta(minutes=1)
        private_tokens = [
            pg.password,
            *passwords.values(),
            owner,
            admin,
            app,
            market,
            reader,
            *(token for session in sessions for token in session),
            *(digest(sid) for sid, _ in sessions),
        ]

        def no_private_data(value):
            if any(token in value for token in private_tokens):
                pytest.fail("private fixture data leaked", pytrace=False)

        def scalar(value):
            return Candidate("VIX", "crash-fixture-vix", value, stamp, stamp, stamp)

        def typed(eps):
            details = {**records()[MANUAL], "forecast_eps": eps}
            (candidate,) = manual_candidates(csv_text({MANUAL: details}, stamp))
            return candidate

        def append(conn, candidate, revision):
            oid, rev, inserted = ingest(conn, candidate)
            assert (rev, inserted) == (revision, True)
            assert ingest(conn, candidate) == (oid, revision, False)
            return oid

        def reviewed(conn, eps, revision):
            oid = append(conn, typed(eps), revision)
            review_manual(conn, oid, REVIEWER, "checked", EVIDENCE)
            return oid

        # The reviewed typed record and initial scalar commit precede the
        # actual outage. Keep the committed review separate from the later
        # unfinished review to verify both durability and rollback.
        with psycopg.connect(market) as conn:
            scalar1 = append(conn, scalar("21.25"), 1)
            manual1 = reviewed(conn, "1.25", 1)

        def ledger(conn):
            queries = {
                "heads": "SELECT series_id,version FROM market.series_versions ORDER BY series_id",
                "latest": "SELECT series_id,aggregate_version,observation_id::text "
                "FROM market.latest_observations ORDER BY series_id",
                "events": "SELECT series_id,revision,observation_id::text,source_event_key,"
                "payload_hash,partition_at FROM market.source_events "
                "ORDER BY series_id,revision",
                "observations": "SELECT series_id,series_version,revision,observation_id::text,"
                "value,quality,metadata,source_event_at,available_at,"
                "received_at,ingested_at FROM market.observations "
                "ORDER BY series_id,series_version",
                "reviews": "SELECT observation_id::text,reviewer,status,reason,reviewed_at,"
                "review_id::text FROM market.manual_reviews ORDER BY observation_id",
                "outbox": "SELECT aggregate_id,aggregate_version,event_type,schema_version,"
                "envelope,event_id::text,created_at FROM ops.outbox "
                "WHERE aggregate_type='market_series' ORDER BY aggregate_id,"
                "aggregate_version",
            }
            return {name: conn.execute(query).fetchall() for name, query in queries.items()}

        def audit(expected_ids, expected_values):
            with psycopg.connect(market) as conn:
                data = ledger(conn)
            expected = {
                (MANUAL, 1): manual1,
                **{("VIX", index): oid for index, oid in enumerate(expected_ids, 1)},
            }
            keys = sorted(expected)
            assert data["heads"] == [(MANUAL, 1), ("VIX", len(expected_ids))]
            assert data["latest"] == [
                (MANUAL, 1, manual1),
                ("VIX", len(expected_ids), expected_ids[-1]),
            ]
            assert [r[:3] for r in data["events"]] == [
                (sid, version, expected[sid, version]) for sid, version in keys
            ]
            assert [r[:4] for r in data["observations"]] == [
                (sid, version, version, expected[sid, version]) for sid, version in keys
            ]
            for sid, version, _, _, value, quality, metadata, *_ in data["observations"]:
                if sid == MANUAL:
                    assert value is None and quality == "manual_unverified"
                    assert metadata == typed("1.25").metadata
                else:
                    assert value == Decimal(expected_values[version - 1])
                    assert quality == "valid" and metadata == {}
            assert len(data["reviews"]) == 1
            assert data["reviews"][0][:4] == (manual1, REVIEWER, "checked", EVIDENCE)
            assert [r[:4] for r in data["outbox"]] == [
                (sid, version, "market.observation.recorded", 1) for sid, version in keys
            ]
            for sid, version, _, _, envelope, *_ in data["outbox"]:
                assert envelope["aggregate_id"] == sid and envelope["aggregate_version"] == version
                assert envelope["payload"] == {
                    "observation_id": expected[sid, version],
                    "revision": version,
                    "quality": "manual_unverified" if sid == MANUAL else "valid",
                }
            return data

        def revocation():
            with psycopg.connect(app) as conn:
                rows = conn.execute(
                    "SELECT session_hash,revoked_at FROM identity.web_sessions "
                    "WHERE session_hash=ANY(%s)",
                    ([digest(valid_sid), digest(revoked_sid)],),
                ).fetchall()
            result = dict(rows)
            assert result[digest(valid_sid)] is None
            assert result[digest(revoked_sid)] is not None
            return result[digest(revoked_sid)]

        revoked_at = revocation()

        def kill_fixture():
            container.reload()
            assert container.id == original_id and container.attrs["State"]["Running"]
            container.kill(signal="SIGKILL")
            deadline = time.monotonic() + 10
            while True:
                container.reload()
                state = container.attrs["State"]
                if not state["Running"]:
                    assert state["ExitCode"] == 137 and not state["OOMKilled"]
                    break
                assert time.monotonic() < deadline, "fixture did not stop"
                time.sleep(0.1)
            print(f"R15 PG crash container={original_id[:12]} SIGKILL exit=137", flush=True)

        def start_same_fixture():
            started = time.monotonic()
            container.start()
            container.reload()
            assert container.id == original_id == pg.get_wrapped_container().id
            assert container.attrs["State"]["Running"]
            assert container.attrs["NetworkSettings"]["Ports"]["5432/tcp"] == original_ports
            deadline = time.monotonic() + 30
            while True:
                try:
                    with psycopg.connect(admin, connect_timeout=2) as conn:
                        recovered_id, recovered_postmaster = conn.execute(
                            "SELECT system_identifier,pg_postmaster_start_time() "
                            "FROM pg_control_system()"
                        ).fetchone()
                    break
                except psycopg.OperationalError:
                    if time.monotonic() >= deadline:
                        container.reload()
                        probe = container.exec_run(
                            ["pg_isready", "-U", pg.username, "-d", "postgres"]
                        )
                        pytest.fail(
                            f"fixture SQL readiness deadline: status={container.status}, "
                            f"internal pg_isready={probe.exit_code}",
                            pytrace=False,
                        )
                    time.sleep(0.2)
            container.reload()
            assert container.id == original_id == pg.get_wrapped_container().id
            assert container.attrs["State"]["Running"]
            assert container.attrs["State"]["StartedAt"] != original_started
            assert container.attrs["NetworkSettings"]["Ports"]["5432/tcp"] == original_ports
            assert container.attrs["Mounts"] == original_mounts
            assert recovered_id == system_id and recovered_postmaster > original_postmaster
            # These direct probes establish availability of both logical DBs.
            for target in (app, reader):
                with psycopg.connect(target, connect_timeout=3) as conn:
                    assert conn.execute("SELECT 1").fetchone() == (1,)
            print(
                f"R15 PG restart container={original_id[:12]} same cluster/mounts/port "
                f"SQL ready in {time.monotonic() - started:.2f}s",
                flush=True,
            )

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        server = DiagnosticServer(
            uvicorn.Config(
                create_app(), log_level="error", lifespan="off", timeout_graceful_shutdown=2
            )
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"

        async def event(lines):
            async with asyncio.timeout(15):
                async for line in lines:
                    no_private_data(line)
                    if not line:
                        continue
                    assert line.startswith("event: ")
                    payload = await anext(lines)
                    no_private_data(payload)
                    assert payload.startswith("data: ")
                    return line[7:], json.loads(payload[6:])
            raise AssertionError("unexpected SSE EOF")

        async def open_stream(stack, client, *, reconnect=False):
            response = await stack.enter_async_context(
                client.stream(
                    "GET",
                    PATH + "stream",
                    headers={"Last-Event-ID": "obsolete-fixture-cursor"} if reconnect else {},
                )
            )
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["content-type"].startswith("text/event-stream")
            lines = response.aiter_lines()
            assert await event(lines) == ("ready", METADATA)
            return lines

        async def delta(lines, version):
            async with asyncio.timeout(15):
                while True:
                    name, payload = await event(lines)
                    if name == "market.invalidate":
                        assert payload == {
                            **METADATA,
                            "aggregate_id": "VIX",
                            "aggregate_version": version,
                            "event_type": "market.observation.recorded",
                        }
                        return
                    assert (name, payload) == ("heartbeat", METADATA)

        async def terminal(lines):
            async with asyncio.timeout(15):
                while True:
                    name, payload = await event(lines)
                    if name == "resync":
                        assert payload == {"reason": "authority_unavailable"}
                        break
                    assert (name, payload) == ("heartbeat", METADATA)
                assert [line async for line in lines] == [""]
            print("R15 PG crash terminal reason-only resync and EOF", flush=True)

        async def denied(client, status):
            reasons = {
                "snapshot": "market authority unavailable",
                "market/VIX": "read-only market authority unavailable",
                "manual/" + MANUAL: "manual reference authority unavailable",
                "stream": "market authority unavailable",
            }

            async def check(endpoint, reason):
                response = await client.get(PATH + endpoint)
                assert response.status_code == status, (endpoint, response.status_code)
                assert response.headers["cache-control"] == "no-store"
                no_private_data(response.text)
                body = response.json()
                assert set(body) == {"error"}
                detail = body["error"]
                assert detail["code"] == f"HTTP_{status}"
                assert detail["retryable"] is (status == 503)
                if status == 401:
                    reason = "session invalid or insufficient scope"
                assert detail["message"] == detail["reason"] == reason
                assert detail["request_id"] == response.headers["x-request-id"]

            await asyncio.gather(*(check(endpoint, reason) for endpoint, reason in reasons.items()))
            print(f"R15 PG crash snapshot/history/manual/stream HTTP {status}", flush=True)

        async def snapshot(client, version, values):
            response = await client.get(PATH + "snapshot")
            assert response.status_code == 200
            body = response.json()
            assert body["meta"]["versions"]["VIX"] == version
            assert body["meta"]["versions"][MANUAL] == 1
            point = next(p for p in body["data"] if p["series_id"] == "VIX")
            assert point["value"] == values[-1]
            history = await client.get(PATH + "market/VIX")
            assert history.status_code == 200
            # History exposes only the latest revision of a source event at
            # a PIT cutoff. Exact historical revisions are audited in SQL.
            rows = history.json()["data"]
            assert len(rows) == 1 and rows[0]["value"] == values[-1]
            assert rows[0]["revision"] == version
            manual = await client.get(PATH + "manual/" + MANUAL)
            assert manual.status_code == 200
            (record,) = manual.json()["data"]
            assert record["revision"] == 1 and record["details"] == records()[MANUAL]
            assert record["source_event_at"] is None
            assert record["available_at"] == record["reviewed_at"]
            print(f"R15 PG crash fresh snapshot VIX={version} manual=1", flush=True)

        def permits_available():
            permits = 0
            while live._connections.acquire(blocking=False):
                permits += 1
            for _ in range(permits):
                live._connections.release()
            return permits

        async def resources(*, database_up):
            async with asyncio.timeout(12):
                while True:
                    permits = permits_available()
                    remaining = None
                    if database_up:
                        with psycopg.connect(admin, autocommit=True) as conn:
                            remaining = conn.execute(
                                "SELECT count(*) FROM pg_stat_activity WHERE usename=ANY(%s)",
                                (
                                    [
                                        "autoaxe_market_read",
                                        "autoaxe_market_runtime",
                                        "autoaxe_app_runtime",
                                    ],
                                ),
                            ).fetchone()[0]
                    if permits == 8 and (not database_up or remaining == 0):
                        break
                    await asyncio.sleep(0.1)
            print(f"R15 PG crash permits={permits} runtime_connections={remaining}", flush=True)

        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        task.result()
                        raise AssertionError("loopback startup failed")
                    await asyncio.sleep(0.01)
            async with AsyncExitStack() as clients:
                valid, invalid = [
                    await clients.enter_async_context(
                        httpx.AsyncClient(
                            base_url=origin,
                            trust_env=False,
                            timeout=15,
                            cookies={"__Host-autoaxe-sid": sid},
                        )
                    )
                    for sid in (valid_sid, revoked_sid)
                ]
                await denied(invalid, 401)
                async with AsyncExitStack() as streams:
                    lines = await open_stream(streams, valid)
                    await snapshot(valid, 1, ["21.25"])
                    with psycopg.connect(market) as conn:
                        scalar2 = append(conn, scalar("22.25"), 2)
                    await delta(lines, 2)
                    await snapshot(valid, 2, ["21.25", "22.25"])
                    baseline = audit([scalar1, scalar2], ["21.25", "22.25"])
                    # The pending transaction includes actual repository
                    # observations, review, head and outbox mutations. Never
                    # commit it or gracefully close it before the SIGKILL.
                    pending = psycopg.connect(market)
                    try:
                        pending.execute("SET LOCAL statement_timeout='10s'")
                        pending_scalar = append(pending, scalar("99.25"), 3)
                        pending_manual = reviewed(pending, "99.25", 2)
                        staged = ledger(pending)
                        assert staged["heads"] == [(MANUAL, 2), ("VIX", 3)]
                        assert len(staged["outbox"]) == 5 and len(staged["reviews"]) == 2
                        assert audit([scalar1, scalar2], ["21.25", "22.25"]) == baseline
                        await asyncio.to_thread(kill_fixture)
                        with pytest.raises(psycopg.OperationalError):
                            pending.execute("SELECT 1")
                        for target in (app, reader):
                            with pytest.raises(psycopg.OperationalError):
                                with psycopg.connect(target, connect_timeout=3):
                                    pass
                    finally:
                        pending.close()
                    await terminal(lines)
                    await denied(valid, 503)
                    await denied(invalid, 503)
                    await resources(database_up=False)
                await asyncio.to_thread(start_same_fixture)
                assert audit([scalar1, scalar2], ["21.25", "22.25"]) == baseline
                assert revocation() == revoked_at
                print(
                    "R15 PG crash committed ledger intact; unfinished mixed transaction absent",
                    flush=True,
                )
                await denied(invalid, 401)
                async with AsyncExitStack() as streams:
                    recovered = await open_stream(streams, valid, reconnect=True)
                    await snapshot(valid, 2, ["21.25", "22.25"])
                    assert await event(recovered) == ("heartbeat", METADATA)
                    with psycopg.connect(market) as conn:
                        scalar3 = append(conn, scalar("23.25"), 3)
                    assert scalar3 != pending_scalar and manual1 != pending_manual
                    await delta(recovered, 3)
                    await snapshot(valid, 3, ["21.25", "22.25", "23.25"])
                    await denied(invalid, 401)
                final = audit([scalar1, scalar2, scalar3], ["21.25", "22.25", "23.25"])
                assert all(
                    pending_oid not in repr(final)
                    for pending_oid in (pending_scalar, pending_manual)
                )
                assert revocation() == revoked_at
            await resources(database_up=True)
            no_private_data(caplog.text)
            assert "dashboard authority failure stage=identity code=" in caplog.text
            assert "dashboard SSE resync reason=authority_unavailable status=503" in caplog.text
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(task, timeout=5)
            finally:
                sock.close()

"""Disposable Linux strict SSE drain/lifespan probe, not a clock or performance test.

No provider I/O, published ports, Docker socket in worker, or operating credentials.
Uses pinned local images and the same verified locked wheel as the Linux pool harness.
Default clients cooperate with drain. --idle-peer keeps the live HTTP response
contexts open until the server has finished, without reading during shutdown.
Neither mode claims a write-blocked socket or packet-level partition test.
"""

import asyncio
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore

from r15_linux_pool_benchmark import IMAGE, PG, ROOT, WHEEL, docker, emit, verified_wheel

OPT_IN = "AUTOAXE_R15_LINUX_SSE_SHUTDOWN"
PATH = "/api/v1/dashboard/authorized/"
ROLES = ["autoaxe_market_read", "autoaxe_market_runtime", "autoaxe_app_runtime"]


def host(*, idle_peer=False):
    assert not sys.flags.optimize
    for image in (IMAGE, PG):
        docker("image", "inspect", image, "--format", "{{.Id}} {{.Os}} {{.Architecture}}")
    emit("R15_SHUTDOWN_WHEEL", verified_wheel())
    tag = "r15-sse-shutdown-" + secrets.token_hex(6)
    net, pg, runner = (tag + suffix for suffix in ("-net", "-pg", "-runner"))
    env = {**os.environ, "POSTGRES_PASSWORD": secrets.token_urlsafe(32)}
    docker("network", "create", "--internal", net)
    try:
        assert (
            docker(
                "network",
                "inspect",
                net,
                "--format",
                "{{.Internal}}",
                capture_output=True,
                text=True,
            ).stdout.strip()
            == "true"
        )
        docker(
            "run",
            "-d",
            "--pull",
            "never",
            "--name",
            pg,
            "--network",
            net,
            "--network-alias",
            "fixture-pg",
            "-e",
            "POSTGRES_PASSWORD",
            "-e",
            "POSTGRES_USER=fixture_admin",
            "-e",
            "POSTGRES_DB=postgres",
            PG,
            env=env,
        )
        deadline = time.monotonic() + 45
        while subprocess.run(
            ["docker", "exec", pg, "pg_isready", "-h", "127.0.0.1", "-U", "fixture_admin"],
            capture_output=True,
            timeout=5,
        ).returncode:
            assert time.monotonic() < deadline, "fixture PG startup deadline"
            time.sleep(0.3)
        assert docker("port", pg, capture_output=True, text=True).stdout.strip() == ""
        docker(
            "run",
            "--rm",
            "--pull",
            "never",
            "--name",
            runner,
            "--network",
            net,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--mount",
            f"type=bind,source={ROOT},target=/fixture/backend,readonly",
            "-e",
            f"PYTHONPATH=/fixture/backend/src:/fixture/backend/{WHEEL.as_posix()}",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "-e",
            "POSTGRES_PASSWORD",
            "-e",
            OPT_IN + "=1",
            "--entrypoint",
            "/app/.venv/bin/python",
            IMAGE,
            "/fixture/backend/tests/r15_linux_sse_shutdown.py",
            "--worker",
            *(["--idle-peer"] if idle_peer else []),
            env=env,
            timeout=180,
        )
    finally:
        # Unique test-owned names only; do not touch unrelated containers or networks.
        subprocess.run(["docker", "rm", "-fv", runner], capture_output=True, timeout=30)
        subprocess.run(["docker", "rm", "-fv", pg], capture_output=True, timeout=30)
        docker("network", "rm", net)
    emit("R15_SHUTDOWN_HOST", {"fixture_removed": True, "formal_acceptance": False})


async def worker(*, idle_peer=False):
    import httpx
    import psycopg
    import psycopg_pool
    import uvicorn
    from r15_shutdown_probe import DiagnosticServer

    import autoaxe
    from autoaxe.adapters import authorized_dashboard as live
    from autoaxe.domain.market import Candidate
    from autoaxe.entrypoints.api import create_app
    from autoaxe.entrypoints.api_server import DashboardDrainServer
    from autoaxe.infrastructure.db_bootstrap import provision
    from autoaxe.infrastructure.market_store import ingest, set_permission
    from autoaxe.infrastructure.sessions import create_session

    assert sys.platform.startswith("linux") and not sys.flags.optimize
    assert not Path("/var/run/docker.sock").exists()
    assert Path(autoaxe.__file__).resolve().is_relative_to(ROOT / "src")
    assert psycopg_pool.__version__ == verified_wheel()["version"]
    assert str(ROOT / WHEEL) in psycopg_pool.__file__
    password = os.environ.pop("POSTGRES_PASSWORD")
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            del os.environ[key]
    os.environ.update(AUTOAXE_DISPOSABLE_DB="true", PGCONNECT_TIMEOUT="5")
    address = dict(host="fixture-pg", port=5432)
    admin = psycopg.conninfo.make_conninfo(
        **address, dbname="postgres", user="fixture_admin", password=password
    )
    passwords = provision(admin, ROOT / "alembic.ini")

    def dsn(db, suffix):
        role = db + "_" + suffix
        return psycopg.conninfo.make_conninfo(
            **address, dbname=db, user=role, password=passwords[role]
        )

    app, market, reader = (
        dsn("autoaxe_app", "runtime"),
        dsn("autoaxe_market", "runtime"),
        dsn("autoaxe_market", "read"),
    )
    issuer = "https://idp.example.test/realms/fixture"
    owner = issuer + "|shutdown-fixture-owner"
    os.environ.update(
        AUTOAXE_APP_RUNTIME_DSN=app,
        AUTOAXE_MARKET_READ_DSN=reader,
        AUTOAXE_OWNER_SUBJECT_REF=owner,
    )
    with psycopg.connect(admin, dbname="autoaxe_market") as conn:
        set_permission(
            conn,
            "yfinance",
            approved=True,
            fetch=True,
            storage=True,
            trading=False,
            redistribution=False,
            evidence="synthetic shutdown fixture",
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
            create_session(conn, owner, issuer, now + timedelta(hours=1))[0] for _ in range(9)
        ]

    def append(version):
        with psycopg.connect(market) as conn:
            stamp = min(datetime.now(UTC), conn.execute("SELECT clock_timestamp()").fetchone()[0])
            stamp -= timedelta(seconds=1)
            assert ingest(
                conn,
                Candidate("VIX", f"shutdown-{version}", str(20 + version), stamp, stamp, stamp),
            )[2]

    def resources():
        permits = 0
        while live._connections.acquire(blocking=False):
            permits += 1
        for _ in range(permits):
            live._connections.release()
        with psycopg.connect(admin, autocommit=True) as conn:
            db = conn.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE usename=ANY(%s)", (ROLES,)
            ).fetchone()[0]
        return permits, db

    async def next_event(lines):
        import json

        async with asyncio.timeout(12):
            async for line in lines:
                if not line:
                    continue
                assert line.startswith("event: ")
                payload = await anext(lines)
                assert payload.startswith("data: ")
                return line[7:], json.loads(payload[6:])
        raise AssertionError("unexpected SSE EOF")

    append(1)
    for index, pooled in enumerate((False, True), 2):
        # Only this disposable process sees the pool setting. Production remains Direct.
        os.environ["AUTOAXE_BFF_POOL_ENABLED"] = str(pooled).lower()
        live._connections = BoundedSemaphore(8)
        api = create_app()
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"

        class DrainDiagnosticServer(DashboardDrainServer, DiagnosticServer):
            entry_counts = None
            entry_streams = None

            async def shutdown(self, sockets=None):
                self.entry_counts = self.shutdown_counts()
                # Uvicorn also tracks completed REST connections kept alive by
                # httpx. Count active dashboard response cycles separately;
                # requiring exactly eight total sockets would conflate them.
                self.entry_streams = sum(
                    cycle is not None
                    and cycle.scope["path"] == PATH + "stream"
                    and cycle.response_started
                    and not cycle.response_complete
                    for connection in self.server_state.connections
                    for cycle in [getattr(connection, "cycle", None)]
                )
                emit(
                    "R15_LINUX_SSE_DRAIN_ENTRY",
                    {"counts": self.entry_counts, "active_streams": self.entry_streams},
                )
                await super().shutdown(sockets)

        server = DrainDiagnosticServer(
            uvicorn.Config(api, log_level="error", lifespan="on", timeout_graceful_shutdown=5),
            app=api,
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        pool = None
        drains = 0
        eof_clients = 0
        checked = False
        try:
            async with asyncio.timeout(15):
                while not server.started:
                    if task.done():
                        task.result()
                        raise AssertionError("fixture server startup failed")
                    await asyncio.sleep(0.01)
            pool = api.state.bff_pool
            assert (pool is not None) is pooled
            async with AsyncExitStack() as clients:
                http = [
                    await clients.enter_async_context(
                        httpx.AsyncClient(
                            base_url=origin,
                            trust_env=False,
                            timeout=12,
                            cookies={"__Host-autoaxe-sid": sid},
                        )
                    )
                    for sid in sessions
                ]
                async with AsyncExitStack() as streams:
                    lines = []
                    for client in http[:8]:
                        response = await streams.enter_async_context(
                            client.stream("GET", PATH + "stream")
                        )
                        assert response.status_code == 200
                        iterator = response.aiter_lines()
                        assert (await next_event(iterator))[0] == "ready"
                        lines.append(iterator)
                    assert (await http[8].get(PATH + "stream")).status_code == 503
                    await asyncio.to_thread(append, index)

                    async def consume(iterator, expected):
                        async with asyncio.timeout(15):
                            while True:
                                name, data = await next_event(iterator)
                                if name == "market.invalidate":
                                    assert data["aggregate_id"] == "VIX"
                                    assert data["aggregate_version"] == expected
                                    return
                                assert name == "heartbeat"

                    async def read(client):
                        response = await client.get(PATH + "snapshot")
                        assert response.status_code == 200
                        return response.json()["meta"]["versions"]["VIX"]

                    await asyncio.gather(*(consume(iterator, index) for iterator in lines))
                    assert await asyncio.gather(*(read(c) for c in http[:8])) == [index] * 8
                    assert resources()[0] == 0
                    # Begin actual shutdown with all eight streams active. In the
                    # idle-peer case do not close/read any of them to assist drain.
                    server.should_exit = True
                    async with asyncio.timeout(3):
                        while server.entry_counts is None:
                            if task.done():
                                raise AssertionError("server exited before drain")
                            await asyncio.sleep(0.01)
                    assert server.entry_streams == 8
                    assert server.entry_counts[0] >= 8 and server.entry_counts[1] == 8
                    assert server.dashboard_drain.is_set()
                    drains = len(lines)
                    if idle_peer:
                        await asyncio.wait_for(asyncio.shield(task), timeout=15)
                        checked = True
                        server.shutdown_evidence(task, strict=True)

                        async def finish(iterator):
                            # The client only reads again after strict server exit.
                            async with asyncio.timeout(3):
                                async for _ in iterator:
                                    pass

                        await asyncio.gather(*(finish(iterator) for iterator in lines))
                        eof_clients = len(lines)
                # Clients close all streaming response contexts and then HTTP clients.
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(task, timeout=15)
            finally:
                sock.close()
                if not checked:
                    server.shutdown_evidence(task, strict=True)
        assert api.state.bff_pool is None
        if pool is not None:
            assert all(p.closed for p in pool._pools.values())
        async with asyncio.timeout(10):
            while resources() != (8, 0):
                await asyncio.sleep(0.1)
        emit(
            "R15_LINUX_SSE_DRAIN",
            {
                "mode": "pool_fixture" if pooled else "direct",
                "peer_mode": "idle_open" if idle_peer else "cooperating",
                "streams_drained": drains,
                "clients_observed_eof": eof_clients,
                "concurrent_rest": 8,
                "version": index,
                "returned_permits": 8,
                "runtime_sessions": 0,
                "lifespan_closed": True,
                "formal_acceptance": False,
            },
        )


if __name__ == "__main__":
    if os.getenv(OPT_IN) != "1" or sys.flags.optimize:
        raise SystemExit("explicit disposable opt-in and assertions required")
    if sys.argv[1:] in (["--worker"], ["--worker", "--idle-peer"]):
        asyncio.run(worker(idle_peer="--idle-peer" in sys.argv))
    elif sys.argv[1:] in ([], ["--idle-peer"]):
        host(idle_peer="--idle-peer" in sys.argv)
    else:
        raise SystemExit("unexpected arguments")

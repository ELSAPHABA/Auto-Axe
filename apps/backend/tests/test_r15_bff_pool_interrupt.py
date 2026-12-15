"""No-DB fault injection of the actual BFF guard, lease and reset control flow.

The scripted connection models transaction status and session contamination;
it does not simulate a network or claim a real PostgreSQL cancellation. The
return boundary invokes psycopg_pool's installed transaction-state reset logic
without creating a pool worker or opening a socket.
"""

import asyncio
import os
from datetime import UTC, datetime
from threading import Event, get_ident
from types import SimpleNamespace

import httpx
import psycopg
import pytest
import uvicorn
from psycopg.pq import TransactionStatus
from psycopg_pool import ConnectionPool
from uvicorn.protocols.http.h11_impl import H11Protocol
from uvicorn.server import ServerState

from autoaxe.adapters import authorized_dashboard, authorized_market_api
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure import bff_pool

DSN = "dbname=autoaxe_app user=autoaxe_app_runtime"
PRINCIPAL = ("autoaxe_app", "autoaxe_app_runtime")


class Interrupted(BaseException):
    """Deterministic non-Exception interruption, without signaling pytest."""


class ScriptedConnection:
    def __init__(self, principal=PRINCIPAL):
        self.principal = principal
        self.pgconn = SimpleNamespace(transaction_status=TransactionStatus.IDLE)
        self.closed = False
        self._autocommit = False
        self.session_dirty = False
        self.local_timeout = False
        self.actions = []
        self.faults = {}

    def action(self, name):
        self.actions.append(name)
        if name in self.faults:
            raise self.faults.pop(name)

    @property
    def autocommit(self):
        return self._autocommit

    @autocommit.setter
    def autocommit(self, value):
        if not value:
            self.action("restore_autocommit")
        self._autocommit = value

    def execute(self, query):
        if query.startswith("SET LOCAL statement_timeout"):
            self.pgconn.transaction_status = TransactionStatus.INTRANS
            self.local_timeout = True
            self.action("guard_statement_timeout")
        elif query.startswith("SET LOCAL lock_timeout"):
            self.action("guard_lock_timeout")
        elif "pg_catalog.has_database_privilege" in query:
            self.action("guard_select")
        elif query.startswith("SET statement_timeout"):
            assert self.autocommit
            assert self.pgconn.transaction_status == TransactionStatus.IDLE
            self.session_dirty = True
            self.action("reset_timeout")
        elif query == "DISCARD ALL":
            assert self.autocommit
            assert self.pgconn.transaction_status == TransactionStatus.IDLE
            self.action("discard_all")
            self.session_dirty = False
        else:
            raise AssertionError("unexpected SQL in fault model")
        return SimpleNamespace(
            fetchone=lambda: (*self.principal, self.principal[1], True, True, True, True)
        )

    def commit(self):
        # Model an ambiguous acknowledgement: server may already have committed.
        self.pgconn.transaction_status = TransactionStatus.IDLE
        self.action("commit")

    def rollback(self):
        self.action("rollback")
        self.local_timeout = False
        self.pgconn.transaction_status = TransactionStatus.IDLE

    def close(self):
        self.actions.append("close")
        self.closed = True
        self.pgconn.transaction_status = TransactionStatus.UNKNOWN


class ReturnBoundary:
    """Only a test double for getconn/putconn, not an actual open library pool."""

    _reset = None

    def __init__(self, conn):
        self.conn = conn
        self.gets = 0
        self.returns = []
        self.post_return_status = None

    def getconn(self, *, timeout):
        assert timeout == 1
        self.gets += 1
        return self.conn

    def putconn(self, conn):
        assert conn is self.conn
        self.returns.append(
            (conn.closed, conn.pgconn.transaction_status, conn.session_dirty, conn.autocommit)
        )
        # Exact installed library reset path: rolls back INTRANS/INERROR;
        # IDLE alone passes; UNKNOWN returns. No worker is created.
        ConnectionPool._reset_connection(self, conn)
        self.post_return_status = conn.pgconn.transaction_status

    def _close_connection(self, conn):
        conn.close()


@pytest.fixture
def loan(monkeypatch):
    conn = ScriptedConnection()
    boundary = ReturnBoundary(conn)
    pool = object.__new__(bff_pool.BffPool)
    pool._dsns = {"identity": DSN}
    pool._principals = {"identity": PRINCIPAL}
    pool._pools = {"identity": boundary}
    pool._timeout = 1

    def forbid_direct(*args, **kwargs):
        pytest.fail("unexpected direct connection fallback", pytrace=False)

    monkeypatch.setattr(psycopg, "connect", forbid_direct)
    return pool, conn, boundary


def assert_discarded_once(conn, boundary):
    assert boundary.gets == 1
    assert len(boundary.returns) == 1
    # Require explicit closure BEFORE the return boundary; the library's
    # implicit rollback is not equivalent to our full session reset.
    assert boundary.returns[0][0], (
        f"returned open: {boundary.returns[0]}; "
        f"library post-return={boundary.post_return_status}; actions={conn.actions}"
    )
    assert conn.closed


@pytest.mark.parametrize("phase", ["guard_lock_timeout", "guard_select"])
def test_guard_interruption_discards_without_yield(loan, phase):
    pool, conn, boundary = loan
    interruption = Interrupted("guard interrupted")
    conn.faults[phase] = interruption
    with pytest.raises(Interrupted) as caught:
        with pool.lease("identity", DSN):
            pytest.fail("interrupted guard yielded authority")
    assert caught.value is interruption
    assert_discarded_once(conn, boundary)


def test_guard_ordinary_failure_is_sanitized_and_discarded(loan):
    pool, conn, boundary = loan
    conn.faults["guard_select"] = psycopg.OperationalError("synthetic sensitive guard detail")
    with pytest.raises(
        psycopg.OperationalError, match="BFF pool principal authority unavailable"
    ) as caught:
        with pool.lease("identity", DSN):
            pytest.fail("failed guard yielded authority")
    assert "synthetic sensitive guard detail" not in str(caught.value)
    assert_discarded_once(conn, boundary)


@pytest.mark.parametrize("phase", ["reset_timeout", "discard_all", "restore_autocommit"])
def test_reset_interruption_discards_incompletely_reset_connection(loan, phase):
    pool, conn, boundary = loan
    interruption = Interrupted("reset interrupted")
    with pytest.raises(Interrupted) as caught:
        with pool.lease("identity", DSN):
            conn.session_dirty = True
            conn.faults[phase] = interruption
    assert caught.value is interruption
    assert conn.actions.count("commit") == 1
    assert_discarded_once(conn, boundary)


@pytest.mark.parametrize("primary", [Interrupted("request cancelled"), PermissionError("denied")])
def test_reset_failure_preserves_primary_exception_and_discards(loan, primary):
    pool, conn, boundary = loan
    with pytest.raises(type(primary)) as caught:
        with pool.lease("identity", DSN):
            conn.pgconn.transaction_status = TransactionStatus.INTRANS
            conn.session_dirty = True
            conn.faults["discard_all"] = psycopg.OperationalError("reset failed")
            raise primary
    assert caught.value is primary
    assert_discarded_once(conn, boundary)


def test_cleanup_interruption_preserves_primary_cancellation(loan):
    pool, conn, boundary = loan
    primary = Interrupted("request cancelled")
    with pytest.raises(Interrupted) as caught:
        with pool.lease("identity", DSN):
            conn.pgconn.transaction_status = TransactionStatus.INTRANS
            conn.session_dirty = True
            conn.faults["rollback"] = Interrupted("rollback interrupted")
            raise primary
    assert caught.value is primary
    assert_discarded_once(conn, boundary)
    assert "discard_all" not in conn.actions


def test_reset_interruption_preserves_primary_exception(loan):
    pool, conn, boundary = loan
    primary = PermissionError("denied")
    with pytest.raises(PermissionError) as caught:
        with pool.lease("identity", DSN):
            conn.pgconn.transaction_status = TransactionStatus.INTRANS
            conn.faults["discard_all"] = Interrupted("reset interrupted")
            raise primary
    assert caught.value is primary
    assert_discarded_once(conn, boundary)


def test_ordinary_reset_failure_is_operational_error_and_discards(loan):
    pool, conn, boundary = loan
    with pytest.raises(psycopg.OperationalError, match="BFF pool reset failed"):
        with pool.lease("identity", DSN):
            conn.session_dirty = True
            conn.faults["discard_all"] = psycopg.OperationalError("reset failed")
    assert conn.actions.count("commit") == 1
    assert_discarded_once(conn, boundary)


@pytest.mark.asyncio
async def test_ordinary_reset_failure_maps_to_http503(loan, monkeypatch):
    pool, conn, boundary = loan
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_BFF_POOL_ENABLED", "true")
    monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", DSN)
    monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", "dbname=autoaxe_market user=autoaxe_market_read")
    app = create_app()
    # Intentionally inject the scripted lease boundary into the actual route.
    # It fails during identity reset, before any market access is possible.
    app.state.bff_pool = pool
    monkeypatch.setattr(authorized_dashboard, "authorize", lambda *args, **kwargs: object())
    conn.faults["discard_all"] = psycopg.OperationalError("synthetic reset failed")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test.invalid", trust_env=False
    ) as client:
        response = await client.get("/api/v1/dashboard/authorized/snapshot")
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["error"]["code"] == "HTTP_503"
    assert "synthetic reset failed" not in response.text
    assert_discarded_once(conn, boundary)


@pytest.mark.parametrize(
    "error",
    [
        psycopg.OperationalError("commit acknowledgement unavailable"),
        Interrupted("commit interrupted"),
    ],
)
def test_ambiguous_commit_is_not_retried(loan, error):
    pool, conn, boundary = loan
    bodies = []
    with pytest.raises(type(error)) as caught:
        with pool.lease("identity", DSN):
            bodies.append(1)
            conn.pgconn.transaction_status = TransactionStatus.INTRANS
            conn.faults["commit"] = error
    assert caught.value is error
    assert bodies == [1]
    assert conn.actions.count("commit") == 1
    assert conn.actions.count("rollback") == 1  # Only the successful guard rollback.
    assert "discard_all" not in conn.actions
    assert_discarded_once(conn, boundary)


def test_ordinary_rollback_failure_discards_and_preserves_primary(loan):
    pool, conn, boundary = loan
    primary = PermissionError("denied")
    with pytest.raises(PermissionError) as caught:
        with pool.lease("identity", DSN):
            conn.pgconn.transaction_status = TransactionStatus.INTRANS
            conn.faults["rollback"] = psycopg.OperationalError("rollback failed")
            raise primary
    assert caught.value is primary
    assert_discarded_once(conn, boundary)
    assert "discard_all" not in conn.actions


def test_successful_rollback_and_reset_preserve_primary_and_reuse(loan):
    pool, conn, boundary = loan
    primary = PermissionError("denied")
    with pytest.raises(PermissionError) as caught:
        with pool.lease("identity", DSN):
            conn.pgconn.transaction_status = TransactionStatus.INTRANS
            conn.session_dirty = True
            raise primary
    assert caught.value is primary
    assert boundary.gets == len(boundary.returns) == 1
    assert boundary.returns == [(False, TransactionStatus.IDLE, False, False)]
    assert conn.actions.count("rollback") == 2
    assert conn.actions.count("discard_all") == 1


class OwnedBoundary(ReturnBoundary):
    """Assert exact checkout ownership and clean return in the worker thread."""

    owner = None

    def getconn(self, *, timeout):
        assert self.owner is None
        self.owner = get_ident()
        return super().getconn(timeout=timeout)

    def putconn(self, conn):
        assert self.owner == get_ident()
        super().putconn(conn)
        self.owner = None


class EmptyMarketConnection(ScriptedConnection):
    """Script only the DB-facing operations needed for empty authorized reads."""

    on_snapshot = None

    def execute(self, query):
        if query == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY":
            self.pgconn.transaction_status = TransactionStatus.INTRANS
            self.action("read_only")
            return None
        if query == "SELECT transaction_timestamp()":
            self.action("clock")
            return SimpleNamespace(fetchone=lambda: (datetime(2026, 12, 1, tzinfo=UTC),))
        if query == "SELECT current_database(), current_user":
            return SimpleNamespace(fetchone=lambda: self.principal)
        return super().execute(query)

    def cursor(self, *, row_factory):
        assert self.on_snapshot is not None
        self.on_snapshot()
        return self.EmptySnapshotCursor()

    class EmptySnapshotCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def execute(self, query, params):
            assert any(
                table in query
                for table in (
                    "catalog.series",
                    "market.source_selections",
                    "catalog.source_registry",
                )
            )
            return SimpleNamespace(fetchall=lambda: [], fetchone=lambda: None)


class MemoryTransport(asyncio.Transport):
    """In-process transport for the installed Uvicorn h11 protocol; no socket."""

    def __init__(self):
        self.writes = []
        self.closed = False

    def get_extra_info(self, name, default=None):
        return default

    def write(self, data):
        assert not self.closed, "protocol wrote to a closed transport"
        self.writes.append(data)

    def close(self):
        self.closed = True

    def is_closing(self):
        return self.closed

    def pause_reading(self):
        pass

    def resume_reading(self):
        pass


class ReceiveProbe:
    """Observe actual ASGI receives without inventing or replacing messages."""

    def __init__(self, receive):
        self.receive = receive
        self.active = 0
        self.calls = 0
        self.disconnects = 0

    async def __call__(self):
        self.active += 1
        self.calls += 1
        try:
            assert self.active == 1, "concurrent ASGI receive consumers"
            message = await self.receive()
            self.disconnects += int(message["type"] == "http.disconnect")
            return message
        finally:
            self.active -= 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "route,phase,outcome,extra_headers,body",
    [
        ("history", "identity", "success", b"", b""),
        ("history", "identity", "identity_denied", b"", b""),
        ("history", "market", "success", b"", b""),
        ("history", "market", "database_error", b"", b""),
        ("history", "identity", "success", b"Content-Length: 1\r\n", b"x"),
        ("history", "identity", "success", b"Transfer-Encoding: chunked\r\n", b"0\r\n\r\n"),
        ("history", "identity", "success", b"Expect: 100-continue\r\n", b""),
        ("snapshot", "identity", "success", b"", b""),
        ("snapshot", "identity", "identity_denied", b"", b""),
        ("snapshot", "market", "success", b"", b""),
        ("snapshot", "market", "database_error", b"", b""),
        ("snapshot", "identity", "success", b"Content-Length: 1\r\n", b"x"),
        ("snapshot", "identity", "success", b"Transfer-Encoding: chunked\r\n", b"0\r\n\r\n"),
        ("snapshot", "identity", "success", b"Expect: 100-continue\r\n", b""),
    ],
)
async def test_rest_disconnect_does_not_abandon_owner(
    loan, monkeypatch, caplog, route, phase, outcome, extra_headers, body
):
    # Actual FastAPI route, BaseHTTPMiddleware, Uvicorn h11 state machine and
    # BffPool.lease/guard/reset; only the DB and transport are scripted. A
    # disconnect is NOT a SQL cancellation or a whole-request deadline.
    pool, identity, _ = loan
    identity_boundary = OwnedBoundary(identity)
    market_principal = ("autoaxe_market", "autoaxe_market_read")
    market_dsn = "dbname=autoaxe_market user=autoaxe_market_read"
    market = EmptyMarketConnection(market_principal)
    market_boundary = OwnedBoundary(market)
    pool._dsns["market_read"] = market_dsn
    pool._principals["market_read"] = market_principal
    pool._pools = {"identity": identity_boundary, "market_read": market_boundary}
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_BFF_POOL_ENABLED", "true")
    monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", DSN)
    monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", market_dsn)
    app = create_app()
    app.state.bff_pool = pool

    loop = asyncio.get_running_loop()
    auth_entered, market_entered = asyncio.Event(), asyncio.Event()
    auth_release, market_release = Event(), Event()
    auth_calls, market_calls = [], []

    def authorize(conn, sid, *, required_scope, touch=True):
        assert conn is identity and required_scope == "indicators:read" and touch
        assert identity_boundary.owner == get_ident()
        auth_calls.append(sid)
        if sid == "disconnected":
            loop.call_soon_threadsafe(auth_entered.set)
            assert auth_release.wait(5), "test did not release identity gate"
            if outcome == "identity_denied":
                raise PermissionError("synthetic denied identity")
        elif sid not in {"fresh", "db-error"}:
            raise PermissionError("synthetic denied identity")
        return SimpleNamespace(
            subject_ref="fixture-subject", session_hash="fixture-session", auth_version=1
        )

    def market_work():
        assert market_boundary.owner == get_ident()
        assert identity_boundary.owner is None, "both role loans held at once"
        market_calls.append(auth_calls[-1])
        if auth_calls[-1] == "disconnected":
            loop.call_soon_threadsafe(market_entered.set)
            assert market_release.wait(5), "test did not release market gate"
            if outcome == "database_error":
                raise psycopg.OperationalError("synthetic transport fault")
        if auth_calls[-1] == "db-error":
            raise psycopg.OperationalError("synthetic transport fault")

    def observations(conn, **kwargs):
        assert conn is market and kwargs["series_id"] == "BITCOIN_COINBASE_USD"
        market_work()
        return []

    monkeypatch.setattr(authorized_market_api, "authorize", authorize)
    monkeypatch.setattr(authorized_dashboard, "authorize", authorize)
    monkeypatch.setattr(authorized_market_api, "authorized_observations", observations)
    market.on_snapshot = market_work
    state = ServerState()
    probes = []

    async def tracked_app(scope, receive, send):
        probe = ReceiveProbe(receive)
        probes.append(probe)
        await app(scope, probe, send)

    config = uvicorn.Config(tracked_app, http="h11", lifespan="off", log_config=None)
    path = (
        "/api/v1/dashboard/authorized/market/BITCOIN_COINBASE_USD"
        if route == "history"
        else "/api/v1/dashboard/authorized/snapshot"
    )

    def request(sid, headers=b"", payload=b""):
        protocol = H11Protocol(config, state, {})
        transport = MemoryTransport()
        protocol.connection_made(transport)
        existing = state.tasks.copy()
        protocol.data_received(
            f"GET {path} HTTP/1.1\r\n".encode()
            + b"Host: test.invalid\r\nConnection: close\r\n"
            + f"Cookie: __Host-autoaxe-sid={sid}\r\n".encode()
            + headers
            + b"\r\n"
            + payload
        )
        (task,) = state.tasks - existing
        return protocol, transport, task

    monitored = not extra_headers
    skip_market = monitored and phase == "identity"
    protocol, transport, task = request("disconnected", extra_headers, body)
    try:
        await asyncio.wait_for(auth_entered.wait(), 5)
        assert identity_boundary.gets == 1 and not identity_boundary.returns
        assert market_boundary.gets == 0
        assert not transport.writes and not task.done()
        if not monitored:
            assert probes[0].calls == 0, "excluded route/header started a receive watcher"
        if phase == "market":
            auth_release.set()
            await asyncio.wait_for(market_entered.wait(), 5)
            assert identity_boundary.owner is None and market_boundary.owner is not None
        protocol.connection_lost(None)
        assert protocol.cycle.disconnected and transport.closed
        assert not state.connections and task in state.tasks
        assert (identity_boundary if phase == "identity" else market_boundary).owner is not None
        if monitored:
            event = protocol.scope["state"].get("bff_rest_disconnected")
            assert isinstance(event, Event), "bodyless REST route has no disconnect watcher"
            assert await asyncio.to_thread(event.wait, 5), "disconnect was not observed"
            assert probes[0].disconnects == 1 and probes[0].active == 0
        else:
            assert probes[0].calls == 0
        auth_release.set()
        expected_market = int(outcome != "identity_denied" and not skip_market)
        if expected_market:
            await asyncio.wait_for(market_entered.wait(), 5)
            assert identity_boundary.returns == [(False, TransactionStatus.IDLE, False, False)]
            assert identity_boundary.owner is None
            assert market_boundary.gets == 1 and not market_boundary.returns
            assert market_boundary.owner is not None and not task.done()
            assert not transport.writes
        market_release.set()
        await asyncio.wait_for(asyncio.shield(task), 5)
        assert not protocol.cycle.response_started and not transport.writes
        assert not state.tasks
        assert market_boundary.gets == len(market_boundary.returns) == expected_market
        assert identity_boundary.gets == len(identity_boundary.returns) == 1
        assert identity_boundary.owner is None and market_boundary.owner is None
        assert identity.actions.count("commit") == int(outcome != "identity_denied")
        assert market.actions.count("commit") == int(expected_market and outcome == "success")
        assert identity.actions.count("discard_all") == 1
        assert market.actions.count("discard_all") == expected_market
        assert (
            market_boundary.returns
            == [(False, TransactionStatus.IDLE, False, False)] * expected_market
        )

        # Fresh authorized reads, denial and sanitized DB failure retain the
        # normal HTTP contract. The watcher must end before the response send.
        fresh, fresh_transport, fresh_task = request("fresh")
        await asyncio.wait_for(asyncio.shield(fresh_task), 5)
        response = b"".join(fresh_transport.writes)
        assert fresh.cycle.response_complete and b"HTTP/1.1 200 OK" in response
        assert b"cache-control: no-store" in response.lower()
        fresh.connection_lost(None)
        denied, denied_transport, denied_task = request("denied")
        await asyncio.wait_for(asyncio.shield(denied_task), 5)
        assert denied.cycle.response_complete
        assert b"HTTP/1.1 401 Unauthorized" in b"".join(denied_transport.writes)
        denied.connection_lost(None)
        failed, failed_transport, failed_task = request("db-error")
        await asyncio.wait_for(asyncio.shield(failed_task), 5)
        response = b"".join(failed_transport.writes)
        assert failed.cycle.response_complete and b"HTTP/1.1 503" in response
        assert b"HTTP_503" in response and b"synthetic transport fault" not in response
        failed.connection_lost(None)
        assert auth_calls == ["disconnected", "fresh", "denied", "db-error"]
        assert market_calls == (["disconnected"] if expected_market else []) + ["fresh", "db-error"]
        assert identity_boundary.gets == len(identity_boundary.returns) == 4
        assert market_boundary.gets == len(market_boundary.returns) == expected_market + 2
        assert all(
            returned == (False, TransactionStatus.IDLE, False, False)
            for returned in identity_boundary.returns + market_boundary.returns
        )
        assert not state.connections and not state.tasks
        assert len(probes) == 4 and all(probe.active == 0 for probe in probes)
        assert "Exception in ASGI application" not in caplog.text
    finally:
        auth_release.set()
        market_release.set()
        for connected in list(state.connections):
            connected.connection_lost(None)
        if state.tasks:
            await asyncio.wait_for(asyncio.gather(*state.tasks), 5)

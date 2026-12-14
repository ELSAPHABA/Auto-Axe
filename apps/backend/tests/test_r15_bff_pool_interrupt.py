"""No-DB fault injection of the actual BFF guard, lease and reset control flow.

The scripted connection models transaction status and session contamination;
it does not simulate a network or claim a real PostgreSQL cancellation. The
return boundary invokes psycopg_pool's installed transaction-state reset logic
without creating a pool worker or opening a socket.
"""

import os
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from psycopg.pq import TransactionStatus
from psycopg_pool import ConnectionPool

from autoaxe.adapters import authorized_dashboard
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure import bff_pool

DSN = "dbname=autoaxe_app user=autoaxe_app_runtime"
PRINCIPAL = ("autoaxe_app", "autoaxe_app_runtime")


class Interrupted(BaseException):
    """Deterministic non-Exception interruption, without signaling pytest."""


class ScriptedConnection:
    def __init__(self):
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
        return SimpleNamespace(fetchone=lambda: (*PRINCIPAL, PRINCIPAL[1], True, True, True, True))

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

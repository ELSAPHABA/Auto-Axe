"""Optional, app-lifespan-owned pools for authorized snapshot, SSE and history.

A checkout revalidates the current database principal and CONNECT privilege.
This is not fresh authentication: password/HBA/certificate rotation must fence
traffic and close/terminate old sessions. No direct-connect fallback.
"""

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal, Self, TypeVar

import psycopg
from psycopg.abc import PQGen
from psycopg.conninfo import conninfo_to_dict
from psycopg.errors import _WaitTimeout
from psycopg.rows import tuple_row
from psycopg_pool import ConnectionPool
from starlette.exceptions import HTTPException
from starlette.requests import Request

from autoaxe.infrastructure.config import Settings
from autoaxe.infrastructure.market_store import MARKET_DBS

Role = Literal["identity", "market_read"]
logger = logging.getLogger(__name__)
RV = TypeVar("RV")
# Per driver wait, not a whole-request or checkout deadline. Leave margin
# above the existing longest 5s SQL statement timeout. Locked psycopg 3.3.9
# supplies wait(timeout=...) for established connections on both platforms.
IO_WAIT_SECONDS = 6.0


class _PoolConnection(psycopg.Connection[tuple[Any, ...]]):
    """Do not pass libpq error text to the pool's background connection logger."""

    @classmethod
    def connect(cls, conninfo: str = "", **kwargs: Any) -> Self:
        try:
            return super().connect(conninfo, **kwargs)
        except Exception:
            raise psycopg.OperationalError("BFF pool connection unavailable") from None

    def wait(self, gen: PQGen[RV], interval: float = 0.1, timeout: float | None = None) -> RV:
        # Run in the caller's owning thread, under the driver's normal lock.
        # Do not abandon an executing thread or race a cross-thread close.
        limit = IO_WAIT_SECONDS if timeout is None else min(timeout, IO_WAIT_SECONDS)
        try:
            return super().wait(gen, interval=interval, timeout=limit)
        except _WaitTimeout:
            # The protocol/transaction (including COMMIT) may be indeterminate.
            # Never cancel-and-reuse, drain, retry, or reset this connection.
            self.close()
            try:
                gen.close()
            except Exception:
                logger.warning("BFF pool timed-out generator cleanup failed")
            raise psycopg.OperationalError("BFF pool I/O deadline exceeded") from None


def _principal(role: Role, dsn: str) -> tuple[str, str]:
    # Explicit principal fields are required in pooled mode; no implicit
    # service/environment role discovery. Keep DSNs out of errors.
    try:
        params = conninfo_to_dict(dsn)
        db, user = params["dbname"], params["user"]
    except (KeyError, ValueError, psycopg.Error):
        raise RuntimeError("BFF pool requires explicit database and user") from None
    if not isinstance(db, str) or not isinstance(user, str):
        raise RuntimeError("BFF pool requires explicit database and user")
    if role == "identity":
        allowed = db == "autoaxe_app" and user == "autoaxe_app_runtime"
    else:
        allowed = db in MARKET_DBS and user == f"{db}_read"
    if not allowed:
        raise RuntimeError("BFF pool principal not permitted")
    return db, user


def _guard(conn: _PoolConnection, principal: tuple[str, str]) -> None:
    db, user = principal
    # Separate, ended transaction before the caller starts its own RR/read-only
    # transaction. Server clock is authoritative for role expiration.
    try:
        conn.execute("SET LOCAL statement_timeout = '1s'")
        conn.execute("SET LOCAL lock_timeout = '1s'")
        row = conn.execute(
            """SELECT pg_catalog.current_database(), session_user, current_user,
                      pg_catalog.has_database_privilege(session_user,
                          pg_catalog.current_database(), 'CONNECT'),
                      r.rolcanlogin,
                      (r.rolvaliduntil IS NULL OR r.rolvaliduntil > pg_catalog.clock_timestamp()),
                      d.datallowconn
               FROM pg_catalog.pg_roles r
               JOIN pg_catalog.pg_database d ON d.datname = pg_catalog.current_database()
               WHERE r.rolname = session_user"""
        ).fetchone()
        if row != (db, user, user, True, True, True, True):
            raise psycopg.OperationalError("BFF pool principal authority denied")
        conn.rollback()
    except BaseException as exc:
        conn.close()
        if isinstance(exc, Exception):
            raise psycopg.OperationalError("BFF pool principal authority unavailable") from None
        raise


def _reset(conn: _PoolConnection) -> None:
    """Synchronous full server session reset before returning a reusable loan."""
    # Caller has committed or rolled back. DISCARD ALL must run outside a
    # transaction; psycopg automatic preparation is disabled for these pools.
    conn.autocommit = True
    conn.execute("SET statement_timeout = '1s'")
    conn.execute("DISCARD ALL")
    conn.autocommit = False
    conn.isolation_level = None
    conn.read_only = None
    conn.deferrable = None
    conn.row_factory = tuple_row
    conn.prepare_threshold = None


class BffPool:
    """Separate bounded pools; no connection is held across an SSE yield/sleep."""

    def __init__(self, settings: Settings, identity_dsn: str, market_dsn: str) -> None:
        self._dsns: dict[Role, str] = {
            "identity": identity_dsn,
            "market_read": market_dsn,
        }
        self._principals = {role: _principal(role, dsn) for role, dsn in self._dsns.items()}
        self._timeout = settings.bff_pool_acquire_timeout
        self._pools: dict[Role, ConnectionPool[_PoolConnection]] = {
            role: ConnectionPool(
                dsn,
                connection_class=_PoolConnection,
                kwargs={"connect_timeout": 3, "prepare_threshold": None},
                name=f"bff-{role}",
                close_returns=False,
                min_size=settings.bff_pool_min_size,
                max_size=settings.bff_pool_max_size,
                max_waiting=settings.bff_pool_max_waiting,
                timeout=self._timeout,
                max_lifetime=300,
                max_idle=60,
                reconnect_timeout=10,
                num_workers=1,
                open=False,
            )
            for role, dsn in self._dsns.items()
        }

    @classmethod
    def from_environment(cls, settings: Settings) -> Self:
        identity = os.environ.get("AUTOAXE_APP_RUNTIME_DSN")
        market = os.environ.get("AUTOAXE_MARKET_READ_DSN")
        if not identity or not market:
            raise RuntimeError("BFF pool authorities not configured")
        return cls(settings, identity, market)

    def open(self) -> None:
        try:
            for role, pool in self._pools.items():
                pool.open(wait=True, timeout=5)
                # Validate the configured role before publishing resources.
                with self.lease(role, self._dsns[role]):
                    pass
        except Exception:
            self.close()
            raise RuntimeError("BFF pool startup failed") from None

    def close(self) -> None:
        for pool in self._pools.values():
            pool.close(timeout=5)

    @contextmanager
    def lease(self, role: Role, dsn: str) -> Iterator[_PoolConnection]:
        if dsn != self._dsns[role]:
            raise psycopg.OperationalError("BFF pool authority configuration changed")
        pool = self._pools[role]
        # PoolTimeout, PoolClosed and TooManyRequests are OperationalError
        # subclasses. No retry or direct fallback at this request boundary.
        conn = pool.getconn(timeout=self._timeout)
        try:
            _guard(conn, self._principals[role])
            try:
                yield conn
            except BaseException:
                # Keep the original request exception, even if cleanup itself
                # fails or is interrupted. A failed rollback cannot be reset.
                try:
                    if not conn.closed:
                        conn.rollback()
                        if not conn.closed:
                            _reset(conn)
                except BaseException:
                    conn.close()
                    logger.warning("BFF pool error-path cleanup failed; connection discarded")
                raise
            else:
                try:
                    conn.commit()
                except BaseException:
                    # A lost commit acknowledgement may mean the transaction
                    # committed. Discard; neither retry nor attempt a reset.
                    conn.close()
                    raise
                if not conn.closed:
                    try:
                        _reset(conn)
                    except BaseException as exc:
                        conn.close()
                        if isinstance(exc, Exception):
                            raise psycopg.OperationalError("BFF pool reset failed") from None
                        raise
        finally:
            # Even a closed/rejected connection must be returned to the
            # owning pool so it can account for/discard/replace the slot.
            pool.putconn(conn)


def request_pool(request: Request) -> BffPool | None:
    app = request.scope.get("app")
    if app is None or not getattr(app.state, "bff_pool_enabled", False):
        return None
    pool: BffPool | None = getattr(app.state, "bff_pool", None)
    if pool is None:
        raise HTTPException(503, "BFF pool not started")
    return pool

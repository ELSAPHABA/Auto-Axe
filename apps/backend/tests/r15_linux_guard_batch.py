"""Disposable PG17 proof of fixed simple-query guard batching, NOT runtime opt-in.

Candidate changes exactly the two fixed SET LOCAL calls. The catalog query,
separate rollback, error disposal and production BffPool lease are retained.
"""

import asyncio
import inspect
import os
import sys
import time
from pathlib import Path
from threading import Event

from r15_linux_pool_benchmark import ROOT, WHEEL, emit, verified_wheel
from r15_linux_pool_blackhole import BlackholeLink
from r15_linux_wait_cost import compare, host

OPT_IN = "AUTOAXE_R15_GUARD_BATCH"
FIRST = "SET LOCAL statement_timeout = '1s'"
SECOND = "SET LOCAL lock_timeout = '1s'"
BATCH = FIRST + "; " + SECOND
ROLES = {
    "identity": ("autoaxe_app", "autoaxe_app_runtime"),
    "market_read": ("autoaxe_market", "autoaxe_market_read"),
}


def candidate_guard(conn, principal):
    import psycopg

    db, user = principal
    try:
        conn.execute(BATCH, prepare=False, binary=False)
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


async def worker():
    import psycopg
    import psycopg_pool
    from psycopg.pq import TransactionStatus

    import autoaxe
    from autoaxe.infrastructure import bff_pool as bp
    from autoaxe.infrastructure.config import Settings
    from autoaxe.infrastructure.db_bootstrap import provision

    assert sys.platform.startswith("linux") and not Path("/var/run/docker.sock").exists()
    assert Path(autoaxe.__file__).resolve().is_relative_to(ROOT / "src")
    assert psycopg.__version__ == "3.3.9" and bp.IO_WAIT_SECONDS == 6
    assert psycopg_pool.__version__ == verified_wheel()["version"]
    assert str(ROOT / WHEEL) in psycopg_pool.__file__
    assert psycopg.pq.__impl__ == "binary"
    original_guard = bp._guard
    # Verify the copied candidate catalog query exactly matches runtime.
    assert [
        c
        for c in original_guard.__code__.co_consts
        if isinstance(c, str) and "pg_catalog.has_database_privilege" in c
    ] == [
        c
        for c in candidate_guard.__code__.co_consts
        if isinstance(c, str) and "pg_catalog.has_database_privilege" in c
    ]
    assert "conn.execute(\"SET LOCAL statement_timeout = '1s'\")" in inspect.getsource(
        original_guard
    )
    password = os.environ.pop("POSTGRES_PASSWORD")
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            del os.environ[key]
    os.environ.update(
        AUTOAXE_DISPOSABLE_DB="true",
        PGCONNECT_TIMEOUT="5",
        AUTOAXE_BFF_POOL_ENABLED="true",
        AUTOAXE_BFF_POOL_MIN_SIZE="1",
        AUTOAXE_BFF_POOL_MAX_SIZE="1",
        AUTOAXE_BFF_POOL_MAX_WAITING="1",
        AUTOAXE_BFF_POOL_ACQUIRE_TIMEOUT="2",
    )
    admin = psycopg.conninfo.make_conninfo(
        host="fixture-pg", port=5432, dbname="postgres", user="fixture_admin", password=password
    )
    passwords = provision(admin, ROOT / "alembic.ini")
    dsns = {
        role: psycopg.conninfo.make_conninfo(
            host="fixture-pg", port=5432, dbname=db, user=user, password=passwords[user]
        )
        for role, (db, user) in ROLES.items()
    }
    cases = []

    def record(case, **detail):
        cases.append(case)
        emit("R15_BATCH_CASE", {"case": case, **detail})

    def settings(conn):
        return conn.execute(
            "SELECT current_setting('statement_timeout'), current_setting('lock_timeout')"
        ).fetchone()

    def set_limits(conn, variant):
        if variant == "B":
            cursor = conn.execute(BATCH, prepare=False, binary=False)
            assert cursor.statusmessage == "SET" and cursor.nextset() is True
            assert cursor.statusmessage == "SET" and cursor.nextset() is None
        else:
            conn.execute(FIRST)
            conn.execute(SECOND)

    # Actual PG settings and implicit BEGIN; separate rollback and normal
    # caller's RR read-only transaction, including original session defaults.
    for role, dsn in dsns.items():
        with bp._PoolConnection.connect(dsn, prepare_threshold=None, connect_timeout=3) as conn:
            conn.execute("SET statement_timeout='4s'")
            conn.execute("SET lock_timeout='3s'")
            conn.commit()
            defaults = settings(conn)
            assert defaults == ("4s", "3s")
            conn.rollback()
            for variant in ("A", "B"):
                set_limits(conn, variant)
                assert conn.info.transaction_status == TransactionStatus.INTRANS
                assert settings(conn) == ("1s", "1s")
                conn.rollback()
                assert conn.info.transaction_status == TransactionStatus.IDLE
                assert settings(conn) == defaults
                conn.rollback()
                (original_guard if variant == "A" else candidate_guard)(conn, ROLES[role])
                assert conn.info.transaction_status == TransactionStatus.IDLE
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                assert conn.execute(
                    "SELECT current_setting('transaction_isolation'), "
                    "current_setting('transaction_read_only')"
                ).fetchone() == ("repeatable read", "on")
                assert settings(conn) == defaults
                conn.rollback()
            record(
                "settings_and_rr_" + role,
                both_set_results=True,
                rollback_restores=True,
                guard_idle=True,
            )

            # First and second command failures must propagate, not be hidden
            # by a successful first result. No invalid SQL enters runtime.
            for _position, query in (
                (1, "SET LOCAL statement_timeout='invalid'; " + SECOND),
                (2, FIRST + "; SET LOCAL lock_timeout='invalid'"),
            ):
                try:
                    conn.execute(query, prepare=False, binary=False)
                except psycopg.errors.InvalidParameterValue as exc:
                    assert exc.sqlstate == "22023"
                else:
                    raise AssertionError("batch hid server error")
                assert conn.info.transaction_status == TransactionStatus.INERROR
                conn.rollback()
                assert settings(conn) == defaults
                conn.rollback()
            record("first_second_error_" + role, sqlstate="22023", rollback_restores=True)

            set_limits(conn, "B")
            # The server's statement timeout is per statement in a simple
            # Query message, not the combined duration. Both must finish.
            started = time.monotonic()
            cursor = conn.execute(
                "SELECT pg_sleep(0.6); SELECT pg_sleep(0.6)", prepare=False, binary=False
            )
            assert cursor.fetchone() is not None and cursor.nextset() is True
            assert cursor.fetchone() is not None and cursor.nextset() is None
            elapsed = time.monotonic() - started
            assert 1.1 <= elapsed < 3
            conn.rollback()
            record("per_statement_timeout_" + role, seconds=elapsed, both_completed=True)

            # Actual server timeout, not a client simulation.
            for variant in ("A", "B"):
                set_limits(conn, variant)
                started = time.monotonic()
                try:
                    conn.execute("SELECT pg_sleep(2)")
                except psycopg.errors.QueryCanceled as exc:
                    assert exc.sqlstate == "57014"
                else:
                    raise AssertionError("statement timeout ineffective")
                elapsed = time.monotonic() - started
                assert (
                    0.8 <= elapsed <= 2.5
                    and conn.info.transaction_status == TransactionStatus.INERROR
                )
                conn.rollback()
                record(
                    "statement_timeout_" + role + "_" + variant, seconds=elapsed, sqlstate="57014"
                )

    # Actual held catalog lock under both configurations. Lock timeout should
    # fire before statement timeout; use a longer statement timeout ONLY in
    # this separate diagnostic to distinguish SQLSTATE 55P03 from 57014.
    with psycopg.connect(admin, dbname="autoaxe_market") as lock_owner:
        lock_owner.execute("CREATE SCHEMA r15_batch_fixture")
        lock_owner.execute("CREATE TABLE r15_batch_fixture.lock_probe(id int)")
        lock_owner.execute("GRANT USAGE ON SCHEMA r15_batch_fixture TO autoaxe_market_read")
        lock_owner.execute("GRANT SELECT ON r15_batch_fixture.lock_probe TO autoaxe_market_read")
        lock_owner.commit()
        lock_owner.execute("LOCK TABLE r15_batch_fixture.lock_probe IN ACCESS EXCLUSIVE MODE")
        with bp._PoolConnection.connect(dsns["market_read"], prepare_threshold=None) as conn:
            for variant in ("A", "B"):
                set_limits(conn, variant)
                conn.execute("SET LOCAL statement_timeout='3s'")
                began = time.monotonic()
                try:
                    conn.execute("SELECT * FROM r15_batch_fixture.lock_probe")
                except psycopg.errors.LockNotAvailable as exc:
                    assert exc.sqlstate == "55P03"
                else:
                    raise AssertionError("lock timeout ineffective")
                elapsed = time.monotonic() - began
                assert 0.8 <= elapsed <= 2.5
                conn.rollback()
                record("lock_timeout_" + variant, seconds=elapsed, sqlstate="55P03")
        lock_owner.rollback()

    # Warm interleaved full guard cost on the same role and physical backend.
    for role, dsn in dsns.items():
        with bp._PoolConnection.connect(dsn, prepare_threshold=None, connect_timeout=3) as conn:
            pid = conn.info.backend_pid
            for _ in range(30):
                candidate_guard(conn, ROLES[role])
                original_guard(conn, ROLES[role])
            waits = 0
            original_wait = conn.wait

            def counted(*args, original_wait=original_wait, **kwargs):
                nonlocal waits
                waits += 1
                return original_wait(*args, **kwargs)

            conn.wait = counted
            counts = []
            for variant, guard in (("A", original_guard), ("B", candidate_guard)):
                waits = 0
                guard(conn, ROLES[role])
                record("wait_count_" + role + "_" + variant, waits=waits)
                counts.append(waits)
            # The implicit BEGIN may share the first driver generator wait.
            # Require a reduction of exactly one actual wait, not packet counts.
            assert counts[0] == counts[1] + 1
            conn.wait = original_wait
            compare(
                "guard_" + role,
                lambda _: None,
                lambda variant, conn=conn, role=role: (
                    original_guard if variant == "A" else candidate_guard
                )(conn, ROLES[role]),
                150,
            )
            assert (
                conn.info.backend_pid == pid
                and conn.info.transaction_status == TransactionStatus.IDLE
            )

    # Actual production lease/return with the test-only candidate. A bad
    # guard must never yield, and the failed connection must be discarded.
    relay = BlackholeLink()
    identity = psycopg.conninfo.make_conninfo(
        dsns["identity"], host="127.0.0.1", port=await relay.start()
    )
    pool = bp.BffPool(Settings(), identity, dsns["market_read"])
    pending = []
    release = Event()

    def pids(role):
        with psycopg.connect(admin) as conn:
            return {
                r[0]
                for r in conn.execute(
                    "SELECT pid FROM pg_stat_activity WHERE usename=%s", (ROLES[role][1],)
                ).fetchall()
            }

    async def wait_until(predicate, timeout=8):
        async with asyncio.timeout(timeout):
            while not predicate():
                await asyncio.sleep(0.05)

    def borrow(role):
        dsn = identity if role == "identity" else dsns[role]
        with pool.lease(role, dsn) as conn:
            assert conn.info.transaction_status == TransactionStatus.IDLE
            assert conn.execute("SELECT 1").fetchone() == (1,)
            return conn.info.backend_pid

    def denied(role):
        try:
            borrow(role)
        except psycopg.OperationalError as exc:
            assert str(exc) == "BFF pool principal authority unavailable"
            return
        raise AssertionError("invalid guard yielded")

    bp._guard = candidate_guard
    try:
        await asyncio.to_thread(pool.open)
        # Actual second-command error through the candidate's error handler
        # and production lease. The literal is deliberately corrupted only
        # on this single disposable loan, never in the candidate itself.
        old = await asyncio.to_thread(borrow, "identity")
        failed = {}

        def invalid_second_guard(conn, principal):
            execute = conn.execute
            failed["conn"] = conn
            failed["pid"] = conn.info.backend_pid

            def invalid_second(query, *args, **kwargs):
                if query == BATCH:
                    assert kwargs == {"prepare": False, "binary": False}
                    try:
                        execute(FIRST + "; SET LOCAL lock_timeout='invalid'", *args, **kwargs)
                    except psycopg.errors.InvalidParameterValue as exc:
                        failed["sqlstate"] = exc.sqlstate
                        failed["inerror"] = (
                            conn.info.transaction_status == TransactionStatus.INERROR
                        )
                        raise
                    raise AssertionError("invalid second command unexpectedly succeeded")
                return execute(query, *args, **kwargs)

            conn.execute = invalid_second
            try:
                candidate_guard(conn, principal)
            finally:
                conn.execute = execute

        bp._guard = invalid_second_guard
        await asyncio.to_thread(denied, "identity")
        assert failed["pid"] == old and failed["conn"].closed
        assert failed["sqlstate"] == "22023" and failed["inerror"]
        bp._guard = candidate_guard
        await wait_until(lambda: old not in pids("identity"))
        assert await asyncio.to_thread(borrow, "identity") != old
        record("second_error_lease", sqlstate="22023", discarded=True, new_pid=True, no_yield=True)

        for role, (db, user) in ROLES.items():
            old = await asyncio.to_thread(borrow, role)
            # Use exact fixture principals only; actual CONNECT privilege
            # denial on existing authenticated session, no new auth claim.
            from psycopg import sql

            with psycopg.connect(admin, autocommit=True) as c:
                c.execute(
                    sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(
                        sql.Identifier(db), sql.Identifier(user)
                    )
                )
            try:
                await asyncio.to_thread(denied, role)
                await wait_until(lambda role=role, old=old: old not in pids(role))
            finally:
                with psycopg.connect(admin, autocommit=True) as c:
                    c.execute(
                        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                            sql.Identifier(db), sql.Identifier(user)
                        )
                    )
            await asyncio.to_thread(pool._pools[role].wait, 10)
            assert await asyncio.to_thread(borrow, role) != old
            record("connect_revocation_" + role, discarded=True, new_pid=True, no_yield=True)

        # Fault precisely at the batch (not the implicit BEGIN): explicit
        # BEGIN is complete before the relay drops the batch response.
        ready = Event()
        detail = {}

        def injected_guard(conn, principal):
            if principal != ROLES["identity"]:
                return candidate_guard(conn, principal)
            detail["pid"] = conn.info.backend_pid
            conn.execute("SELECT 1")
            assert conn.info.transaction_status == TransactionStatus.INTRANS
            ready.set()
            assert release.wait(10)
            return candidate_guard(conn, principal)

        bp._guard = injected_guard
        task = asyncio.create_task(asyncio.to_thread(denied, "identity"))
        pending.append(task)
        await wait_until(ready.is_set)
        before = await relay.call(relay.blackhole("response"))
        began = time.monotonic()
        release.set()
        await asyncio.wait_for(asyncio.shield(task), 9)
        elapsed = time.monotonic() - began
        assert 5.5 <= elapsed <= 8
        old = detail["pid"]
        async with asyncio.timeout(4):
            while True:
                after = await relay.call(relay.stats())
                if not after["fault_flows"] and old not in pids("identity"):
                    break
                await asyncio.sleep(0.05)
        assert after["dropped"]["down"] > 0 and after["closed"] > before["closed"]
        await relay.call(relay.restore())
        bp._guard = candidate_guard
        assert await asyncio.to_thread(borrow, "identity") != old
        record(
            "batch_response_blackhole",
            seconds=elapsed,
            discarded=True,
            new_pid=True,
            no_yield=True,
            explicit_rescue=False,
            dropped=after["dropped"],
        )
    finally:
        release.set()
        await relay.call(relay.rescue())
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), 12)
        bp._guard = original_guard
        try:
            await asyncio.to_thread(pool.close)
            await wait_until(lambda: not pids("identity") and not pids("market_read"))
        finally:
            await relay.close()
    emit(
        "R15_BATCH_RESULT",
        {
            "passed": True,
            "cases": len(cases),
            "db_sessions": 0,
            "relay_tasks": len(relay.tasks),
            "runtime_modified": False,
        },
    )


if __name__ == "__main__":
    if os.getenv(OPT_IN) != "1":
        raise SystemExit("explicit disposable fixture opt-in required")
    if sys.argv[1:] == ["--worker"]:
        asyncio.run(worker())
    elif not sys.argv[1:]:
        host(guard_batch=True)
    else:
        raise SystemExit("unexpected arguments")

"""Unit contract of the pinned psycopg wait boundary (no real clock changes)."""

import socket
import time
from threading import get_ident

import psycopg
import pytest
from psycopg.errors import _WaitTimeout
from psycopg.generators import WAIT_R
from psycopg.waiting import wait

from autoaxe.infrastructure.bff_pool import IO_WAIT_SECONDS, _PoolConnection


def generator():
    yield 1


@pytest.mark.parametrize(
    "requested,expected", [(None, IO_WAIT_SECONDS), (0, 0), (1, 1), (30, IO_WAIT_SECONDS)]
)
def test_wait_cap_and_shorter_caller_deadline(monkeypatch, requested, expected):
    conn = object.__new__(_PoolConnection)
    gen = generator()

    def wait(self, value, interval, timeout):
        assert self is conn and value is gen and interval == 0.2 and timeout == expected
        return "result"

    monkeypatch.setattr(psycopg.Connection, "wait", wait)
    assert conn.wait(gen, interval=0.2, timeout=requested) == "result"


def test_timeout_closes_on_owning_thread_before_error(monkeypatch):
    conn = object.__new__(_PoolConnection)
    actions = []
    owner = get_ident()

    def operation():
        try:
            yield 1
        finally:
            actions.append("generator_closed")

    gen = operation()
    next(gen)

    def timeout(*args, **kwargs):
        actions.append("wait")
        raise _WaitTimeout("private diagnostic")

    def close(self):
        assert self is conn and get_ident() == owner
        actions.append("physical_close")

    monkeypatch.setattr(psycopg.Connection, "wait", timeout)
    monkeypatch.setattr(_PoolConnection, "close", close)
    with pytest.raises(
        psycopg.OperationalError, match="^BFF pool I/O deadline exceeded$"
    ) as caught:
        conn.wait(gen)
    assert caught.value.__suppress_context__
    assert actions == ["wait", "physical_close", "generator_closed"]


def test_timeout_generator_cleanup_does_not_replace_deadline(monkeypatch):
    conn = object.__new__(_PoolConnection)

    def operation():
        try:
            yield 1
        finally:
            raise ValueError("private cleanup diagnostic")

    gen = operation()
    next(gen)

    def timeout(*args, **kwargs):
        raise _WaitTimeout("private diagnostic")

    monkeypatch.setattr(psycopg.Connection, "wait", timeout)
    monkeypatch.setattr(_PoolConnection, "close", lambda self: None)
    with pytest.raises(psycopg.OperationalError, match="^BFF pool I/O deadline exceeded$"):
        conn.wait(gen)


def test_ordinary_server_cancel_remains_original(monkeypatch):
    conn = object.__new__(_PoolConnection)
    primary = psycopg.errors.QueryCanceled("server statement timeout")

    def fail(*args, **kwargs):
        raise primary

    def close(self):
        pytest.fail("ordinary server cancellation is not a driver wait timeout")

    monkeypatch.setattr(psycopg.Connection, "wait", fail)
    monkeypatch.setattr(_PoolConnection, "close", close)
    with pytest.raises(psycopg.errors.QueryCanceled) as caught:
        conn.wait(generator())
    assert caught.value is primary


def test_installed_driver_wait_times_out_on_unresponsive_local_socket():
    # No external endpoint or DB. Exercise the installed C/select wait path
    # itself, not a mock of its timeout exception.
    left, right = socket.socketpair()
    try:

        def no_reply():
            while True:
                yield WAIT_R

        gen = no_reply()
        began = time.monotonic()
        try:
            with pytest.raises(_WaitTimeout):
                wait(gen, left.fileno(), interval=0.02, timeout=0.1)
            assert 0.07 <= time.monotonic() - began < 2
        finally:
            gen.close()
    finally:
        left.close()
        right.close()

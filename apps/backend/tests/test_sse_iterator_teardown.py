"""Ensure suspended SSE generators close before their admission is released."""

import asyncio
import gc
import weakref
from datetime import UTC, datetime
from threading import BoundedSemaphore
from types import SimpleNamespace

import pytest
from starlette.requests import ClientDisconnect

from autoaxe.adapters import authorized_dashboard as live


@pytest.mark.asyncio
async def test_market_stream_snapshot_retention_is_bounded(monkeypatch):
    """Isolate snapshot ownership from socket, DB and test-log retention."""
    refs = []

    def state(version):
        current = live.SnapshotState(
            live.AuthorizedSnapshot(
                data=[],
                meta=live.SnapshotMeta(
                    request_id="synthetic",
                    as_of=datetime(2026, 11, 27, tzinfo=UTC),
                    versions={"VIX": version},
                ),
            ),
            ("fixture-session-hash", 1, True),
            {"VIX": 1},
            (("VIX", version),) if version else None,
        )
        refs.append(weakref.ref(current))
        return current

    class Request:
        state = SimpleNamespace(request_id="synthetic")

        async def is_disconnected(self):
            return False

    async def read(_fn, _sid, _rid, *, touch, previous):
        assert not touch
        return state(previous.snapshot.meta.versions["VIX"] + 1)

    monkeypatch.setattr(live, "run_in_threadpool", read)
    monkeypatch.setattr(live, "POLL_SECONDS", 0)
    admission = BoundedSemaphore(1)
    assert admission.acquire(blocking=False)
    monkeypatch.setattr(live, "_connections", admission)
    iterator = live.market_stream(Request(), "fixture", state(0))
    response = live.CapacityResponse(iterator, media_type="text/event-stream")
    heartbeats = 0
    max_live = 0

    async def receive():
        pytest.fail("ASGI 2.4 should not listen for disconnect")

    async def send(message):
        nonlocal heartbeats, max_live
        if message["type"] != "http.response.body":
            return
        if message["body"].startswith(b"event: heartbeat\n"):
            heartbeats += 1
            # The generator may retain its initial and current snapshot but
            # must not accumulate all prior per-poll snapshots.
            gc.collect()
            max_live = max(max_live, sum(ref() is not None for ref in refs))
            if heartbeats == 32:
                raise BrokenPipeError("fixture")

    try:
        with pytest.raises(ClientDisconnect):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        assert heartbeats == 32 and len(refs) == 33
        assert max_live <= 2
        gc.collect()
        assert all(ref() is None for ref in refs)
        assert admission.acquire(blocking=False)
        admission.release()
    finally:
        await iterator.aclose()


@pytest.mark.asyncio
async def test_send_failure_finalizes_suspended_generator(monkeypatch):
    admission = BoundedSemaphore(1)
    assert admission.acquire(blocking=False)
    monkeypatch.setattr(live, "_connections", admission)
    closed = asyncio.Event()

    async def chunks():
        try:
            yield "event: ready\n\n"
            pytest.fail("disconnected stream advanced")
        finally:
            closed.set()

    iterator = chunks()
    response = live.CapacityResponse(iterator, media_type="text/event-stream")

    async def receive():
        pytest.fail("ASGI 2.4 should not listen for disconnect")

    async def send(message):
        if message["type"] == "http.response.body":
            raise BrokenPipeError("fixture")

    try:
        with pytest.raises(ClientDisconnect):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        assert closed.is_set(), "suspended iterator not closed before admission returned"
        assert admission.acquire(blocking=False)
        admission.release()
    finally:
        await iterator.aclose()


@pytest.mark.asyncio
async def test_disconnect_cancellation_finalizes_suspended_generator(monkeypatch):
    admission = BoundedSemaphore(1)
    assert admission.acquire(blocking=False)
    monkeypatch.setattr(live, "_connections", admission)
    closed = asyncio.Event()
    started = asyncio.Event()

    async def chunks():
        try:
            yield "event: ready\n\n"
            pytest.fail("disconnected stream advanced")
        finally:
            closed.set()

    iterator = chunks()
    response = live.CapacityResponse(iterator, media_type="text/event-stream")

    async def receive():
        await started.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body":
            started.set()
            await asyncio.Future()

    try:
        async with asyncio.timeout(3):
            await response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)
        assert closed.is_set()
        assert admission.acquire(blocking=False)
        admission.release()
    finally:
        await iterator.aclose()

"""Ensure suspended SSE generators close before their admission is released."""

import asyncio
from threading import BoundedSemaphore

import pytest
from starlette.requests import ClientDisconnect

from autoaxe.adapters import authorized_dashboard as live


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

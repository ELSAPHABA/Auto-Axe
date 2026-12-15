"""Deterministic admission and in-flight dashboard drain races (no DB/network)."""

import asyncio
from datetime import UTC, datetime
from threading import BoundedSemaphore
from types import SimpleNamespace

import pytest
import uvicorn
from fastapi import HTTPException, Request

from autoaxe.adapters import authorized_dashboard as live
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.api_server import DashboardDrainServer


def state(version=0, replay=None):
    return live.SnapshotState(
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
        replay,
    )


class StreamRequest:
    state = SimpleNamespace(request_id="synthetic")

    async def is_disconnected(self):
        return False


@pytest.mark.asyncio
async def test_server_sets_its_own_fence_before_uvicorn_wait(monkeypatch):
    app, other = create_app(), create_app()
    server = DashboardDrainServer(uvicorn.Config(app), app=app)
    second = DashboardDrainServer(uvicorn.Config(other), app=other)
    seen = []

    async def shutdown(self, sockets):
        seen.append((self, sockets))
        assert app.state.dashboard_drain.is_set()
        assert not other.state.dashboard_drain.is_set()

    monkeypatch.setattr(uvicorn.Server, "shutdown", shutdown)
    await server.shutdown()
    assert seen == [(server, None)]
    assert not second.dashboard_drain.is_set()
    with pytest.raises(ValueError, match="served app"):
        DashboardDrainServer(uvicorn.Config(app), app=other)


@pytest.mark.asyncio
@pytest.mark.parametrize("already_draining", [True, False])
async def test_admission_rechecks_after_initial_read_and_releases(monkeypatch, already_draining):
    app = create_app()
    server = DashboardDrainServer(uvicorn.Config(app), app=app)
    drain = server.dashboard_drain
    if already_draining:
        drain.set()
    request = Request({"type": "http", "app": app, "state": {"request_id": "synthetic"}})
    permits = BoundedSemaphore(1)
    monkeypatch.setattr(live, "_connections", permits)
    reads = []

    async def read(*args, **kwargs):
        reads.append(1)
        assert kwargs["touch"] is True
        drain.set()
        return state()

    monkeypatch.setattr(live, "run_in_threadpool", read)
    with pytest.raises(HTTPException) as error:
        await live.stream(request, "fixture")
    assert error.value.status_code == 503
    assert reads == ([] if already_draining else [1])
    assert permits.acquire(blocking=False)
    permits.release()


@pytest.mark.asyncio
async def test_idle_poll_wait_wakes_without_another_authority_read(monkeypatch):
    drain = asyncio.Event()
    monkeypatch.setattr(live, "POLL_SECONDS", 60)

    async def read(*args, **kwargs):
        pytest.fail("new read started after drain")

    monkeypatch.setattr(live, "run_in_threadpool", read)
    generator = live.market_stream(StreamRequest(), "fixture", state(), drain=drain)
    assert (await anext(generator)).startswith("event: ready")
    pending = asyncio.create_task(anext(generator))
    await asyncio.sleep(0)
    drain.set()
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(pending, timeout=2)


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_read", [False, True])
async def test_drain_during_authority_read_never_yields_late_result(monkeypatch, fail_read):
    drain, started, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(live, "POLL_SECONDS", 0)

    async def read(*args, **kwargs):
        started.set()
        await release.wait()
        if fail_read:
            raise HTTPException(503, "authority unavailable")
        return state(1, (("VIX", 1),))

    monkeypatch.setattr(live, "run_in_threadpool", read)
    generator = live.market_stream(StreamRequest(), "fixture", state(), drain=drain)
    assert (await anext(generator)).startswith("event: ready")
    pending = asyncio.create_task(anext(generator))
    async with asyncio.timeout(2):
        await started.wait()
        drain.set()
        assert not pending.done(), "in-flight authority was abandoned"
        release.set()
        with pytest.raises(StopAsyncIteration):
            await pending


@pytest.mark.asyncio
async def test_drain_drops_remaining_invalidation_batch(monkeypatch):
    drain = asyncio.Event()
    monkeypatch.setattr(live, "POLL_SECONDS", 0)

    async def read(*args, **kwargs):
        return state(2, (("VIX", 1), ("VIX", 2)))

    monkeypatch.setattr(live, "run_in_threadpool", read)
    generator = live.market_stream(StreamRequest(), "fixture", state(), drain=drain)
    assert (await anext(generator)).startswith("event: ready")
    assert '"aggregate_version":1' in await anext(generator)
    drain.set()
    with pytest.raises(StopAsyncIteration):
        await anext(generator)

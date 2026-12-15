"""Exercise actual Uvicorn shutdown with controlled waiters, not native socket reproduction."""

import asyncio
import json
from types import SimpleNamespace

import pytest
import uvicorn
from r15_shutdown_probe import DiagnosticServer


class Listener:
    def __init__(self, *, stalled=False):
        self.stalled = stalled
        self.closed = False
        self._active_count = int(stalled)

    def close(self):
        self.closed = True

    def is_serving(self):
        return not self.closed

    async def wait_closed(self):
        assert self.closed
        if self.stalled:
            await asyncio.Event().wait()


@pytest.mark.asyncio
@pytest.mark.parametrize("stalled", [False, True])
async def test_uvicorn_zero_task_timeout_is_not_clean_shutdown(stalled, capsys):
    server = DiagnosticServer(uvicorn.Config("unused", timeout_graceful_shutdown=0.01))
    server.servers = [Listener(stalled=stalled)]

    async def lifespan_shutdown():
        return None

    server.lifespan = SimpleNamespace(shutdown=lifespan_shutdown)
    task = asyncio.create_task(server.shutdown())
    # Uvicorn catches the wait timeout and returns normally even with a stuck listener.
    await task
    diagnostic = server.shutdown_evidence(task, strict=False)
    assert diagnostic["serve_task_completed"] is True
    assert diagnostic["connections"] == diagnostic["tasks"] == 0
    assert diagnostic["clean_shutdown"] is not stalled
    if stalled:
        assert diagnostic["wait_status"] == "cancelled"
        with pytest.raises(AssertionError, match="strict graceful shutdown"):
            server.shutdown_evidence(task, strict=True)
    else:
        assert diagnostic["wait_status"] == "completed"
        assert server.shutdown_evidence(task, strict=True)["clean_shutdown"]
    reports = [
        json.loads(line.removeprefix("R15_SHUTDOWN_RESULT "))
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("R15_SHUTDOWN_RESULT ")
    ]
    assert len(reports) == 2 and reports[-1]["strict"] is True
    assert reports[-1]["clean_shutdown"] is not stalled


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["forced", "active", "serving", "not_waited", "cancelled"])
async def test_strict_shutdown_requires_all_resource_evidence(failure):
    server = DiagnosticServer(uvicorn.Config("unused"))
    listener = Listener()
    listener.close()
    server.servers = [listener]
    server.shutdown_wait = "completed"
    task = asyncio.create_task(asyncio.sleep(0))
    if failure == "cancelled":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        await task
    if failure == "forced":
        server.force_exit = True
    elif failure == "active":
        listener._active_count = 1
    elif failure == "serving":
        listener.closed = False
    elif failure == "not_waited":
        server.shutdown_wait = "not_started"
    with pytest.raises(AssertionError, match="strict graceful shutdown"):
        server.shutdown_evidence(task, strict=True)


@pytest.mark.asyncio
async def test_startup_failure_still_emits_shutdown_evidence(capsys):
    server = DiagnosticServer(uvicorn.Config("unused"))

    async def fail():
        raise RuntimeError("startup failed")

    task = asyncio.create_task(fail())
    with pytest.raises(RuntimeError, match="startup failed"):
        await task
    with pytest.raises(AssertionError, match="strict graceful shutdown"):
        server.shutdown_evidence(task, strict=True)
    report = json.loads(capsys.readouterr().out.split("R15_SHUTDOWN_RESULT ")[1])
    assert not report["clean_shutdown"] and not report["serve_task_completed"]
    assert report["wait_status"] == "not_started"

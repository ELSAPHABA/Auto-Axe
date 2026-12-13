"""Bounded SSE transport tests using synthetic authority and no external services."""

import asyncio
import json
import os
import socket
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from threading import BoundedSemaphore, Lock

import pytest
import uvicorn
from uvicorn.protocols.http.h11_impl import H11Protocol

from autoaxe.adapters import authorized_dashboard as live
from autoaxe.entrypoints.api import create_app

PATH = "/api/v1/dashboard/authorized/stream"


class Authority:
    def __init__(self):
        self.lock = Lock()
        self.version = 0
        self.reads = defaultdict(list)

    def advance(self, version):
        with self.lock:
            assert version >= self.version
            self.version = version

    def read(self, sid, request_id, *, touch, previous=None):
        assert sid in {"slow", "fast", "fresh"}
        with self.lock:
            version = self.version
            before = previous.snapshot.meta.versions["VIX"] if previous else None
            self.reads[sid].append((touch, before, version))
        replay = None
        if before is not None and version - before <= live.MAX_REPLAY:
            replay = tuple(("VIX", n) for n in range(before + 1, version + 1))
        return live.SnapshotState(
            live.AuthorizedSnapshot(
                data=[],
                meta=live.SnapshotMeta(
                    request_id=request_id,
                    as_of=datetime(2026, 11, 27, tzinfo=UTC),
                    versions={"VIX": version},
                ),
            ),
            (sid, 1, True),
            {"VIX": 1},
            replay,
        )

    def calls(self, sid):
        with self.lock:
            return self.reads[sid].copy()


@pytest.fixture
def authority(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    fixture = Authority()
    monkeypatch.setattr(live, "read_snapshot", fixture.read)
    monkeypatch.setattr(live, "_connections", BoundedSemaphore(8))
    monkeypatch.setattr(live, "POLL_SECONDS", 0.01)
    return fixture


def permits():
    count = 0
    while live._connections.acquire(blocking=False):
        count += 1
    for _ in range(count):
        live._connections.release()
    return count


def decode(body):
    name, payload = body.decode().strip().split("\n")
    assert name.startswith("event: ") and payload.startswith("data: ")
    return name[7:], json.loads(payload[6:])


async def until(predicate, timeout=5):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


class Stream:
    """ASGI 2.3 send gate, not a simulation of OS socket buffer saturation."""

    def __init__(self, app, sid, block=None):
        self.block = block
        self.blocked = asyncio.Event()
        self.release = asyncio.Event()
        self.disconnected = asyncio.Event()
        self.request_sent = False
        self.events = []
        self.status = None
        self.ended = False
        self.task = asyncio.create_task(
            app(
                {
                    "type": "http",
                    "asgi": {"version": "3.0", "spec_version": "2.3"},
                    "http_version": "1.1",
                    "method": "GET",
                    "scheme": "http",
                    "path": PATH,
                    "raw_path": PATH.encode(),
                    "query_string": b"",
                    "root_path": "",
                    "headers": [(b"cookie", f"__Host-autoaxe-sid={sid}".encode())],
                    "client": ("127.0.0.1", 12345),
                    "server": ("127.0.0.1", 8000),
                },
                self.receive,
                self.send,
            )
        )

    async def receive(self):
        if not self.request_sent:
            self.request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await self.disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(self, message):
        name = "headers"
        body = message.get("body", b"")
        if body:
            name, _ = decode(body)
        if self.block == name and not self.blocked.is_set():
            self.blocked.set()
            await self.release.wait()
        # Uvicorn ASGI 2.3 resumes drain on connection_lost and ignores sends
        # after disconnect; model that contract explicitly in this harness.
        if self.disconnected.is_set():
            return
        if message["type"] == "http.response.start":
            self.status = message["status"]
        elif body:
            self.events.append(decode(body))
        if message["type"] == "http.response.body" and not message.get("more_body"):
            self.ended = True

    def versions(self):
        return [p["aggregate_version"] for n, p in self.events if n == "market.invalidate"]

    async def ready(self):
        await until(lambda: bool(self.events))
        assert self.status == 200 and self.events[0][0] == "ready"

    async def close(self):
        self.disconnected.set()
        self.release.set()
        await asyncio.wait_for(self.task, timeout=5)


@asynccontextmanager
async def managed_stream(app, sid, block=None):
    stream = Stream(app, sid, block)
    try:
        yield stream
    finally:
        if not stream.task.done():
            await stream.close()
        else:
            await asyncio.gather(stream.task, return_exceptions=True)


@pytest.mark.asyncio
async def test_blocked_send_bounds_read_ahead_and_resyncs_after_backlog(authority):
    app = create_app()
    async with (
        managed_stream(app, "slow", "market.invalidate") as slow,
        managed_stream(app, "fast") as fast,
    ):
        await slow.ready()
        await fast.ready()
        assert permits() == 6
        authority.advance(256)
        await asyncio.wait_for(slow.blocked.wait(), timeout=5)
        await until(lambda: fast.versions() == list(range(1, 257)))
        reads_at_block = authority.calls("slow")
        assert reads_at_block[-1] == (False, 0, 256)
        assert slow.versions() == []

        # Two independently consumed batches prove a fast peer still progresses.
        # The slow stream has at most one bounded batch in flight and does not
        # poll/read the newer state until that batch is sent.
        authority.advance(512)
        await until(lambda: fast.versions() == list(range(1, 513)))
        authority.advance(513)
        await until(lambda: fast.versions() == list(range(1, 514)))
        assert authority.calls("slow") == reads_at_block
        assert not slow.task.done()

        slow.release.set()
        await asyncio.wait_for(slow.task, timeout=5)
        assert slow.ended
        assert slow.versions() == list(range(1, 257))
        assert slow.events[-1] == ("resync", {"reason": "replay_overflow"})
        assert authority.calls("slow")[len(reads_at_block) :] == [(False, 256, 513)]
        assert permits() == 7

        async with managed_stream(app, "fresh") as fresh:
            await fresh.ready()
            assert authority.calls("fresh")[0] == (True, None, 513)
            authority.advance(514)
            await until(lambda: fresh.versions() == [514] and fast.versions()[-1] == 514)
            assert all(name != "resync" for name, _ in fast.events)
        assert permits() == 7
    assert permits() == 8


@pytest.mark.parametrize("block", ["headers", "ready", "market.invalidate"])
@pytest.mark.parametrize("termination", ["disconnect", "cancel"])
@pytest.mark.asyncio
async def test_blocked_send_releases_capacity_on_termination(authority, block, termination):
    async with managed_stream(create_app(), "slow", block) as slow:
        if block == "market.invalidate":
            await slow.ready()
            authority.advance(256)
        await asyncio.wait_for(slow.blocked.wait(), timeout=5)
        assert permits() == 7
        if block in {"headers", "ready"}:
            assert slow.events == []
        if termination == "cancel":
            slow.task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(slow.task, timeout=5)
        else:
            await slow.close()
        assert permits() == 8
        calls = authority.calls("slow")
        await asyncio.sleep(0.03)
        assert authority.calls("slow") == calls


@pytest.mark.asyncio
async def test_loopback_socket_backpressure_and_abrupt_disconnect(authority):
    """Observe actual transport pause/drain; kernel saturation is platform dependent."""
    draining = asyncio.Event()
    buffer_sizes = []
    shutdown = []
    client = socket.socket()
    client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
    client.setblocking(False)

    class InstrumentedH11(H11Protocol):
        def connection_made(self, transport):
            sock = transport.get_extra_info("socket")
            # In Windows, zero disables the test socket's Winsock send buffer.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 0)
            transport.set_write_buffer_limits(high=1024, low=256)
            super().connection_made(transport)
            original_drain = self.flow.drain

            async def drain():
                if self.flow.write_paused and not draining.is_set():
                    draining.set()
                    # Close while the actual server is entering its flow-control
                    # await. Do not insert an artificial stall into that await.
                    client.close()
                await original_drain()

            self.flow.drain = drain

        def pause_writing(self):
            super().pause_writing()
            buffer_sizes.append(self.transport.get_write_buffer_size())

    class DiagnosticServer(uvicorn.Server):
        async def _wait_tasks_to_complete(self):
            def counts():
                return (
                    len(self.server_state.connections),
                    len(self.server_state.tasks),
                    [getattr(s, "_active_count", None) for s in self.servers],
                )

            shutdown.append(("enter", counts()))
            try:
                await super()._wait_tasks_to_complete()
            except asyncio.CancelledError:
                shutdown.append(("timeout", counts()))
                raise
            else:
                shutdown.append(("complete", counts()))

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    address = listener.getsockname()
    server = DiagnosticServer(
        uvicorn.Config(
            create_app(),
            http=InstrumentedH11,
            log_level="error",
            lifespan="off",
            timeout_graceful_shutdown=2,
        )
    )
    task = asyncio.create_task(server.serve(sockets=[listener]))
    loop = asyncio.get_running_loop()
    try:
        await until(lambda: server.started)
        await asyncio.wait_for(loop.sock_connect(client, address), timeout=5)
        await asyncio.wait_for(
            loop.sock_sendall(
                client,
                f"GET {PATH} HTTP/1.1\r\nHost: localhost\r\n"
                "Cookie: __Host-autoaxe-sid=slow\r\n\r\n".encode(),
            ),
            timeout=5,
        )
        await until(lambda: bool(authority.calls("slow")))
        # Do not read from this socket. Advance by bounded batches only after
        # the server has observed the preceding version; no oversized events.
        for batch in range(1, 33):
            target = batch * live.MAX_REPLAY
            authority.advance(target)
            await until(
                lambda target=target: draining.is_set() or authority.calls("slow")[-1][2] == target
            )
            if draining.is_set():
                break
        # Give the final bounded batch a chance to reach flow control.
        if not draining.is_set():
            try:
                await asyncio.wait_for(draining.wait(), timeout=0.5)
            except TimeoutError:
                pass
        print(
            f"TCP flow: batch={batch}, max_buffer={max(buffer_sizes, default=0)}, "
            f"drain_entered={draining.is_set()}, "
            f"connections={len(server.server_state.connections)}, "
            f"tasks={len(server.server_state.tasks)}, permits={permits()}"
        )
        client.close()
        await until(lambda: permits() == 8)
        await until(lambda: not server.server_state.tasks and not server.server_state.connections)
        print("TCP after disconnect: connections=0 tasks=0 permits=8")
    finally:
        client.close()
        server.should_exit = True
        await asyncio.wait_for(task, timeout=5)
        listener.close()
    print("TCP shutdown diagnostics (connections, tasks, asyncio active):", shutdown)
    if not draining.is_set():
        pytest.skip(
            "native flow-control drain not observed within 8192 events; socket cleanup passed"
        )
    assert max(buffer_sizes) > 1024

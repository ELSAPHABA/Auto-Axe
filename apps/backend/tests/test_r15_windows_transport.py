"""Windows-only loopback transport diagnostics, independent of PostgreSQL.

Set AUTOAXE_R15_WINDOWS_TRANSPORT=1 and run with pytest -s for the native
socket matrix and its handle/counter evidence. The injected case
demonstrates a Python 3.12.10 cleanup failure path; it is not an OS reproduction.
No global loop policy, socket filter, or application code is changed.
"""

import asyncio
import json
import os
import socket
import struct
import sys
import traceback

import pytest
import uvicorn
from uvicorn.protocols.http.h11_impl import H11Protocol

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="native Windows transport probe")


def socket_info(sock):
    if sock is None:
        return None
    info = {"handle": sock.fileno()}
    for name, operation in (
        ("local", sock.getsockname),
        ("peer", sock.getpeername),
        ("error", lambda: sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)),
    ):
        try:
            info[name] = operation()
        except OSError as error:
            info[name] = {"winerror": getattr(error, "winerror", None), "errno": error.errno}
    return info


def emit(label, **fields):
    print(label, json.dumps(fields, sort_keys=True), flush=True)


def record_errors(loop):
    errors = []

    def handler(loop, context):
        error = context.get("exception")
        errors.append(
            {
                "type": type(error).__name__,
                "winerror": getattr(error, "winerror", None),
                "errno": getattr(error, "errno", None),
                "message": context.get("message"),
                "handle": repr(context.get("handle")),
                "frames": [
                    (frame.filename, frame.lineno, frame.name)
                    for frame in traceback.extract_tb(error.__traceback__)
                ]
                if error is not None
                else [],
            }
        )
        # Preserve the normal traceback, including the failing stdlib line.
        loop.default_exception_handler(context)

    loop.set_exception_handler(handler)
    return errors


async def wait_closed(server, timeout=0.5):
    try:
        await asyncio.wait_for(server.wait_closed(), timeout)
    except TimeoutError:
        return False
    return True


async def cleanup_transport(transport, server, *, callback_finished=False):
    """Test-only rescue if stdlib lost callback already failed before detach."""
    if getattr(transport, "_server", None) is not server:
        return False
    if not callback_finished:
        transport.abort()
        await asyncio.sleep(0)
    if getattr(transport, "_server", None) is not server:
        return False
    # A failed _call_connection_lost can leave a real handle and active count.
    # Never call the application connection_lost hook a second time manually.
    sock = transport._sock
    if sock is not None:
        sock.close()
        transport._sock = None
    server._detach()
    transport._server = None
    transport._called_connection_lost = True
    return True


async def natural_case(mode):
    loop = asyncio.get_running_loop()
    errors = record_errors(loop)
    connected = asyncio.Event()
    received = asyncio.Event()
    eof = asyncio.Event()
    lost = asyncio.Event()
    transports = []
    protocol_errors = []

    class Probe(asyncio.Protocol):
        def connection_made(self, transport):
            transports.append(transport)
            connected.set()

        def data_received(self, data):
            if data == b"x":
                received.set()

        def eof_received(self):
            eof.set()
            return False

        def connection_lost(self, exc):
            protocol_errors.append(getattr(exc, "winerror", None))
            lost.set()

    server = await loop.create_server(Probe, "127.0.0.1", 0)
    peer = socket.socket()
    peer.setblocking(False)
    accepted = None
    rescued = False
    try:
        await asyncio.wait_for(loop.sock_connect(peer, server.sockets[0].getsockname()), 3)
        await asyncio.wait_for(connected.wait(), 3)
        transport = transports[0]
        accepted = transport._sock
        await asyncio.wait_for(loop.sock_sendall(peer, b"x"), 3)
        await asyncio.wait_for(received.wait(), 3)
        emit(
            "WINDOWS_TRANSPORT_BEFORE",
            loop=type(loop).__name__,
            mode=mode,
            accepted=socket_info(accepted),
            peer=socket_info(peer),
            active=server._active_count,
        )
        assert server._active_count == 1
        assert accepted.getpeername() == peer.getsockname()
        if mode == "server_close":
            transport.close()
        elif mode == "server_abort":
            transport.abort()
        elif mode == "peer_fin":
            peer.shutdown(socket.SHUT_WR)
        elif mode in {"peer_reset", "peer_reset_write_abort"}:
            # Winsock struct linger contains two unsigned shorts.
            peer.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH", 1, 0))
            if mode == "peer_reset_write_abort":
                accepted.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1024)
                transport.write(b"x" * 65536)
                emit("WINDOWS_TRANSPORT_WRITE", buffered=transport.get_write_buffer_size())
            peer.close()
            if mode == "peer_reset_write_abort":
                transport.abort()
        else:
            raise AssertionError(mode)
        server.close()
        try:
            await asyncio.wait_for(lost.wait(), 3)
        except TimeoutError:
            emit(
                "WINDOWS_TRANSPORT_LOST_TIMEOUT",
                loop=type(loop).__name__,
                mode=mode,
                accepted=socket_info(accepted),
                peer=socket_info(peer),
                active=server._active_count,
                eof=eof.is_set(),
                closing=transport.is_closing(),
                reading=transport.is_reading(),
                protocol_errors=protocol_errors,
                callback_errors=errors,
            )
            raise
        closed = await wait_closed(server)
        emit(
            "WINDOWS_TRANSPORT_AFTER",
            loop=type(loop).__name__,
            mode=mode,
            accepted=socket_info(accepted),
            active=server._active_count,
            wait_closed=closed,
            protocol_errors=protocol_errors,
            callback_errors=errors,
        )
        assert closed and server._active_count == 0
        assert accepted.fileno() == -1
        assert not errors
    finally:
        peer.close()
        server.close()
        for transport in transports:
            rescued |= await cleanup_transport(transport, server, callback_finished=lost.is_set())
        assert await wait_closed(server)
        assert server._active_count == 0
        assert peer.fileno() == -1
        assert not server.sockets
        if accepted is not None:
            assert accepted.fileno() == -1
        emit("WINDOWS_TRANSPORT_CLEANUP", mode=mode, rescued=rescued, active=server._active_count)


@pytest.mark.skipif(
    os.environ.get("AUTOAXE_R15_WINDOWS_TRANSPORT") != "1",
    reason="opt-in native socket diagnostic; host-dependent timing can expose real failures",
)
@pytest.mark.parametrize("loop_kind", ["proactor", "selector"])
@pytest.mark.parametrize(
    "mode", ["server_close", "server_abort", "peer_fin", "peer_reset", "peer_reset_write_abort"]
)
def test_natural_loopback_shutdown(loop_kind, mode):
    factory = asyncio.ProactorEventLoop if loop_kind == "proactor" else asyncio.SelectorEventLoop
    # Runner with explicit loop_factory does not set the global event loop policy.
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(natural_case(mode))


@pytest.mark.skipif(
    sys.version_info[:3] != (3, 12, 10),
    reason="injected mechanism targets the inspected CPython 3.12.10 cleanup implementation",
)
def test_injected_winsock_error_retains_active_count(monkeypatch, caplog):
    async def probe():
        loop = asyncio.get_running_loop()
        errors = record_errors(loop)
        accepted = []
        injected = []
        original_shutdown = socket.socket.shutdown
        lost = asyncio.Event()

        class CaptureH11(H11Protocol):
            def connection_made(self, transport):
                super().connection_made(transport)
                accepted.append((transport, transport._sock))

            def connection_lost(self, exc):
                super().connection_lost(exc)
                lost.set()

        async def app(scope, receive, send):
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-length", b"2")],
                }
            )
            await send({"type": "http.response.body", "body": b"ok"})

        def shutdown(sock, how):
            # Inject precisely one exception into the accepted loopback socket;
            # all other sockets retain the real Winsock shutdown behavior.
            if accepted and sock is accepted[0][1] and how == socket.SHUT_RDWR and not injected:
                injected.append(socket_info(sock))
                raise OSError(22, "injected Winsock WSAEINVAL", None, 10022)
            return original_shutdown(sock, how)

        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        address = listener.getsockname()
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                http=CaptureH11,
                lifespan="off",
                log_config=None,
                timeout_graceful_shutdown=0.3,
            )
        )
        task = asyncio.create_task(server.serve(sockets=[listener]))
        peer = socket.socket()
        peer.setblocking(False)
        try:
            async with asyncio.timeout(3):
                while not server.started:
                    if task.done():
                        task.result()
                        raise AssertionError("server exited before listening")
                    await asyncio.sleep(0.01)
            with monkeypatch.context() as patch:
                patch.setattr(socket.socket, "shutdown", shutdown)
                await asyncio.wait_for(loop.sock_connect(peer, address), 3)
                await asyncio.wait_for(
                    loop.sock_sendall(
                        peer, b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
                    ),
                    3,
                )
                await asyncio.wait_for(lost.wait(), 3)
                # connection_lost is synchronous: by the time its event wakes us
                # the outer Proactor callback and exception handler have run.
                assert len(injected) == 1
                assert len(errors) == 1 and errors[0]["winerror"] == 10022
            transport, sock = accepted[0]
            underlying = server.servers[0]
            await asyncio.sleep(0)
            emit(
                "WINDOWS_INJECTED_FAILURE",
                accepted_before=injected[0],
                accepted_after=socket_info(sock),
                peer=socket_info(peer),
                connections=len(server.server_state.connections),
                tasks=len(server.server_state.tasks),
                active=underlying._active_count,
                callback_errors=errors,
            )
            assert not server.server_state.connections and not server.server_state.tasks
            assert underlying._active_count == 1
            assert sock.fileno() == injected[0]["handle"] != -1
            assert transport._server is underlying and not transport._called_connection_lost
            response = b""
            async with asyncio.timeout(3):
                while b"\r\n\r\n" not in response or not response.endswith(b"ok"):
                    chunk = await loop.sock_recv(peer, 4096)
                    assert chunk and len(response) < 4096
                    response += chunk
            assert response.startswith(b"HTTP/1.1 200 OK\r\n")
            server.should_exit = True
            await asyncio.wait_for(task, 3)
            assert underlying._active_count == 1
            assert not await wait_closed(underlying, 0.1)
            warnings = [
                r.message
                for r in caplog.records
                if "Cancel 0 running task(s), timeout graceful shutdown exceeded" in r.message
            ]
            assert warnings
            emit("WINDOWS_INJECTED_TIMEOUT", warnings=warnings, active=underlying._active_count)
        finally:
            peer.close()
            # Restore the real shutdown function before rescuing any retained
            # transport. Cleanup is confined to this one test server/socket.
            for transport, sock in accepted:
                underlying = getattr(transport, "_server", None)
                if underlying is not None:
                    rescued = await cleanup_transport(
                        transport, underlying, callback_finished=lost.is_set()
                    )
                    emit(
                        "WINDOWS_INJECTED_CLEANUP",
                        rescued=rescued,
                        handle=sock.fileno(),
                        active=underlying._active_count,
                    )
                assert sock.fileno() == -1
            if not task.done():
                server.should_exit = True
                await asyncio.wait_for(task, 3)
            listener.close()
            assert listener.fileno() == peer.fileno() == -1
            for underlying in getattr(server, "servers", []):
                assert await wait_closed(underlying)
                assert underlying._active_count == 0

    with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner:
        runner.run(probe())

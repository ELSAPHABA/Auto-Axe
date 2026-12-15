"""Actual loopback mTLS: current pin admission on an already established peer."""

import http.client
import socket
import ssl
import threading
import time
from contextlib import contextmanager

import pytest
import uvicorn
from test_phase2_tls_rotation import certificates

from autoaxe.entrypoints import scrape_broker

PATH = "/internal/v1/scrape/jobs/claim"
BODY = b'{"source_id":"pizzint"}'
ALLOWED = (403, b'{"detail":"source not enabled for generic HTTP worker"}')
DENIED = (403, b'{"detail":"scraper certificate no longer authorized"}')


@contextmanager
def listener(tmp_path, monkeypatch):
    old, new = certificates(tmp_path, "old"), certificates(tmp_path, "new")
    trust = tmp_path / "client-ca.pem"
    trust.write_bytes(old.ca.read_bytes() + new.ca.read_bytes())
    monkeypatch.setenv("AUTOAXE_SCRAPER_CERT_SHA256", f"{old.worker.pin},{new.worker.pin}")
    monkeypatch.delenv("AUTOAXE_SCRAPE_BROKER_MARKET_DSN", raising=False)
    monkeypatch.setattr(
        scrape_broker, "broker_dsn", lambda: pytest.fail("unexpected database access")
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                scrape_broker.create_broker_app(),
                http=scrape_broker.VerifiedTLSProtocol,
                ws="none",
                proxy_headers=False,
                ssl_certfile=str(old.server.cert),
                ssl_keyfile=str(old.server.key),
                ssl_ca_certs=str(trust),
                ssl_cert_reqs=ssl.CERT_REQUIRED,
                limit_concurrency=16,
                timeout_keep_alive=2,
                access_log=False,
                log_level="warning",
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                assert thread.is_alive(), "loopback listener stopped"
                if server.started:
                    break
                time.sleep(0.05)
            else:
                pytest.fail("loopback listener startup failed")
            yield port, old, new
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive(), "loopback listener did not stop"


def connect(port, trust, peer):
    ctx = ssl.create_default_context(cafile=str(trust))
    ctx.load_cert_chain(str(peer.cert), str(peer.key))
    return http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=4)


def claim(conn):
    conn.request("POST", PATH, BODY, {"Content-Type": "application/json"})
    response = conn.getresponse()
    return response.status, response.read()


def test_persistent_peer_rechecked_after_pin_removal(tmp_path, monkeypatch):
    with listener(tmp_path, monkeypatch) as (port, old, new):
        removed = connect(port, old.ca, old.worker)
        retained = connect(port, old.ca, new.worker)
        try:
            assert claim(removed) == claim(retained) == ALLOWED
            old_socket, new_socket = removed.sock, retained.sock
            assert old_socket is not None and new_socket is not None
            monkeypatch.setenv("AUTOAXE_SCRAPER_CERT_SHA256", new.worker.pin)
            assert removed.sock is old_socket
            assert claim(removed) == DENIED
            assert removed.sock is None  # denied connection is closed
            assert retained.sock is new_socket
            assert claim(retained) == ALLOWED
            assert retained.sock is new_socket
        finally:
            removed.close()
            retained.close()


def test_pin_removed_while_body_is_pending(tmp_path, monkeypatch):
    with listener(tmp_path, monkeypatch) as (port, old, new):
        removed = connect(port, old.ca, old.worker)
        retained = connect(port, old.ca, new.worker)
        try:
            # 100 Continue is emitted by Uvicorn's receive() only after the
            # ASGI wrapper has started reading this request, not at handshake.
            removed.putrequest("POST", PATH)
            removed.putheader("Content-Type", "application/json")
            removed.putheader("Content-Length", str(len(BODY)))
            removed.putheader("Expect", "100-continue")
            removed.endheaders()
            sock = removed.sock
            assert sock is not None
            interim = bytearray()
            while not interim.endswith(b"\r\n\r\n"):
                chunk = sock.recv(1)
                assert chunk and len(interim) < 256
                interim.extend(chunk)
            assert interim.startswith(b"HTTP/1.1 100 ")
            monkeypatch.setenv("AUTOAXE_SCRAPER_CERT_SHA256", new.worker.pin)
            removed.send(BODY)
            response = removed.getresponse()
            assert (response.status, response.read()) == DENIED
            assert removed.sock is None
            assert claim(retained) == ALLOWED
        finally:
            removed.close()
            retained.close()

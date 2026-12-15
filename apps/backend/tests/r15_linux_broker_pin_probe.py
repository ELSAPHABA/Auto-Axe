"""One scoped Linux loopback mTLS diagnostic, not a Windows fix or operating gate."""

import http.client
import json
import os
import socket
import ssl
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from r15_shutdown_probe import DiagnosticServer
from r15_tls_certificates import certificates

from autoaxe.entrypoints import scrape_broker

PATH = "/internal/v1/scrape/jobs/claim"
BODY = b'{"source_id":"pizzint"}'
ALLOWED = (403, b'{"detail":"source not enabled for generic HTTP worker"}')
DENIED = (403, b'{"detail":"scraper certificate no longer authorized"}')


def connect(port, trust, peer):
    context = ssl.create_default_context(cafile=str(trust))
    context.load_cert_chain(str(peer.cert), str(peer.key))
    return http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=4)


def read_response(conn):
    response = conn.getresponse()
    status, length = response.status, response.getheader("Content-Length")
    body = response.read()
    assert length == str(len(body)), "incomplete or inconsistent response framing"
    return status, body


def claim(conn):
    conn.request("POST", PATH, BODY, {"Content-Type": "application/json"})
    return read_response(conn)


def probe(root, pending):
    old, new = certificates(root, "old"), certificates(root, "new")
    trust = root / "client-ca.pem"
    trust.write_bytes(old.ca.read_bytes() + new.ca.read_bytes())
    os.environ["AUTOAXE_SCRAPER_CERT_SHA256"] = f"{old.worker.pin},{new.worker.pin}"
    calls = []
    errors = []

    def forbidden_db():
        calls.append("broker_dsn")
        raise AssertionError("unexpected database access")

    original_dsn = scrape_broker.broker_dsn
    scrape_broker.broker_dsn = forbidden_db
    result = {"case": "body_pending" if pending else "established", "passed": False}
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(16)
            port = sock.getsockname()[1]
            server = DiagnosticServer(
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
                    timeout_graceful_shutdown=3,
                    access_log=False,
                    log_level="warning",
                )
            )

            def serve():
                try:
                    server.run(sockets=[sock])
                except BaseException as exc:
                    errors.append(type(exc).__name__)

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            removed = retained = None
            try:
                for _ in range(100):
                    assert thread.is_alive(), "listener stopped"
                    if server.started:
                        break
                    time.sleep(0.05)
                else:
                    raise AssertionError("listener startup failed")
                removed = connect(port, old.ca, old.worker)
                retained = connect(port, old.ca, new.worker)
                assert claim(removed) == claim(retained) == ALLOWED
                old_socket, new_socket = removed.sock, retained.sock
                assert old_socket is not None and new_socket is not None
                result["overlap_established"] = True
                if pending:
                    removed.putrequest("POST", PATH)
                    removed.putheader("Content-Type", "application/json")
                    removed.putheader("Content-Length", str(len(BODY)))
                    removed.putheader("Expect", "100-continue")
                    removed.endheaders()
                    interim = bytearray()
                    while not interim.endswith(b"\r\n\r\n"):
                        chunk = old_socket.recv(1)
                        assert chunk and len(interim) < 256
                        interim.extend(chunk)
                    assert interim.startswith(b"HTTP/1.1 100 ")
                    result["body_pending_confirmed"] = True
                os.environ["AUTOAXE_SCRAPER_CERT_SHA256"] = new.worker.pin
                assert removed.sock is old_socket
                if pending:
                    removed.send(BODY)
                    denial = read_response(removed)
                else:
                    denial = claim(removed)
                assert denial == DENIED and removed.sock is None
                result["complete_denial_bytes"] = len(denial[1])
                assert retained.sock is new_socket
                assert claim(retained) == ALLOWED and retained.sock is new_socket
                result["retained_peer_same_socket"] = True
                result["passed"] = True
            except Exception as exc:
                result["error_class"] = type(exc).__name__
                if isinstance(exc, http.client.IncompleteRead):
                    result["partial_bytes"] = len(exc.partial)
                    result["remaining_bytes"] = exc.expected
            finally:
                for conn in (removed, retained):
                    if conn is not None:
                        conn.close()
                server.should_exit = True
                thread.join(timeout=5)
                result["shutdown"] = server.shutdown_report(
                    completed=not thread.is_alive() and not errors, strict=True
                )
    finally:
        scrape_broker.broker_dsn = original_dsn
    result["database_calls"] = len(calls)
    result["server_errors"] = errors
    result["passed"] = (
        result["passed"] and result["shutdown"]["clean_shutdown"] and not calls and not errors
    )
    print("R15_BROKER_PIN_RESULT " + json.dumps(result, sort_keys=True), flush=True)
    return result["passed"]


if __name__ == "__main__":
    if (
        sys.flags.optimize
        or not sys.platform.startswith("linux")
        or os.getenv("AUTOAXE_R15_LINUX_BROKER_PIN") != "1"
    ):
        raise SystemExit("explicit Linux opt-in with assertions required")
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            del os.environ[key]
    results = []
    for pending in (False, True):
        with tempfile.TemporaryDirectory(prefix="r15-broker-pin-") as directory:
            results.append(probe(Path(directory), pending))
    sys.exit(0 if all(results) else 1)

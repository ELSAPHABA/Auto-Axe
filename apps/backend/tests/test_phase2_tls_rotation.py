"""Loopback-only TLS trust, pin rotation and OIDC transport isolation."""

import hashlib
import http.client
import ipaddress
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from autoaxe.entrypoints.auth import _client


@dataclass(frozen=True)
class Leaf:
    cert: Path
    key: Path
    pin: str


@dataclass(frozen=True)
class Identity:
    ca: Path
    server: Leaf
    worker: Leaf


def certificates(root: Path, label: str) -> Identity:
    """Only temporary generated certificates; no machine trust store changes."""
    now = datetime.now(UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label + " fixture CA")])

    def builder(name, key):
        return (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(ca_name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
        )

    ca = (
        builder(ca_name, ca_key)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False)
        .sign(ca_key, hashes.SHA256())
    )
    ca_file = root / (label + "-ca.pem")
    ca_file.write_bytes(ca.public_bytes(serialization.Encoding.PEM))

    def issue(role):
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label + " " + role)])
        draft = (
            builder(name, key)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False
            )
            .add_extension(
                x509.ExtendedKeyUsage(
                    [
                        ExtendedKeyUsageOID.SERVER_AUTH
                        if role == "server"
                        else ExtendedKeyUsageOID.CLIENT_AUTH
                    ]
                ),
                critical=False,
            )
        )
        if role == "server":
            draft = draft.add_extension(
                x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                critical=False,
            )
        cert = draft.sign(ca_key, hashes.SHA256())
        cert_file = root / f"{label}-{role}.pem"
        key_file = root / f"{label}-{role}.key"
        cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_file.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return Leaf(
            cert_file,
            key_file,
            hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest(),
        )

    return Identity(ca_file, issue("server"), issue("worker"))


def claim(port, trust, worker):
    """A valid TLS peer reaches the intentional HTTP source guard, not a database."""
    context = ssl.create_default_context(cafile=str(trust))
    context.load_cert_chain(str(worker.cert), str(worker.key))
    conn = http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=4)
    try:
        conn.request(
            "POST",
            "/internal/v1/scrape/jobs/claim",
            body='{"source_id":"pizzint"}',
            headers={"Content-Type": "application/json", "Connection": "close"},
        )
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


@contextmanager
def broker(server, client_ca, pins, positive_worker, positive_ca):
    # Reuse no real runtime configuration; broker has no DSN or external host.
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith("AUTOAXE_")}
    env.update(
        {
            "AUTOAXE_SCRAPE_BROKER_HOST": "127.0.0.1",
            "AUTOAXE_SCRAPE_BROKER_PORT": str(port),
            "AUTOAXE_SCRAPE_BROKER_CERT": str(server.cert),
            "AUTOAXE_SCRAPE_BROKER_KEY": str(server.key),
            "AUTOAXE_SCRAPE_BROKER_CLIENT_CA": str(client_ca),
            "AUTOAXE_SCRAPER_CERT_SHA256": ",".join(pins),
        }
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "autoaxe.entrypoints.scrape_broker"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # Only startup readiness is bounded; no latency/clock qualification.
        for _ in range(100):
            assert proc.poll() is None, "isolated broker exited during startup"
            try:
                assert claim(port, positive_ca, positive_worker) == (
                    403,
                    b'{"detail":"source not enabled for generic HTTP worker"}',
                )
            except ConnectionRefusedError:
                time.sleep(0.1)
                continue
            break
        else:
            pytest.fail("isolated broker startup did not complete")
        yield port
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_broker_ca_and_leaf_rotation_requires_both_trust_and_pin(tmp_path):
    old, new = certificates(tmp_path, "old"), certificates(tmp_path, "new")
    pair = (old.worker.pin, new.worker.pin)
    overlap = tmp_path / "overlap-ca.pem"
    overlap.write_bytes(old.ca.read_bytes() + new.ca.read_bytes())

    def allowed(port, ca, worker):
        assert claim(port, ca, worker) == (
            403,
            b'{"detail":"source not enabled for generic HTTP worker"}',
        )

    def rejected(port, ca, worker):
        with pytest.raises((ssl.SSLError, ConnectionError, http.client.RemoteDisconnected)):
            claim(port, ca, worker)

    # A pinned new certificate is still untrusted before installing its CA.
    with broker(old.server, old.ca, pair, old.worker, old.ca) as port:
        rejected(port, old.ca, new.worker)
        allowed(port, old.ca, old.worker)
    # A bounded overlap permits both old and new authenticated connections.
    with broker(old.server, overlap, pair, old.worker, old.ca) as port:
        allowed(port, old.ca, new.worker)
        allowed(port, old.ca, old.worker)
    # Remove the old pin, while its issuer remains trusted; CA alone is insufficient.
    with broker(old.server, overlap, (new.worker.pin,), new.worker, old.ca) as port:
        rejected(port, old.ca, old.worker)
        allowed(port, old.ca, new.worker)
    # Fresh server, client CA and pin after explicit restart. Clients with the
    # old server trust or old worker credentials must fail on new connections.
    with broker(new.server, new.ca, (new.worker.pin,), new.worker, new.ca) as port:
        rejected(port, old.ca, new.worker)
        rejected(port, new.ca, old.worker)
        allowed(port, new.ca, new.worker)


def test_oidc_client_ignores_ambient_proxy_and_ca_and_never_follows_redirect(tmp_path, monkeypatch):
    trusted, foreign = certificates(tmp_path, "idp"), certificates(tmp_path, "foreign")
    paths = []

    class Handler(BaseHTTPRequestHandler):
        # Keep the TLS connection open until the HTTP client has consumed the
        # framed response. Avoid the fixture's immediate HTTP/1.0 TCP close.
        protocol_version = "HTTP/1.1"
        wbufsize = 4096

        def log_message(self, *_args):
            pass

        def do_GET(self):
            paths.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/unexpected-target")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(trusted.server.cert), str(trusted.server.key))
        server.socket = context.wrap_socket(server.socket, server_side=True)
        origin = f"https://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # Invalid ambient proxy and foreign CA are deliberately ignored.
            monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
            monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
            monkeypatch.setenv("NO_PROXY", "")
            monkeypatch.setenv("SSL_CERT_FILE", str(foreign.ca))
            monkeypatch.setenv("AUTOAXE_OIDC_CA_FILE", str(trusted.ca))
            with _client() as client:
                assert client.get(origin + "/metadata").json() == {}
                assert client.get(origin + "/redirect").status_code == 302
                assert paths == ["/metadata", "/redirect"]
            monkeypatch.setenv("AUTOAXE_OIDC_CA_FILE", str(foreign.ca))
            with (
                _client() as client,
                pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"),
            ):
                client.get(origin + "/bad-ca")
            assert paths == ["/metadata", "/redirect"]
            monkeypatch.delenv("AUTOAXE_OIDC_CA_FILE")
            monkeypatch.setenv("SSL_CERT_FILE", str(trusted.ca))
            with (
                _client() as client,
                pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"),
            ):
                client.get(origin + "/ambient-ca")
            assert paths == ["/metadata", "/redirect"]
        finally:
            server.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()

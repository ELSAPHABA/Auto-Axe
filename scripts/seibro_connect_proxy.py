"""Minimal fixed-host HTTPS CONNECT relay for a dedicated Docker egress boundary.

The browser joins only a Docker --internal network. This relay has two separate
interfaces: that internal network and an uplink bridge. No public listener,
HTTP forwarding, general proxying or arbitrary domain access is allowed.
"""

import ipaddress
import select
import socket
import socketserver

HOST = "seibro.or.kr"
PORT = 443
MAX_HEADER = 8192
TIMEOUT = 12
MAX_IDLE = 200


def approved_target(request_line: bytes) -> bool:
    return request_line == b"CONNECT seibro.or.kr:443 HTTP/1.1"


def resolve_public() -> tuple[int, tuple]:
    for family, _type, _proto, _canon, address in socket.getaddrinfo(
        HOST, PORT, type=socket.SOCK_STREAM
    ):
        if ipaddress.ip_address(address[0]).is_global:
            return family, address
    raise OSError("no publicly routable SEIBro IP available")


class Relay(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        client = self.request
        client.settimeout(TIMEOUT)
        try:
            header = bytearray()
            while b"\r\n\r\n" not in header and len(header) < MAX_HEADER:
                part = client.recv(1024)
                if not part:
                    return
                header.extend(part)
            if b"\r\n\r\n" not in header or len(header) >= MAX_HEADER:
                return
            first = bytes(header).split(b"\r\n", 1)[0]
            if not approved_target(first):
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            family, address = resolve_public()
            with socket.socket(family, socket.SOCK_STREAM) as upstream:
                upstream.settimeout(TIMEOUT)
                upstream.connect(
                    address
                )  # Connect to the validated IP; no second DNS lookup.
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                # No extra data after the CONNECT headers is silently discarded.
                extra = bytes(header).split(b"\r\n\r\n", 1)[1]
                if extra:
                    upstream.sendall(extra)
                client.settimeout(None)
                upstream.settimeout(None)
                sockets = [client, upstream]
                while True:
                    ready, _, _ = select.select(sockets, [], [], MAX_IDLE)
                    if not ready:
                        return
                    for source in ready:
                        data = source.recv(65536)
                        if not data:
                            return
                        (upstream if source is client else client).sendall(data)
        except (OSError, ValueError):
            return


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 32


if __name__ == "__main__":
    with Server(("0.0.0.0", 3128), Relay) as server:
        server.serve_forever(poll_interval=0.5)

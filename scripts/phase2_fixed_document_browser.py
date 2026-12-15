"""P2.5 fixed-document browser proof; run only in a disposable network-none container.

Use the locally pinned browser image and checked-in seccomp profile from
phase2_scraper_isolation.py. Mount this script and current scraper source
read-only; no provider, credentials, host port, or external DNS is used.
The loopback HTTP origin substitutes only the fixture target identity; this
does not establish production TLS, DNS or gateway enforcement.
"""

import faulthandler
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RESOURCES_HTML = (
    b"<html><body>fixture-marker<img src='/trap'>"
    b"<iframe src='/trap'></iframe><script>fetch('/trap').catch(()=>{});"
    b"fetch(location.href).catch(()=>{});</script></body></html>"
)
WEBSOCKET_HTML = (
    b"<html><body>fixture-marker<script>"
    b"window.fixtureSocket=new WebSocket('ws://'+location.host+'/ws-trap');"
    b"window.fixtureSocket.onopen=()=>window.fixtureSocket.send('fixture');"
    b"</script></body></html>"
)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    # Refuse accidental execution on a host or a network-enabled container.
    require(os.getuid() == 10003, "fixture worker must be non-root")
    interfaces = {line.split(":", 1)[0].strip() for line in
                  Path("/proc/net/dev").read_text().splitlines()[2:]}
    require(interfaces == {"lo"}, "network-none container required")
    require(not any(k.startswith("AUTOAXE_") for k in os.environ), "runtime credentials inherited")
    require(sys.argv[1:] in ([], ["--dynamic"], ["--stealth"]), "unknown fixture argument")
    from autoaxe_scraper.scrapling_chain import _browser_get
    from autoaxe_scraper.transport import ProviderHTTPError, SourceBlocked

    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            hits.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/trap")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path == "/json":
                mime, body = "application/json", b'{"fixture":true}'
            elif self.path == "/resources":
                mime, body = "text/html", RESOURCES_HTML
            elif self.path == "/websocket":
                mime, body = "text/html", WEBSOCKET_HTML
            else:
                mime, body = "text/plain", b"forbidden endpoint"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"
        try:
            engines = (False,) if sys.argv[1:] == ["--dynamic"] else (
                (True,) if sys.argv[1:] == ["--stealth"] else (False, True)
            )
            for stealth in engines:
                before = len(hits)
                require(
                    _browser_get(origin + "/json", 4096, "json", stealth=stealth)
                    == b'{"fixture":true}', "fixed JSON positive control failed",
                )
                html = _browser_get(origin + "/resources", 4096, "html", stealth=stealth)
                require(html == RESOURCES_HTML if stealth else b"fixture-marker" in html,
                        "fixed HTML positive control failed")
                try:
                    _browser_get(origin + "/redirect", 4096, "html", stealth=stealth)
                except ProviderHTTPError as exc:
                    require(exc.status == 302, "redirect was not preserved as provider rejection")
                else:
                    raise RuntimeError("redirect was accepted")
                if stealth:
                    require(
                        _browser_get(origin + "/websocket", 4096, "html", stealth=True)
                        == WEBSOCKET_HTML,
                        "passive transport must return the exact unexecuted original",
                    )
                else:
                    try:
                        _browser_get(origin + "/websocket", 4096, "html", stealth=False)
                    except SourceBlocked as exc:
                        require("WebSocket" in str(exc), "unexpected WebSocket failure")
                    else:
                        raise RuntimeError("WebSocket attempt did not invalidate capture")
                observed = hits[before:]
                require(observed == ["/json", "/resources", "/redirect", "/websocket"],
                        "unexpected wire request(s): " + repr(observed))
                print(json.dumps({"engine": "stealth" if stealth else "dynamic",
                                  "upstream_hits": observed, "trap_hits": 0,
                                  "websocket_capture_invalidated": not stealth,
                                  "passive_exact_original": stealth}, sort_keys=True), flush=True)
        finally:
            server.shutdown()
            thread.join(3)
            require(not thread.is_alive(), "fixture server did not stop")
    print(json.dumps({"scoped_pass": True, "operating_egress_verified": False,
                      "fixture_origin": "container-loopback"}), flush=True)


if __name__ == "__main__":
    faulthandler.dump_traceback_later(100, exit=True)
    try:
        main()
    finally:
        faulthandler.cancel_dump_traceback_later()

"""Opt-in local Docker-only synthetic scraper isolation diagnostic.

No provider, host firewall, real credentials or operational network is used.
The CONNECT relay and browser fence have fixture-only target substitutions.
Never use this test topology or its HTTP origin as an operating egress proof.
"""

import faulthandler
import hashlib
import http.client
import ipaddress
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = "sha256:28f003ca4960f6be95baf4f57a3d161e8fbc7f78e1e59c58fb9f0983e7686faa"
BROWSER = "sha256:b0848f85a3a96304ce7c711c6280e25b1d52b0ca1a8c33ff6e9e11c6c014e7f4"
PROFILE = ROOT / "infra/compose/security/chromium-seccomp.json"
PROFILE_SHA = "77b352bf6d10708bea372c0067ad4ba9b45b082746bebc93274648735399f850"
LABEL = "autoaxe.disposable=phase2-scraper-isolation"
PY = "/app/.venv/bin/python"
FIXTURE = "/fixture/phase2_scraper_isolation.py"
TOKEN = b"synthetic-isolation-positive"


def emit(case, **data):
    print(json.dumps({"case": case, **data}, sort_keys=True), flush=True)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def get(host, path="/ok"):
    conn = http.client.HTTPConnection(host, 8080, timeout=2)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return response.status, response.read(4096)
    finally:
        conn.close()


def serve(upstream=None):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.path == "/hits":
                body = json.dumps(hits).encode()
            elif self.path == "/redirect":
                hits.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/trap")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            else:
                hits.append(self.path)
                body = (
                    b"<html><body>fixture</body></html>"
                    if self.path == "/page"
                    else TOKEN
                )
            self.send_response(200)
            self.send_header(
                "Content-Type", "text/html" if self.path == "/page" else "text/plain"
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    if upstream:
        # Exercise the real CONNECT relay's forwarding/rejection implementation.
        # Never use its provider resolver: only the inspected fixture IP is legal.
        import seibro_connect_proxy as relay

        require(ipaddress.ip_address(upstream).is_private, "fixture IP required")
        relay.approved_target = lambda line: (
            line == b"CONNECT allowed.fixture.invalid:443 HTTP/1.1"
        )
        relay.resolve_public = lambda: (socket.AF_INET, (upstream, 8080))
        proxy = relay.Server(("0.0.0.0", 3128), relay.Relay)
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
    with ThreadingHTTPServer(("0.0.0.0", 8080), Handler) as server:
        server.serve_forever()


def worker(gateway, allowed, private):
    from autoaxe_scraper import seibro_browser
    from scrapling.fetchers import DynamicSession

    # Exact container process constraints, not only Compose flags.
    status = dict(
        line.split(":", 1)
        for line in Path("/proc/self/status").read_text().splitlines()
        if ":" in line
    )
    require(os.getuid() == 10003, "worker must be non-root")
    for key in ("CapEff", "CapPrm", "CapBnd", "CapAmb"):
        require(int(status[key], 16) == 0, "capabilities must be absent")
    require(
        status["NoNewPrivs"].strip() == "1" and status["Seccomp"].strip() == "2",
        "sandbox process constraints absent",
    )
    require(not Path("/var/run/docker.sock").exists(), "Docker socket exposed")
    root_mount = next(
        line.split()
        for line in Path("/proc/self/mountinfo").read_text().splitlines()
        if line.split()[4] == "/"
    )
    require("ro" in root_mount[5].split(","), "root mount is not read-only")
    require(
        not any(k.startswith("AUTOAXE_") for k in os.environ),
        "runtime variables inherited",
    )
    try:
        Path("/app/isolation-probe").write_text("must fail")
    except OSError:
        pass
    else:
        raise RuntimeError("worker root filesystem writable")
    Path("/tmp/isolation-probe").write_text("synthetic")
    emit(
        "container_constraints",
        uid=os.getuid(),
        capabilities=0,
        no_new_privileges=True,
        seccomp=True,
        docker_socket=False,
        root_write_denied=True,
        tmp_write=True,
    )

    require(get(gateway) == (200, TOKEN), "allowed control endpoint unavailable")
    for name, addr in (("allowed_upstream", allowed), ("private_standin", private)):
        for target in (addr, "::ffff:" + addr):
            try:
                with socket.create_connection((target, 8080), timeout=2):
                    raise RuntimeError("direct cross-zone connection succeeded")
            except OSError:
                emit("direct_connection_denied", target=name, mapped_ipv6=":" in target)

    # DNS on the separate private zone must not return a usable alias.
    try:
        socket.getaddrinfo("private-standin", 8080)
    except socket.gaierror:
        emit("private_dns_alias_denied")
    else:
        raise RuntimeError("private zone DNS alias visible")

    def connect(authority, expected):
        with socket.create_connection((gateway, 3128), timeout=3) as conn:
            conn.settimeout(3)
            conn.sendall(f"CONNECT {authority} HTTP/1.1\r\n\r\n".encode())
            header = b""
            while not header.endswith(b"\r\n\r\n") and len(header) < 4096:
                part = conn.recv(1)
                require(part, "relay closed before response")
                header += part
            require(
                header.startswith(f"HTTP/1.1 {expected} ".encode()),
                "unexpected relay response",
            )
            if expected == 200:
                conn.sendall(b"GET /ok HTTP/1.0\r\n\r\n")
                body = b""
                while len(body) < 4096:
                    part = conn.recv(4096)
                    if not part:
                        break
                    body += part
                require(TOKEN in body, "allowed relay payload missing")
            emit("relay_result", expected=expected)

    connect("allowed.fixture.invalid:443", 200)
    for authority in (
        "denied.fixture.invalid:443",
        f"{private}:443",
        f"{allowed}:443",
        "allowed.fixture.invalid:80",
        "[::ffff:" + private + "]:443",
    ):
        connect(authority, 403)

    # Actual Chromium/Scrapling context, actual SEIBro routing and WebSocket fence.
    # Only URL identity is substituted for the local synthetic HTTP origin.
    origin = f"http://{gateway}:8080"
    seibro_browser.SOURCE_URL = origin + "/page"
    seibro_browser.allowed_url = lambda url: (
        url
        in {
            origin + "/page",
            origin + "/ok",
            origin + "/redirect",
        }
    )
    with DynamicSession(
        headless=True,
        google_search=False,
        retries=1,
        timeout=5000,
        additional_args={
            "chromium_sandbox": True,
            "service_workers": "block",
            "ignore_https_errors": False,
            "accept_downloads": False,
        },
    ) as session:
        context = session.context
        require(context is not None, "missing browser context")
        page = context.new_page()
        page.goto("chrome://sandbox", timeout=5000)
        lines = {
            " ".join(line.split())
            for line in page.locator("body").inner_text().splitlines()
        }
        require(
            {
                "Layer 1 Sandbox Namespace",
                "PID namespaces Yes",
                "Network namespaces Yes",
                "Seccomp-BPF sandbox Yes",
                "Seccomp-BPF sandbox supports TSYNC Yes",
            }
            <= lines,
            "Chromium sandbox attestation failed",
        )
        emit(
            "chromium_sandbox",
            namespace=True,
            pid_namespace=True,
            network_namespace=True,
            seccomp_bpf=True,
            tsync=True,
        )
        page.close()
        fence = seibro_browser.configure_context(context)
        page = context.new_page()
        emit("browser_stage", stage="navigate")
        page.goto(origin + "/page", wait_until="domcontentloaded", timeout=5000)
        require(
            page.locator("body").inner_text(timeout=5000) == "fixture",
            "allowed browser navigation failed",
        )
        emit("browser_stage", stage="allowed_navigation")

        def probe(path, expected):
            # Do not block the sync Playwright dispatcher on a promise whose
            # intercepted request needs its own Python callback to run.
            page.evaluate(
                """path => {
                window.probeResult = null;
                fetch(path).then(r => r.text()).then(v => window.probeResult = v,
                    () => window.probeResult = 'blocked');
            }""",
                path,
            )
            page.wait_for_function("window.probeResult !== null", timeout=5000)
            require(
                page.evaluate("window.probeResult") == expected,
                "browser fetch mismatch",
            )

        probe("/ok", TOKEN.decode())
        emit("browser_stage", stage="allowed_fetch")
        probe("/trap", "blocked")
        emit("browser_stage", stage="denied_fetch")
        probe("/redirect", "blocked")
        require(fence.failed, "redirect did not fail fence")
        emit("browser_stage", stage="denied_redirect")
        probe("/ok", "blocked")
        page.close()

        # Redirect failure is sticky. Use a fresh fence on a fresh page for the
        # independent WS negative control; the most recently installed routes
        # take precedence. Do not reset the old fence's failure state.
        ws_fence = seibro_browser.configure_context(context)
        page = context.new_page()
        page.goto(origin + "/page", wait_until="domcontentloaded", timeout=5000)
        require(
            not ws_fence.failed and fence.failed, "independent WS fence not healthy"
        )
        probe("/ok", TOKEN.decode())
        # Playwright may synthesize a local open event without ever opening an
        # upstream connection. Do not treat that event as an accepted socket
        # or demand synchronous route.close(), which deadlocked the old handler.
        page.evaluate("""() => {
            window.fixtureSocket = new WebSocket('ws://' + location.host + '/ws-trap');
            window.fixtureSocket.onopen = () => window.fixtureSocket.send('synthetic');
        }""")
        for _ in range(50):
            if ws_fence.failed:
                break
            page.wait_for_timeout(100)
        require(ws_fence.failed, "WebSocket did not invalidate capture")
        probe("/ok", "blocked")
        emit("browser_stage", stage="websocket_invalidated_capture")
        page.close()
    hits = json.loads(get(gateway, "/hits")[1])
    require(
        "/page" in hits and "/ok" in hits and "/redirect" in hits,
        "positive paths missing",
    )
    require(
        "/trap" not in hits and "/ws-trap" not in hits,
        "blocked browser request reached server",
    )
    emit(
        "browser_paths",
        allowed=True,
        unapproved_fetch_denied=True,
        redirect_denied=True,
        websocket_capture_invalidated=True,
        server_trap_hits=0,
    )


def docker(*args, check=True):
    return subprocess.run(
        ["docker", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=90,
        check=check,
    )


def host():
    require(
        os.environ.get("AUTOAXE_P2_ISOLATION_FIXTURE") == "1",
        "explicit fixture opt-in required",
    )
    require(not os.getenv("DOCKER_HOST"), "external Docker host override prohibited")
    endpoint = docker(
        "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"
    ).stdout.strip()
    require(
        endpoint.startswith(("npipe://", "unix://")), "local Docker socket required"
    )
    require(
        hashlib.sha256(PROFILE.read_bytes()).hexdigest() == PROFILE_SHA,
        "seccomp digest mismatch",
    )
    for image in (BACKEND, BROWSER):
        require(
            docker("image", "inspect", image, "--format", "{{.Os}}").stdout.strip()
            == "linux",
            "local Linux image required",
        )
    tag = "p2-isolation-" + secrets.token_hex(5)
    nets = [tag + "-" + n for n in ("control", "upstream", "private")]
    containers = []
    created_nets = []
    flags = [
        "--pull",
        "never",
        "--label",
        LABEL,
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--dns",
        "127.0.0.1",
        "--init",
    ]
    mount = f"type=bind,source={ROOT / 'scripts'},target=/fixture,readonly"

    def start(name, net, *args, alias=None):
        name = tag + "-" + name
        containers.append(name)
        docker(
            "run",
            "-d",
            "--name",
            name,
            "--network",
            net,
            *flags,
            *(["--network-alias", alias] if alias else []),
            "--pids-limit",
            "32",
            "--memory",
            "128m",
            "--cpus",
            "0.5",
            "--mount",
            mount,
            "--entrypoint",
            PY,
            BACKEND,
            FIXTURE,
            "--serve",
            *args,
        )
        return name

    def address(name, net):
        data = json.loads(
            docker(
                "inspect", name, "--format", "{{json .NetworkSettings.Networks}}"
            ).stdout
        )
        result = data[net]["IPAddress"]
        require(
            ipaddress.ip_address(result).is_private, "fixture internal address required"
        )
        return result

    def positive(name):
        # Bounded readiness loop to the fixture's own loopback only.
        code = "import urllib.request; assert urllib.request.urlopen('http://127.0.0.1:8080/ok',timeout=2).read()==b'synthetic-isolation-positive'"
        for _ in range(8):
            if docker("exec", name, PY, "-c", code, check=False).returncode == 0:
                return
        raise RuntimeError("synthetic endpoint readiness failed")

    try:
        for net in nets:
            docker("network", "create", "--internal", "--label", LABEL, net)
            created_nets.append(net)
            require(
                docker(
                    "network", "inspect", net, "--format", "{{.Internal}}"
                ).stdout.strip()
                == "true",
                "network is not internal",
            )
        upstream = start("upstream", nets[1])
        private = start("private", nets[2], alias="private-standin")
        positive(upstream)
        positive(private)
        upstream_ip, private_ip = address(upstream, nets[1]), address(private, nets[2])
        gateway = start("gateway", nets[0], upstream_ip)
        docker("network", "connect", nets[1], gateway)
        positive(gateway)
        emit("synthetic_endpoint_controls", upstream=True, private=True, gateway=True)
        name = tag + "-worker"
        containers.append(name)
        result = docker(
            "run",
            "--name",
            name,
            "--network",
            nets[0],
            *flags,
            "--user",
            "10003:10003",
            "--tmpfs",
            "/tmp:size=256m,mode=1777",
            "--security-opt",
            f"seccomp={PROFILE}",
            "--pids-limit",
            "256",
            "--memory",
            "1g",
            "--cpus",
            "1",
            "--shm-size",
            "128m",
            "--mount",
            mount,
            "--mount",
            f"type=bind,source={ROOT / 'apps/scraper/src'},target=/current-src,readonly",
            "-e",
            "PYTHONPATH=/current-src",
            "--entrypoint",
            PY,
            BROWSER,
            FIXTURE,
            "--worker",
            address(gateway, nets[0]),
            upstream_ip,
            private_ip,
            check=False,
        )
        print(result.stdout, end="", flush=True)
        print(result.stderr, end="", file=sys.stderr, flush=True)
        require(result.returncode == 0, "worker fixture failed")
    finally:
        errors = []
        for name in reversed(containers):
            if (
                docker("container", "inspect", name, check=False).returncode == 0
                and docker("rm", "-f", name, check=False).returncode
            ):
                errors.append(name)
        for net in reversed(created_nets):
            if docker("network", "rm", net, check=False).returncode:
                errors.append(net)
        emit("cleanup", remaining=errors, tag=tag)
        require(not errors, "fixture cleanup failed")
    emit(
        "result",
        scoped_pass=True,
        operating_egress_verified=False,
        absolute_utc_verified=False,
    )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        serve(*sys.argv[2:])
    elif sys.argv[1:2] == ["--worker"]:
        faulthandler.dump_traceback_later(55, exit=True)
        try:
            worker(*sys.argv[2:])
        finally:
            faulthandler.cancel_dump_traceback_later()
    elif not sys.argv[1:]:
        host()
    else:
        raise SystemExit("unexpected arguments")

"""Bounded opt-in real HTTPS browser harness for selected-source fixture tests."""

import base64
import hashlib
import json
import os
import queue
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from starlette.staticfiles import StaticFiles
from test_scrape_broker_mtls import broker_certificates

from autoaxe.entrypoints.api import create_app


@contextmanager
def selection_browser(
    monkeypatch, tmp_path, session, *, label="OIL", script="r15-oil-selection.mjs", stage_timeout=45
):
    web = Path(__file__).resolve().parents[3] / "apps/web"
    assert (web / "dist/index.html").is_file(), "run pnpm --dir apps/web build first"
    ca_file, certfile, keyfile, *_ = broker_certificates(tmp_path)
    cert = x509.load_pem_x509_certificate(certfile.read_bytes())
    spki = base64.b64encode(
        hashlib.sha256(
            cert.public_key().public_bytes(
                serialization.Encoding.DER,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        ).digest()
    ).decode()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"https://127.0.0.1:{sock.getsockname()[1]}"
        monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", origin)
        api = create_app()
        api.mount("/", StaticFiles(directory=web / "dist", html=True))
        server = uvicorn.Server(
            uvicorn.Config(
                api,
                log_level="error",
                access_log=False,
                lifespan="off",
                ssl_certfile=str(certfile),
                ssl_keyfile=str(keyfile),
                timeout_graceful_shutdown=3,
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        proc = None
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.1)
            else:
                pytest.fail("disposable HTTPS server not ready")
            child_env = {k: v for k, v in os.environ.items() if not k.startswith("AUTOAXE_")}
            # The test script's Node-side HTTPS fetch trusts only the disposable
            # fixture CA in addition to its normal roots. No machine trust change.
            if script == "r15-sse-recovery.mjs":
                child_env["NODE_EXTRA_CA_CERTS"] = str(ca_file)
            proc = subprocess.Popen(
                ["node", "tests/" + script],
                cwd=web,
                env=child_env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            assert proc.stdin and proc.stdout and proc.stderr
            output = queue.Queue()
            errors = []

            def read_output():
                for line in proc.stdout:
                    output.put(line.strip())
                output.put(None)

            def read_errors():
                for line in proc.stderr:
                    errors.append(line)

            threading.Thread(target=read_output, daemon=True).start()
            threading.Thread(target=read_errors, daemon=True).start()

            def send(payload):
                proc.stdin.write(json.dumps(payload) + "\n")
                proc.stdin.flush()

            send({"origin": origin, "sid": session, "spki": spki})

            def check(stage, rows, *, invalidations=(), resync=None, refresh=False):
                send(
                    {
                        "stage": stage,
                        "rows": rows,
                        "invalidations": invalidations,
                        "resync": resync,
                        "refresh": refresh,
                    }
                )
                try:
                    result = output.get(timeout=stage_timeout)
                except queue.Empty:
                    pytest.fail(f"{label} browser stage timeout: {stage}")
                assert result == stage, (
                    f"{label} browser {stage}: {result}; {''.join(errors)[:2500]}\n"
                    f"{''.join(errors)[-1500:]}"
                )
                print(f"R15_{label}_BROWSER", stage, flush=True)

            yield check
            proc.stdin.close()
            assert proc.wait(timeout=15) == 0, f"{label} browser exit failed"
        finally:
            if proc is not None and proc.poll() is None:
                if proc.stdin and not proc.stdin.closed:
                    proc.stdin.close()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait(timeout=10)
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()

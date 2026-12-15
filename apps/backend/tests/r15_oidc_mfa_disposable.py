"""Opt-in actual Keycloak MFA/JWKS -> current BFF -> disposable PostgreSQL.

Uses only pinned local images, an internal disposable Docker network and
temporary synthetic identity. No published ports, provider/operating identity,
new downloads, host trust changes or qualified-clock acceptance claims.
The BFF HTTP boundary is in-process ASGI, not the deployed public edge.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from r15_linux_pool_benchmark import IMAGE, PG, WHEEL, verified_wheel

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "apps/backend"
KEYCLOAK = (
    "quay.io/keycloak/keycloak@sha256:"
    "9409c59bdfb65dbffa20b11e6f18b8abb9281d480c7ca402f51ed3d5977e6007"
)
ISSUER = "https://idp.example.test/realms/phase2"
ORIGIN = "https://autoaxe.example.test"
SUBJECT = "4e392e04-a3b5-4b57-9c20-eeb2f0000051"
CALLBACK = ORIGIN + "/api/v1/auth/callback"
AUTH = "/api/v1/auth/"
STAGE = "initial"


def stage(name):
    global STAGE
    STAGE = name
    print("R15_OIDC_MFA_STAGE", name, flush=True)


def docker(*args, **kwargs):
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=kwargs.pop("timeout", 30),
        check=kwargs.pop("check", True),
        **kwargs,
    )


def host():
    for image in (IMAGE, PG, KEYCLOAK):
        print(docker("image", "inspect", image, "--format", "{{.Id}}").stdout.strip())
    print("R15_OIDC_MFA_LOCKED_WHEEL", json.dumps(verified_wheel()), flush=True)
    sys.path.insert(0, str(ROOT / "scripts"))
    from phase2_identity_smoke import prepare

    tag = "r15-oidc-mfa-" + secrets.token_hex(5)
    network, pg, idp, runner = (tag + "-" + s for s in ("net", "pg", "idp", "runner"))
    folder = ROOT / ".phase0-cache" / tag
    folder.mkdir(parents=True, exist_ok=False)
    created = []
    network_created = False
    try:
        values = {}
        password, _ = prepare(folder, values)
        # The legacy Keycloak OTP credential representation without a
        # secretEncoding field stores raw UTF-8, not authenticator Base32.
        otp_secret = secrets.token_urlsafe(20)
        realm_file = folder / "idp/realm.json"
        realm = json.loads(realm_file.read_text(encoding="utf-8"))
        realm["otpPolicyType"] = "totp"
        realm["otpPolicyAlgorithm"] = "HmacSHA1"
        realm["otpPolicyDigits"] = 6
        realm["otpPolicyPeriod"] = 30
        realm["otpPolicyLookAheadWindow"] = 1
        realm["users"][0]["credentials"].append(
            {
                "type": "otp",
                "userLabel": "disposable TOTP",
                "secretData": json.dumps({"value": otp_secret}),
                "credentialData": json.dumps(
                    {
                        "subType": "totp",
                        "digits": 6,
                        "counter": 0,
                        "period": 30,
                        "algorithm": "HmacSHA1",
                    }
                ),
            }
        )
        realm_file.write_text(json.dumps(realm), encoding="utf-8")
        docker("network", "create", "--internal", network)
        network_created = True
        assert (
            docker("network", "inspect", network, "--format", "{{.Internal}}").stdout.strip()
            == "true"
        )
        db_password = secrets.token_urlsafe(32)
        env = {k: v for k, v in os.environ.items() if not k.startswith("AUTOAXE_")}
        env["POSTGRES_PASSWORD"] = db_password
        created.append(pg)
        docker(
            "run",
            "-d",
            "--pull",
            "never",
            "--name",
            pg,
            "--network",
            network,
            "--network-alias",
            "fixture-pg",
            "-e",
            "POSTGRES_PASSWORD",
            "-e",
            "POSTGRES_USER=fixture_admin",
            "-e",
            "POSTGRES_DB=postgres",
            PG,
            env=env,
        )
        created.append(idp)
        docker(
            "run",
            "-d",
            "--pull",
            "never",
            "--name",
            idp,
            "--network",
            network,
            "--network-alias",
            "idp.example.test",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--memory",
            "1g",
            "--mount",
            f"type=bind,source={folder / 'idp'},target=/run/idp,readonly",
            "--mount",
            f"type=bind,source={realm_file},target=/opt/keycloak/data/import/realm.json,readonly",
            KEYCLOAK,
            "start-dev",
            "--import-realm",
            "--hostname=https://idp.example.test",
            "--http-enabled=false",
            "--https-port=443",
            "--https-certificate-file=/run/idp/tls.pem",
            "--https-certificate-key-file=/run/idp/tls.key",
            timeout=60,
        )
        for name in (pg, idp):
            assert docker("port", name).stdout.strip() == ""
        for _ in range(60):
            if (
                docker(
                    "exec",
                    pg,
                    "pg_isready",
                    "-h",
                    "127.0.0.1",
                    "-U",
                    "fixture_admin",
                    "-d",
                    "postgres",
                    check=False,
                    timeout=5,
                ).returncode
                == 0
            ):
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("disposable PG not ready")
        stage("PRIVATE_FIXTURE_READY")
        created.append(runner)
        result = docker(
            "run",
            "--rm",
            "-i",
            "--pull",
            "never",
            "--name",
            runner,
            "--network",
            network,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--mount",
            f"type=bind,source={BACKEND},target=/fixture/backend,readonly",
            "--mount",
            f"type=bind,source={folder / 'identity-ca'},target=/run/identity-ca,readonly",
            "-e",
            f"PYTHONPATH=/fixture/backend/src:/fixture/backend/{WHEEL.as_posix()}",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "--entrypoint",
            "/app/.venv/bin/python",
            IMAGE,
            "/fixture/backend/tests/r15_oidc_mfa_disposable.py",
            "--worker",
            input=json.dumps(
                {
                    "password": password,
                    "otp_secret": otp_secret,
                    "client_secret": values["AUTOAXE_OIDC_CLIENT_SECRET"],
                    "db_password": db_password,
                }
            ),
            check=False,
            timeout=360,
        )
        # Never print raw subprocess output or traceback (identity secrets).
        for line in result.stdout.splitlines():
            if line.startswith(
                ("R15_OIDC_MFA_STAGE ", "R15_OIDC_MFA_FAILURE ", "R15_OIDC_MFA_READINESS ")
            ):
                print(line, flush=True)
        if result.returncode:
            diagnostic = docker("logs", "--tail", "150", idp, check=False)
            raw = (diagnostic.stdout + diagnostic.stderr).lower()
            print(
                "R15_OIDC_MFA_IDP_DIAGNOSTIC",
                json.dumps(
                    {
                        "running_listener_reported": "listening on:" in raw,
                        "error_reported": "error" in raw,
                        "import_reported": "import" in raw,
                        "permission_denied": "permission denied" in raw,
                        "bind_failure": "address already in use" in raw or "failed to bind" in raw,
                        "startup_failure": "failed to start" in raw,
                        "otp_error": "otp" in raw and "error" in raw,
                    }
                ),
                flush=True,
            )
            raise RuntimeError("disposable identity worker failed")
        assert "R15_OIDC_MFA_STAGE VERIFIED" in result.stdout
    finally:
        for name in reversed(created):
            docker("rm", "-f", "-v", name, check=False)
        if network_created:
            docker("network", "rm", network, check=False)
        shutil.rmtree(folder)
        assert not folder.exists()
        assert not any(docker("inspect", name, check=False).returncode == 0 for name in created)
        if network_created:
            assert docker("network", "inspect", network, check=False).returncode != 0
        stage("CLEANED")


class Form(HTMLParser):
    def __init__(self, target):
        super().__init__()
        self.target = target
        self.action = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form" and attrs.get("id") == self.target:
            self.action = attrs.get("action")


def action(response, form_id):
    assert response.status_code == 200, "expected IdP authentication form"
    form = Form(form_id)
    form.feed(response.text)
    assert form.action and form.action.startswith(ISSUER + "/"), "wrong IdP form"
    return form.action


def totp(secret, counter):
    signature = hmac.new(secret.encode("ascii"), counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = signature[-1] & 15
    code = int.from_bytes(signature[offset : offset + 4], "big") & 0x7FFFFFFF
    return f"{code % 1000000:06d}"


@contextmanager
def loopback_api(app):
    import uvicorn

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                log_level="error",
                access_log=False,
                timeout_graceful_shutdown=5,
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("loopback API not ready")
            yield origin
        finally:
            server.should_exit = True
            thread.join(timeout=12)
            assert not thread.is_alive()


def assert_revocation_stream(app, cookie, revoke):
    import httpx

    path = "/api/v1/dashboard/authorized/stream"
    headers = {"Cookie": "__Host-autoaxe-sid=" + cookie}
    with loopback_api(app) as origin, httpx.Client(trust_env=False, timeout=20) as client:
        with client.stream("GET", origin + path, headers=headers) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            lines = response.iter_lines()
            assert next(lines) == "event: ready"
            # Drain the ready frame before changing authority.
            for line in lines:
                if not line:
                    break
            revoke()
            received = []
            for line in lines:
                received.append(line)
                if len(received) > 24:
                    raise AssertionError("missing terminal authorization resync")
            assert "event: resync" in received
            assert any('"reason":"authority_unavailable"' in line for line in received)
        assert client.get(origin + path, headers=headers).status_code == 401
        stage("ACTUAL_MFA_SESSION_SSE_REVOKED")


def worker():
    import httpx
    import psycopg
    from fastapi.testclient import TestClient

    from autoaxe.entrypoints import auth
    from autoaxe.entrypoints.api import create_app
    from autoaxe.infrastructure.db_bootstrap import provision
    from autoaxe.infrastructure.sessions import digest

    credentials = json.load(sys.stdin)
    for name in tuple(os.environ):
        if name.startswith("AUTOAXE_"):
            del os.environ[name]
    os.environ["AUTOAXE_DISPOSABLE_DB"] = "true"
    admin = psycopg.conninfo.make_conninfo(
        host="fixture-pg",
        dbname="postgres",
        user="fixture_admin",
        password=credentials["db_password"],
        connect_timeout=5,
    )
    passwords = provision(admin, Path("/fixture/backend/alembic.ini"))
    subject = ISSUER + "|" + SUBJECT
    with psycopg.connect(admin, dbname="autoaxe_app") as conn:
        conn.execute(
            "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
            "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
            (subject,),
        )

    def dsn(db, suffix):
        role = db + "_" + suffix
        return psycopg.conninfo.make_conninfo(
            host="fixture-pg",
            dbname=db,
            user=role,
            password=passwords[role],
            connect_timeout=5,
        )

    os.environ.update(
        {
            "AUTOAXE_OIDC_ISSUER": ISSUER,
            "AUTOAXE_OIDC_CLIENT_ID": "fixture-only",
            "AUTOAXE_OIDC_REDIRECT_URI": CALLBACK,
            "AUTOAXE_OIDC_CLIENT_SECRET": credentials["client_secret"],
            "AUTOAXE_SESSION_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
            "AUTOAXE_PUBLIC_ORIGIN": ORIGIN,
            "AUTOAXE_OWNER_SUBJECT_REF": subject,
            "AUTOAXE_OIDC_CA_FILE": "/run/identity-ca/ca.pem",
            "AUTOAXE_APP_RUNTIME_DSN": dsn("autoaxe_app", "runtime"),
            "AUTOAXE_MARKET_READ_DSN": dsn("autoaxe_market", "read"),
        }
    )
    stage("CURRENT_PG_PROVISIONED")
    # Observe actual token endpoint invocations; do not replace transport/response.
    token_calls = []
    real_client = auth._client

    def client():
        instance = real_client()
        instance.event_hooks["request"].append(
            lambda request: (
                token_calls.append(True)
                if request.url.path.endswith("/protocol/openid-connect/token")
                else None
            )
        )
        return instance

    auth._client = client
    trust = ssl.create_default_context(cafile=os.environ["AUTOAXE_OIDC_CA_FILE"])
    with httpx.Client(verify=trust, trust_env=False, follow_redirects=False, timeout=10) as browser:
        attempts = {}
        for _ in range(90):
            try:
                ready = browser.get(ISSUER + "/.well-known/openid-configuration")
                if ready.status_code == 200:
                    assert ready.json()["issuer"] == ISSUER
                    break
                kind = "http_" + str(ready.status_code)
            except httpx.TransportError as exc:
                kind = type(exc).__name__
                if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                    kind += "_certificate_verify_failed"
                elif "Connection refused" in str(exc):
                    kind += "_connection_refused"
                elif "Name or service not known" in str(exc):
                    kind += "_dns"
            attempts[kind] = attempts.get(kind, 0) + 1
            time.sleep(1)
        else:
            print("R15_OIDC_MFA_READINESS", json.dumps(attempts), flush=True)
            raise RuntimeError("disposable Keycloak not ready")
        stage("ACTUAL_IDP_TLS_READY")
        with TestClient(create_app(), base_url=ORIGIN, follow_redirects=False) as api:

            def begin():
                response = api.get(AUTH + "login")
                assert response.status_code == 302
                target = response.headers["location"]
                assert target.startswith(ISSUER + "/")
                params = parse_qs(urlsplit(target).query)
                assert params["code_challenge_method"] == ["S256"]
                return target, params["state"][0]

            def consumed(state):
                with psycopg.connect(admin, dbname="autoaxe_app") as conn:
                    return conn.execute(
                        "SELECT consumed_at IS NOT NULL FROM identity.oidc_states "
                        "WHERE state_hash=%s",
                        (digest(state),),
                    ).fetchone() == (True,)

            # Real token endpoint rejects this fake code. The state must remain
            # consumed after the failed HTTP callback, and never exchange twice.
            _, state = begin()
            invalid = {"code": "invalid-fixture-code", "state": state}
            assert api.get(AUTH + "callback", params=invalid).status_code == 403
            assert consumed(state) and len(token_calls) == 1
            assert api.get(AUTH + "callback", params=invalid).status_code == 403
            assert len(token_calls) == 1
            stage("FAILED_EXCHANGE_STATE_CONSUMED")
            _, state = begin()
            with psycopg.connect(admin, dbname="autoaxe_app") as conn:
                conn.execute(
                    "UPDATE identity.oidc_states SET expires_at=clock_timestamp()-interval '1 day' "
                    "WHERE state_hash=%s",
                    (digest(state),),
                )
            assert (
                api.get(AUTH + "callback", params={"code": "invalid", "state": state}).status_code
                == 403
            )
            assert len(token_calls) == 1
            stage("EXPIRED_STATE_DENIED")
            target, state = begin()
            login_page = browser.get(target)
            otp_page = browser.post(
                action(login_page, "kc-form-login"),
                data={"username": "fixture-owner", "password": credentials["password"]},
            )
            otp_action = action(otp_page, "kc-otp-login-form")
            assert api.get(AUTH + "session").status_code == 401
            stage("PASSWORD_ALONE_DENIED")
            counter = int(time.time()) // 30
            valid = {totp(credentials["otp_secret"], counter + n) for n in range(-2, 3)}
            wrong = next(f"{n:06d}" for n in range(10) if f"{n:06d}" not in valid)
            denied = browser.post(otp_action, data={"otp": wrong})
            otp_action = action(denied, "kc-otp-login-form")
            assert api.get(AUTH + "session").status_code == 401
            stage("WRONG_OTP_DENIED")
            accepted = browser.post(
                otp_action,
                data={"otp": totp(credentials["otp_secret"], int(time.time()) // 30)},
            )
            assert accepted.status_code == 302
            stage("CORRECT_OTP_ACCEPTED")
            callback = accepted.headers["location"]
            assert callback.startswith(CALLBACK + "?")
            assert parse_qs(urlsplit(callback).query)["state"] == [state]
            response = api.get(callback)
            assert response.status_code == 303
            assert consumed(state)
            cookies = response.headers.get_list("set-cookie")
            assert any(
                auth.SESSION_COOKIE + "=" in cookie
                and "httponly" in cookie.lower()
                and "secure" in cookie.lower()
                and "path=/" in cookie.lower()
                for cookie in cookies
            )
            assert api.get(AUTH + "session").status_code == 200
            assert api.get("/api/v1/dashboard/authorized/snapshot").status_code == 200
            first = api.cookies.get(auth.SESSION_COOKIE)
            assert first and len(token_calls) == 2
            with psycopg.connect(admin, dbname="autoaxe_app") as conn:
                row = conn.execute(
                    "SELECT subject_ref,issuer,created_at,idle_expires_at,absolute_expires_at "
                    "FROM identity.web_sessions WHERE session_hash=%s",
                    (digest(first),),
                ).fetchone()
                assert row and row[:2] == (subject, ISSUER)
                assert row[2] < row[3] <= row[4] <= row[2] + timedelta(hours=12)
            stage("ACTUAL_MFA_SIGNED_SESSION")

            # A second code uses the same actual IdP SSO session; it is not a
            # second independent MFA challenge. Both BFF sessions are distinct.
            target, _ = begin()
            sso = browser.get(target)
            assert sso.status_code == 302 and sso.headers["location"].startswith(CALLBACK + "?")
            assert api.get(sso.headers["location"]).status_code == 303
            second = api.cookies.get(auth.SESSION_COOKIE)
            assert second and second != first
            with psycopg.connect(admin, dbname="autoaxe_app") as conn:
                conn.execute(
                    "UPDATE identity.web_sessions SET "
                    "idle_expires_at=clock_timestamp()-interval '1 day', "
                    "absolute_expires_at=clock_timestamp()-interval '1 day' WHERE session_hash=%s",
                    (digest(first),),
                )
            assert (
                api.get(
                    AUTH + "session", headers={"Cookie": auth.SESSION_COOKIE + "=" + first}
                ).status_code
                == 401
            )
            assert api.get(AUTH + "session").status_code == 200
            stage("REAL_SESSION_FIXTURE_EXPIRY_DENIED")

            def revoke_grant():
                with psycopg.connect(admin, dbname="autoaxe_app") as conn:
                    conn.execute(
                        "UPDATE identity.user_grants SET revoked_at=clock_timestamp(),"
                        "auth_version=auth_version+1 WHERE subject_ref=%s",
                        (subject,),
                    )

            # Socket-level SSE within the disposable runner; no port published.
            assert_revocation_stream(create_app(), second, revoke_grant)
            assert api.get(AUTH + "session").status_code == 401
            assert api.get("/api/v1/dashboard/authorized/snapshot").status_code == 401
            target, state = begin()
            sso = browser.get(target)
            assert sso.status_code == 302 and sso.headers["location"].startswith(CALLBACK + "?")
            assert api.get(sso.headers["location"]).status_code == 403
            assert consumed(state)
            stage("REVOKED_GRANT_REJECTS_SSO")
    stage("VERIFIED")


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        try:
            worker()
        except Exception as exc:
            frames = traceback.extract_tb(exc.__traceback__)
            local = [
                frame.lineno for frame in frames if Path(frame.filename).name == Path(__file__).name
            ]
            print("R15_OIDC_MFA_FAILURE", STAGE, type(exc).__name__, local, flush=True)
            sys.exit(1)
    elif not sys.argv[1:] and os.getenv("AUTOAXE_R15_OIDC_MFA") == "1":
        host()
    else:
        sys.exit("explicit AUTOAXE_R15_OIDC_MFA=1 required")

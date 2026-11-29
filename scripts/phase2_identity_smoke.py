"""Disposable real Keycloak/Caddy HTTPS integration, never a deployment."""

import json
import re
import secrets
import time
from datetime import UTC, datetime, timedelta

from phase2_ops import ROOT

KEYCLOAK = "quay.io/keycloak/keycloak@sha256:9409c59bdfb65dbffa20b11e6f18b8abb9281d480c7ca402f51ed3d5977e6007"
CADDY = "caddy@sha256:4c6e91c6ed0e2fa03efd5b44747b625fec79bc9cd06ac5235a779726618e530d"
HOST = "autoaxe.example.test"
IDP = "idp.example.test"
SUBJECT = "4e392e04-a3b5-4b57-9c20-eeb2f0000051"
ISSUER = "https://" + IDP + "/realms/phase2"
ORIGIN = "https://" + HOST

# Run on the isolated edge network, with a fixture-only CA. No disabled TLS
# verification, no preconstructed session or forged token.
CLIENT = r"""
import json, sys, ssl
from html.parser import HTMLParser
from urllib.parse import urlsplit, parse_qs
import httpx
origin = "https://autoaxe.example.test"
issuer = "https://idp.example.test/realms/phase2"
password = sys.stdin.read().strip()
class Form(HTMLParser):
    action = None
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form" and attrs.get("id") == "kc-form-login":
            self.action = attrs.get("action")
with httpx.Client(verify=ssl.create_default_context(cafile="/run/ca/ca.pem"),
                  trust_env=False, follow_redirects=False, timeout=15) as c:
    def login():
        r = c.get(origin+"/api/v1/auth/login")
        assert r.status_code == 302
        assert "secure" in r.headers["set-cookie"].lower()
        target = r.headers["location"]
        u = urlsplit(target)
        assert u.scheme == "https" and u.netloc == "idp.example.test"
        assert target.startswith(issuer+"/")
        params = parse_qs(u.query)
        assert params["code_challenge_method"] == ["S256"]
        r = c.get(target)
        assert r.status_code == 200
        form = Form()
        form.feed(r.text)
        assert form.action and form.action.startswith(issuer+"/")
        r = c.post(form.action, data={"username":"fixture-owner", "password":password})
        assert r.status_code == 302, "Keycloak login did not redirect"
        callback = r.headers["location"]
        assert callback.startswith(origin+"/api/v1/auth/callback?")
        r = c.get(origin+"/api/v1/auth/callback", params={"code":"invalid","state":"invalid"})
        assert r.status_code == 403
        r = c.get(callback)
        assert r.status_code == 303, "BFF callback failed"
        cookies = r.headers.get_list("set-cookie")
        assert any("__Host-autoaxe-sid=" in h and "secure" in h.lower()
                   and "httponly" in h.lower() and "path=/" in h.lower()
                   for h in cookies)
        assert c.get(origin+"/api/v1/auth/session").json()["meta"]["authenticated"]
        assert c.get(callback).status_code == 403
        return c.cookies.get("__Host-autoaxe-sid")
    assert c.get(origin+"/api/v1/system/health").status_code == 200
    assert c.get(origin+"/").status_code == 200
    assert c.get(origin+"/internal/v1/scrape/jobs/claim").status_code == 404
    assert c.get(origin+"/api/v1/auth/session").status_code == 401
    assert c.get(origin+"/api/v1/auth/session", headers={"X-Forwarded-User":"fixture-owner",
           "X-Client-Certificate":"fake"}).status_code == 401
    sid = login()
    csrf = c.cookies.get("__Host-autoaxe-csrf")
    assert c.post(origin+"/api/v1/auth/logout", headers={"Origin":"https://foreign.example.test",
                  "X-CSRF-Token":csrf}).status_code == 403
    assert c.post(origin+"/api/v1/auth/logout", headers={"Origin":origin}).status_code == 403
    assert c.post(origin+"/api/v1/auth/logout", headers={"Origin":origin,
                  "X-CSRF-Token":csrf}).status_code == 204
    assert c.get(origin+"/api/v1/auth/session",
                 headers={"Cookie":"__Host-autoaxe-sid="+sid}).status_code == 401
    # Reuse the actual IdP SSO session to get a second OIDC code.
    r = c.get(origin+"/api/v1/auth/login")
    assert r.status_code == 302
    target = r.headers["location"]
    assert target.startswith(issuer+"/")
    r = c.get(target)
    assert r.status_code == 302
    assert r.headers["location"].startswith(origin+"/api/v1/auth/callback?")
    assert c.get(r.headers["location"]).status_code == 303
    assert c.get(origin+"/api/v1/dashboard/authorized/snapshot").status_code == 200
    print(json.dumps(c.cookies.get("__Host-autoaxe-sid")))
"""


def prepare(root, values):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    password = secrets.token_urlsafe(32)
    client_secret = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "offline identity smoke CA")]
    )

    def builder(name, key):
        return (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(ca_name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(hours=2))
        )

    ca = (
        builder(ca_name, ca_key)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    trust = root / "identity-ca"
    trust.mkdir()
    (trust / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    for host, name in ((HOST, "edge"), (IDP, "idp")):
        directory = root / name
        directory.mkdir()
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cert = builder(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]), key)
        cert = cert.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False
        )
        cert = cert.add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        cert = cert.sign(ca_key, hashes.SHA256())
        (directory / "tls.pem").write_bytes(
            cert.public_bytes(serialization.Encoding.PEM)
        )
        (directory / "tls.key").write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
    realm = {
        "realm": "phase2",
        "enabled": True,
        "sslRequired": "all",
        "registrationAllowed": False,
        "resetPasswordAllowed": False,
        "accessTokenLifespan": 1800,
        "clients": [
            {
                "clientId": "fixture-only",
                "enabled": True,
                "protocol": "openid-connect",
                "publicClient": False,
                "secret": client_secret,
                "standardFlowEnabled": True,
                "directAccessGrantsEnabled": False,
                "serviceAccountsEnabled": False,
                "redirectUris": [ORIGIN + "/api/v1/auth/callback"],
                "attributes": {"pkce.code.challenge.method": "S256"},
            }
        ],
        "users": [
            {
                "id": SUBJECT,
                "username": "fixture-owner",
                "enabled": True,
                "firstName": "Fixture",
                "lastName": "Owner",
                "email": "owner@example.test",
                "emailVerified": True,
                "credentials": [
                    {"type": "password", "value": password, "temporary": False}
                ],
            }
        ],
    }
    (root / "idp" / "realm.json").write_text(json.dumps(realm), encoding="utf-8")
    caddy = (ROOT / "infra/caddy/Caddyfile.example").read_text(encoding="utf-8")
    caddy = caddy.replace(
        "{$AUTOAXE_PUBLIC_HOST} {",
        HOST + " {\n  tls /run/edge/tls.pem /run/edge/tls.key",
    )
    (root / "edge" / "Caddyfile").write_text(
        "{\n  admin off\n  auto_https disable_redirects\n}\n" + caddy, encoding="utf-8"
    )
    override = root / "identity-override.json"
    override.write_text(
        json.dumps(
            {
                "services": {
                    "api": {
                        "environment": {
                            "AUTOAXE_OIDC_CA_FILE": "/run/identity-ca/ca.pem"
                        },
                        "volumes": [
                            {
                                "type": "bind",
                                "source": trust.as_posix(),
                                "target": "/run/identity-ca",
                                "read_only": True,
                                "bind": {"create_host_path": False},
                            }
                        ],
                    },
                    "web": {
                        "environment": {
                            "NODE_EXTRA_CA_CERTS": "/run/identity-ca/ca.pem"
                        },
                        "volumes": [
                            {
                                "type": "bind",
                                "source": trust.as_posix(),
                                "target": "/run/identity-ca",
                                "read_only": True,
                                "bind": {"create_host_path": False},
                            }
                        ],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    values.update(
        {
            "AUTOAXE_OWNER_SUBJECT_REF": ISSUER + "|" + SUBJECT,
            "AUTOAXE_OIDC_CLIENT_SECRET": client_secret,
        }
    )
    return password, override


def start(run, project, root, networks, compose, backend, password):
    idp, edge = project + "-keycloak", project + "-caddy"
    run(
        [
            "docker",
            "run",
            "--rm",
            "-d",
            "--name",
            idp,
            "--network",
            networks["identity"],
            "--network-alias",
            IDP,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--memory",
            "1g",
            "--mount",
            f"type=bind,source={root / 'idp'},target=/run/idp,readonly",
            "--mount",
            f"type=bind,source={root / 'idp' / 'realm.json'},target=/opt/keycloak/data/import/realm.json,readonly",
            KEYCLOAK,
            "start-dev",
            "--import-realm",
            "--hostname=" + "https://" + IDP,
            "--http-enabled=false",
            "--https-port=443",
            "--https-certificate-file=/run/idp/tls.pem",
            "--https-certificate-key-file=/run/idp/tls.key",
        ],
        timeout=120,
        label="Keycloak fixture",
    )
    run(["docker", "network", "connect", "--alias", IDP, networks["edge"], idp])
    run(
        [
            "docker",
            "run",
            "--rm",
            "-d",
            "--name",
            edge,
            "--network",
            networks["app"],
            "--network-alias",
            HOST,
            "--cap-drop",
            "ALL",
            "--cap-add",
            "NET_BIND_SERVICE",
            "--security-opt",
            "no-new-privileges:true",
            "--mount",
            f"type=bind,source={root / 'edge'},target=/run/edge,readonly",
            CADDY,
            "caddy",
            "run",
            "--config",
            "/run/edge/Caddyfile",
            "--adapter",
            "caddyfile",
        ],
        label="Caddy fixture",
    )
    run(
        ["docker", "network", "connect", "--alias", HOST, networks["edge"], edge],
        label="Caddy edge network",
    )
    run(
        compose + ["up", "-d", "--no-deps", "--wait", "api", "web"],
        timeout=120,
        label="API with offline identity trust",
    )
    probe = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--network",
        networks["edge"],
        "--mount",
        f"type=bind,source={root / 'identity-ca'},target=/run/ca,readonly",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        backend,
        "/app/.venv/bin/python",
        "-c",
    ]
    for _ in range(30):
        ready = run(
            probe
            + [
                "import httpx,ssl; c=httpx.Client(verify=ssl.create_default_context(cafile='/run/ca/ca.pem'),trust_env=False,timeout=3); assert c.get('"
                + ISSUER
                + "/.well-known/openid-configuration').json()['issuer']=='"
                + ISSUER
                + "'; assert c.get('"
                + ORIGIN
                + "/api/v1/system/health').status_code==200"
            ],
            check=False,
            timeout=15,
        )
        if ready.returncode == 0:
            break
        time.sleep(2)
    else:
        raise RuntimeError("real Keycloak/Caddy not ready")
    print("Real Keycloak discovery and Caddy HTTPS verified", flush=True)
    result = run(
        probe + [CLIENT],
        data=password,
        timeout=90,
        check=False,
        label="real OIDC login/logout",
    )
    if result.returncode:
        lines = re.findall(r'File "<string>", line (\d+)', result.stderr)
        print(
            "OIDC client check failed at fixture lines: " + ",".join(lines), flush=True
        )
        raise RuntimeError("real OIDC login/logout failed")
    print(
        "OIDC PKCE, signed identity, HTTPS cookies, CSRF and logout verified",
        flush=True,
    )
    return json.loads(result.stdout)

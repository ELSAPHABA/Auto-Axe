"""Reject invalid OIDC input without a 500 or an exposed provider payload."""

import base64
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from autoaxe.application.oidc import OIDCConfig, finish
from autoaxe.entrypoints import auth
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.sessions import authorize, digest

ISSUER = "https://identity.example.test/realms/fixture"
ORIGIN = "https://app.example.test"
KEY = bytes(32)  # fixed synthetic test key only
STATE = "fixture-state"
NONCE = "fixture-nonce"


@pytest.fixture
def config(monkeypatch):
    values = {
        "AUTOAXE_OIDC_ISSUER": ISSUER,
        "AUTOAXE_PUBLIC_ORIGIN": ORIGIN,
        "AUTOAXE_OIDC_CLIENT_ID": "fixture",
        "AUTOAXE_OIDC_REDIRECT_URI": ORIGIN + "/api/v1/auth/callback",
        "AUTOAXE_SESSION_KEY": base64.urlsafe_b64encode(KEY).decode(),
        "AUTOAXE_APP_RUNTIME_DSN": "fixture-only",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return OIDCConfig(ISSUER, "fixture", values["AUTOAXE_OIDC_REDIRECT_URI"], KEY)


@pytest.mark.parametrize(
    "failure",
    [
        jwt.ExpiredSignatureError,
        jwt.InvalidAudienceError,
        jwt.InvalidSignatureError,
        jwt.DecodeError,
    ],
)
def test_callback_invalid_token_is_bounded_403(config, monkeypatch, failure):
    @contextmanager
    def connection(*args, **kwargs):
        yield object()

    def invalid(*args):
        raise failure("private provider exception body")

    monkeypatch.setattr(auth.psycopg, "connect", connection)
    monkeypatch.setattr(auth, "discover", lambda *_: {})
    monkeypatch.setattr(auth, "finish", invalid)
    with TestClient(create_app(), base_url=ORIGIN, raise_server_exceptions=False) as client:
        client.cookies.set(auth.STATE_COOKIE, STATE)
        result = client.get("/api/v1/auth/callback", params={"code": "test", "state": STATE})
    assert result.status_code == 403
    assert "private provider" not in result.text
    assert auth.SESSION_COOKIE not in result.headers.get("set-cookie", "")


def test_nonascii_callback_state_never_calls_provider(config, monkeypatch):
    def unexpected():
        pytest.fail("invalid browser state must not reach provider")

    monkeypatch.setattr(auth, "_client", unexpected)
    with TestClient(create_app(), base_url=ORIGIN, raise_server_exceptions=False) as client:
        client.cookies.set(auth.STATE_COOKIE, STATE)
        result = client.get("/api/v1/auth/callback", params={"code": "test", "state": "한"})
    assert result.status_code == 403


def test_nonascii_session_rejected_without_hash_or_database_lookup():
    class Connection:
        def execute(self, sql):
            assert sql == "SELECT current_database(),current_user"
            return SimpleNamespace(fetchone=lambda: ("autoaxe_app", "autoaxe_app_runtime"))

    with pytest.raises(PermissionError):
        authorize(Connection(), "한")


@pytest.mark.parametrize(
    "kind", ["malformed_jwks", "malformed_key", "nonce", "wrong_aud", "expired", "bad_signature"]
)
def test_finish_rejects_actual_jwt_or_key_payload(config, kind):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key = jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key(), as_dict=True)
    key["kid"] = "fixture-key"
    now = datetime.now(UTC)
    payload = {
        "iss": ISSUER,
        "aud": config.client_id,
        "sub": "fixture-user",
        "iat": now - timedelta(minutes=2),
        "exp": now + timedelta(minutes=2),
        "nonce": NONCE,
    }
    if kind == "nonce":
        payload["nonce"] = "한"
    if kind == "wrong_aud":
        payload["aud"] = "not-this-client"
    if kind == "expired":
        payload["exp"] = now - timedelta(seconds=60)
    signer = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        if kind == "bad_signature"
        else private
    )
    token = jwt.encode(payload, signer, algorithm="RS256", headers={"kid": "fixture-key"})
    keys = [key]
    if kind == "malformed_jwks":
        keys = None
    elif kind == "malformed_key":
        keys = [None]
    metadata = {"token_endpoint": ISSUER + "/token", "jwks_uri": ISSUER + "/jwks"}
    iv = bytes(12)
    encrypted = iv + AESGCM(KEY).encrypt(iv, b"test-verifier", None)

    class Connection:
        @contextmanager
        def transaction(self):
            yield

        def execute(self, sql, *_):
            if sql.startswith("SELECT"):
                return SimpleNamespace(fetchone=lambda: (digest(NONCE), encrypted))
            assert sql.startswith("UPDATE identity.oidc_states")
            return None

    def provider(request):
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"id_token": token})
        assert request.url.path.endswith("/jwks")
        return httpx.Response(200, json={"keys": keys})

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        with pytest.raises(PermissionError):
            finish(Connection(), config, metadata, client, "fixture-code", STATE)

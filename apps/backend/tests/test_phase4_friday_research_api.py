"""Owner BFF route on the actual ASGI app; only the isolated identity database is doubled."""

import hashlib
import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from autoaxe.adapters import friday_research_api as report
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.auth import SESSION_COOKIE
from autoaxe.infrastructure.sessions import digest

PATH = "/api/v1/dashboard/authorized/friday-research-report"
SID = "opaque-synthetic-session"
COOKIE = {"Cookie": f"{SESSION_COOKIE}={SID}"}
NOW = datetime(2025, 5, 5, 13, 30, tzinfo=UTC)
GOLDEN = "89a1710f7776c9f2f7b296565023a323a166e730ffac30126cb763b3bccec7b3"


class IdentityDatabase:
    """SQL-shaped fixture exercising real session grant checks, not an always-authorize stub."""

    def __init__(self):
        self.calls = []
        self.connections = []
        self.principal = ("autoaxe_app", "autoaxe_app_runtime")
        self.record = dict(
            subject_ref="fixture-owner",
            role="viewer",
            scopes=["indicators:read"],
            auth_version=4,
            current_version=4,
            revoked_at=None,
            grant_revoked=None,
            now=NOW,
            idle_expires_at=NOW + timedelta(minutes=5),
            absolute_expires_at=NOW + timedelta(minutes=15),
        )

    @contextmanager
    def connect(self, dsn, **kwargs):
        assert dsn == "identity-fixture" and kwargs == {"connect_timeout": 3}
        self.connections.append("identity")
        yield self

    @contextmanager
    def cursor(self, **kwargs):
        assert "row_factory" in kwargs
        yield self

    def execute(self, query, params=None):
        self.calls.append(query)
        if query == "SELECT current_database(),current_user":
            row = self.principal
        elif query.startswith("SET LOCAL statement_timeout="):
            row = None
        elif (
            query.startswith("SELECT s.*,g.role,g.scopes,")
            and "FROM identity.web_sessions s JOIN identity.user_grants g" in query
        ):
            row = self.record if params == (digest(SID),) else None
        else:
            pytest.fail(
                "Unexpected SQL: only session access is allowed; no touch/order/provider writes."
            )
        return SimpleNamespace(fetchone=lambda: row)


@pytest.fixture
def endpoint(monkeypatch):
    monkeypatch.setenv("AUTOAXE_BFF_POOL_ENABLED", "false")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", "fixture-owner")
    db = IdentityDatabase()
    monkeypatch.setattr(report, "identity_dsn", lambda: "identity-fixture")
    monkeypatch.setattr(report.psycopg, "connect", db.connect)
    authorize = report.authorize

    def checked(conn, sid, *, required_scope, touch):
        assert required_scope == "indicators:read" and touch is False
        return authorize(conn, sid, required_scope=required_scope, touch=touch)

    monkeypatch.setattr(report, "authorize", checked)
    report._fixture_bytes.cache_clear()
    app = create_app()
    with TestClient(app, base_url="https://testserver") as client:
        yield client, db, app
    report._fixture_bytes.cache_clear()


def _denied(res, status):
    assert res.status_code == status and res.headers["cache-control"] == "no-store"
    obj = res.json()
    assert set(obj) == {"error"} and obj["error"]["request_id"] == res.headers["x-request-id"]
    assert "friday-demo" not in res.text and "week0" not in res.text


def test_owner_get_exact_s62_golden_envelope_and_fresh_request_ids(endpoint, monkeypatch):
    client, db, _ = endpoint
    # Ambient report files are never selected: this route owns a fixed in-memory demonstration.
    monkeypatch.setenv("AUTOAXE_FRIDAY_RESEARCH_ROOT", "must-not-read-a-directory")
    first = client.get(PATH, headers=COOKIE)
    second = client.get(PATH, headers=COOKIE)
    assert first.status_code == second.status_code == 200
    assert first.headers["cache-control"] == "no-store"
    data = first.json()["data"]
    assert data == second.json()["data"]
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    assert hashlib.sha256(canonical).hexdigest() == GOLDEN
    assert set(data) == {
        "schema",
        "scope",
        "mode",
        "external_order_allowed",
        "series_id",
        "target",
        "calendar_version",
        "score_at",
        "holdout_start",
        "folds",
        "pooled",
    }
    assert set(data["folds"][0]) == {
        "fit_at",
        "validation_end",
        "counts",
        "reason_counts",
        "baseline",
        "knn",
    }
    assert data["external_order_allowed"] is False
    assert data["scope"] == "synthetic-development" and data["mode"] == "RESEARCH_EOD"
    assert data["series_id"] == "DEMO" and data["target"] == "MONDAY_GAP"
    assert data["score_at"] == "2025-05-05T13:30:00Z"
    assert data["pooled"]["counts"]["scored_count"] == 1
    assert data["pooled"]["baseline"] == data["pooled"]["knn"]
    assert data["pooled"]["baseline"]["brier_exact"] == "1/9"
    assert data["pooled"]["baseline"]["accuracy_exact"] == "1/1"
    assert first.json()["meta"] == dict(
        request_id=first.headers["x-request-id"],
        schema_version=1,
        source="synthetic_fixture",
        permission="fixture_only",
        report_id="friday-demo-v1",
    )
    assert second.headers["x-request-id"] != first.headers["x-request-id"]
    assert db.connections == ["identity", "identity"]
    assert (
        report._fixture_bytes.cache_info().misses == 1
        and report._fixture_bytes.cache_info().hits == 1
    )


@pytest.mark.parametrize(
    "key,value",
    [
        ("revoked_at", NOW),
        ("grant_revoked", NOW),
        ("idle_expires_at", NOW),
        ("absolute_expires_at", NOW),
        ("current_version", 5),
        ("scopes", ["groups:read"]),
    ],
)
def test_recheck_current_session_and_scope_even_after_warm_cache(endpoint, key, value):
    client, db, _ = endpoint
    assert client.get(PATH, headers=COOKIE).status_code == 200
    db.record[key] = value
    _denied(client.get(PATH, headers=COOKIE), 401)
    assert len(db.connections) == 2 and report._fixture_bytes.cache_info().hits == 0


@pytest.mark.parametrize("owner", ["another-subject", None, "non-ascii-\N{SNOWMAN}"])
def test_valid_session_does_not_replace_configured_owner(endpoint, monkeypatch, owner):
    client, db, _ = endpoint
    if owner is None:
        monkeypatch.delenv("AUTOAXE_OWNER_SUBJECT_REF")
    else:
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
    db.record["role"] = "security_admin"
    _denied(client.get(PATH, headers=COOKIE), 403)
    assert report._fixture_bytes.cache_info().misses == 0


def test_missing_or_unknown_session_and_wrong_db_principal(endpoint):
    client, db, _ = endpoint
    _denied(client.get(PATH, params={"report": "another"}), 401)
    assert not db.connections
    _denied(client.get(PATH, headers={"Cookie": f"{SESSION_COOKIE}=unknown-fixture"}), 401)
    db.principal = ("another_database", "another_role")
    _denied(client.get(PATH, headers=COOKIE), 401)
    assert report._fixture_bytes.cache_info().misses == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"params": {"series": "OTHER"}},
        {"params": {"score_at": "2025-05-01T00:00:00Z"}},
        {"params": {"report_id": "friday-demo-v1"}},
        {"content": b" "},
        {"json": {"report_id": "another"}},
    ],
)
def test_authenticated_route_accepts_no_selector_or_body(endpoint, kwargs):
    client, db, _ = endpoint
    _denied(client.request("GET", PATH, headers=COOKIE, **kwargs), 400)
    assert db.connections == ["identity"] and report._fixture_bytes.cache_info().misses == 0


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_no_mutation_method_or_ledger_route(endpoint, method):
    client, db, _ = endpoint
    _denied(client.request(method, PATH, headers=COOKIE), 405)
    assert db.connections == [] and report._fixture_bytes.cache_info().misses == 0


def test_authority_outage_is_not_success_or_report_fallback(endpoint, monkeypatch):
    client, _, _ = endpoint

    def offline(*args, **kwargs):
        raise psycopg.OperationalError("private-fixture-connection-detail")

    monkeypatch.setattr(report.psycopg, "connect", offline)
    res = client.get(PATH, headers=COOKIE)
    _denied(res, 503)
    assert "private-fixture-connection-detail" not in res.text
    assert report._fixture_bytes.cache_info().misses == 0


def test_optional_configured_pool_uses_identity_only_and_no_direct_fallback(endpoint):
    client, db, app = endpoint

    class Pool:
        offline = False

        @contextmanager
        def lease(self, role, dsn):
            assert role == "identity" and dsn == "identity-fixture"
            if self.offline:
                raise psycopg.OperationalError("synthetic pool failure")
            yield db

    pool = Pool()
    app.state.bff_pool_enabled = True
    app.state.bff_pool = pool
    assert client.get(PATH, headers=COOKIE).status_code == 200
    pool.offline = True
    _denied(client.get(PATH, headers=COOKIE), 503)
    app.state.bff_pool = None
    _denied(client.get(PATH, headers=COOKIE), 503)
    assert not db.connections


@pytest.mark.parametrize(
    "key,value",
    [("private-evidence", "not-public"), ("target", "MONDAY_CLOSE"), ("target", "MONDAY_INTRADAY")],
)
def test_only_fixed_demo_fields_escape_response_contract(endpoint, monkeypatch, key, value):
    client, _, _ = endpoint
    data = json.loads(report._fixture_bytes())
    data[key] = value
    monkeypatch.setattr(report, "_report", lambda _: json.dumps(data).encode())
    report._fixture_bytes.cache_clear()
    res = client.get(PATH, headers=COOKIE)
    _denied(res, 503)
    assert value not in res.text


def test_openapi_route_documents_read_only_object_and_no_user_inputs(endpoint):
    _, _, app = endpoint
    doc = app.openapi()
    ops = doc["paths"][PATH]
    assert set(ops) == {"get"}
    get = ops["get"]
    assert get["operationId"] == "getAuthorizedFridayResearchReport"
    assert "requestBody" not in get
    assert [(p["in"], p["name"]) for p in get["parameters"]] == [("cookie", SESSION_COOKIE)]
    assert {"200", "400", "401", "403", "503"} <= set(get["responses"])
    models = doc["components"]["schemas"]
    assert set(models["FridayResearchResponse"]["properties"]) == {"data", "meta"}
    assert models["FridayResearchData"]["additionalProperties"] is False
    assert models["FridayResearchData"]["properties"]["target"]["const"] == "MONDAY_GAP"

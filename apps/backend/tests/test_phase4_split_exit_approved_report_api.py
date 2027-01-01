"""S91 actual FastAPI/registry reads; identity and approval fixture setup only are doubled.

The S90 actual PG17 completion and approval path is separately integration
tested. These tests use exact S76 fixture report/marker bytes and the real
read-only registry validator, never a provider or job write from HTTP.
"""

import copy
import json
from hashlib import sha256
from uuid import uuid4

import psycopg
import pytest
import test_phase4_friday_research_api as identity
import test_phase4_split_exit_job_report as s90

from autoaxe.adapters import friday_research_api as friday
from autoaxe.adapters import synthetic_split_exit_report_api as api
from autoaxe.domain.synthetic_split_exit_report import SplitExitJobRef

PATH = "/api/v1/dashboard/authorized/synthetic-split-exit-report/approved"
COOKIE, endpoint = identity.COOKIE, identity.endpoint
OWNER = "fixture-owner"
RID = "private-split-exit-alias"
PREFIX = "AUTOAXE_SYNTHETIC_SPLIT_EXIT_REPORT_"
KEYS = ROOT, ID, REPORT, APPROVAL = tuple(
    PREFIX + name for name in ("REGISTRY_ROOT", "REPORT_ID", "REPORT_SHA256", "APPROVAL_SHA256")
)
DATA_KEYS = {
    "format_version",
    "scope",
    "external_order_allowed",
    "currency",
    "coverage_status",
    "start_at",
    "end_at",
    "opening_balance",
    "job_count",
    "job_status_counts",
    "weeks",
    "trade_log",
    "equity",
    "payoff",
    "sharpe",
}
STATUSES = {
    "CLOSED",
    "NO_SIGNAL",
    "INDETERMINATE",
    "ENTRY_UNFILLED",
    "OPEN_UNVALUED",
    "PARTIALLY_CLOSED",
}


def digest(body):
    return sha256(body).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def publish(root, members, *, owner=OWNER, rid=RID):
    # This is a test-only stand-in for an already approved immutable S90
    # registry. No approval API is called by the BFF.
    refs = tuple(
        SplitExitJobRef(str(uuid4()), digest(s90._input(member)), member.trusted_sha256)
        for member in members
    )
    report = s90._cohort(members)
    body = s90._outer(report, refs, owner)
    pin = digest(body)
    owner_key = digest(owner.encode("utf-8"))
    marker = canonical(
        {
            "schema": "synthetic-split-exit-job-report-approval-v1",
            "scope": "synthetic-development",
            "owner_sha256": owner_key,
            "report_id": rid,
            "report_sha256": pin,
            "report_bytes": len(body),
        }
    )
    asset = root / f"split-exit-job-report-aggregate-{pin}.json"
    receipt = root / f"split-exit-job-report-approved-{owner_key}-{rid}.json"
    asset.write_bytes(body)
    receipt.write_bytes(marker)
    return body, pin, digest(marker), refs, asset, receipt


def configure(monkeypatch, root, pin, approval, rid=RID):
    for key, value in zip(KEYS, (str(root), rid, pin, approval), strict=True):
        monkeypatch.setenv(key, value)


@pytest.fixture
def authorized(endpoint, monkeypatch):
    client, db, app = endpoint
    db.record["scopes"] = ["indicators:read", "workflows:read"]
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)
    return client, db, app


@pytest.fixture
def approved(tmp_path, monkeypatch):
    root = tmp_path / "registry"
    root.mkdir()
    members = (
        s90.source(3),
        s90.source(10, ("100", "100.05", "100.10")),
        s90.source(11, ("100", None, "900")),
        s90.source(17, actual="9"),
        s90.source(24, (None, "102", "103")),
        s90.source(31, ("100", "101", "101")),
    )
    body, pin, approval, refs, asset, receipt = publish(root, members)
    configure(monkeypatch, root, pin, approval)
    return root, body, pin, approval, refs, asset, receipt


def denied(response, status, *hidden):
    assert response.status_code == status, response.text
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert set(data) == {"error"}
    assert data["error"]["request_id"] == response.headers["x-request-id"]
    assert all(str(value) not in response.text for value in hidden)


def test_owner_exact_disclosed_sparse_coverage_and_fresh_authority(authorized, approved):
    client, db, _ = authorized
    root, body, pin, approval, refs, _, _ = approved
    original = json.loads(body)
    first = client.get(PATH, headers={**COOKIE, "X-Owner-Subject": "private-ignored-header"})
    second = client.get(PATH, headers=COOKIE)
    for response in (first, second):
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        obj = response.json()
        assert set(obj) == {"data", "meta"} and set(obj["data"]) == DATA_KEYS
        data = obj["data"]
        assert data["format_version"] == "synthetic-split-exit-job-report-v1"
        assert data["scope"] == "HYPOTHETICAL_SYNTHETIC_REPLAY"
        assert data["currency"] == "USD" and data["external_order_allowed"] is False
        assert data["coverage_status"] == "INCOMPLETE_COVERAGE"
        assert data["job_count"] == 6
        assert data["job_status_counts"] == {
            "CLOSED": 3,
            "NO_SIGNAL": 1,
            "INDETERMINATE": 0,
            "ENTRY_UNFILLED": 1,
            "OPEN_UNVALUED": 0,
            "PARTIALLY_CLOSED": 1,
        }
        assert data["trade_log"] == original["artifact"]["trade_log"]
        assert [row["net"] for row in data["trade_log"]] == ["4.85", "1.85"]
        assert [week["effective_complete"] for week in data["weeks"]] == [
            True,
            False,
            True,
            False,
            True,
        ]
        assert [week["activity_status"] for week in data["weeks"]] == [
            "ACTIVE",
            "UNKNOWN",
            "CONFIRMED_IDLE",
            "UNKNOWN",
            "ACTIVE",
        ]
        assert [week["net"] for week in data["weeks"]] == ["4.85", None, "0", None, "1.85"]
        assert [week["trade_count"] for week in data["weeks"]] == [1, None, 0, None, 1]
        assert all(
            week[field] is None
            for week in data["weeks"][1:]
            for field in ("opening_balance", "ending_balance", "return_fraction")
        )
        assert data["equity"] is None and data["payoff"] is None
        assert data["sharpe"]["status"] == "INCOMPLETE_COVERAGE"
        assert data["sharpe"]["weekly_sharpe"] is data["sharpe"]["annualized_sharpe"] is None
        assert obj["meta"] == {
            "request_id": response.headers["x-request-id"],
            "schema_version": 1,
            "source": "synthetic_fixture",
            "permission": "fixture_only",
            "report_kind": "approved_registry",
        }
        for secret in (
            str(root),
            RID,
            OWNER,
            pin,
            approval,
            original["owner_sha256"],
            original["cohort_sha256"],
            original["artifact_sha256"],
            "private-ignored-header",
            *[v for ref in refs for v in (ref.job_id, ref.request_sha256, ref.ledger_sha256)],
        ):
            assert secret not in response.text
        assert '"jobs"' not in response.text and '"members"' not in response.text
        assert '"schedule"' not in response.text and '"fills"' not in response.text
    assert first.json()["data"] == second.json()["data"]
    assert first.headers["x-request-id"] != second.headers["x-request-id"]
    assert db.connections == ["identity", "identity"]
    assert not any(call.startswith("UPDATE") for call in db.calls)


def test_complete_equity_payoff_exact_disclosed_metrics(authorized, tmp_path, monkeypatch):
    client, _, _ = authorized
    root = tmp_path / "complete-registry"
    root.mkdir()
    body, pin, approval, *_ = publish(
        root,
        (s90.source(3), s90.source(10, ("100", "100.05", "100.10")), s90.source(17, actual="9")),
    )
    configure(monkeypatch, root, pin, approval)
    response = client.get(PATH, headers=COOKIE)
    assert response.status_code == 200
    data = response.json()["data"]
    original = json.loads(body)["artifact"]
    assert data["coverage_status"] == "COMPLETE"
    assert all(week["effective_complete"] for week in data["weeks"])
    assert data["trade_log"] == original["trade_log"] and data["trade_log"][-1]["net"] == "0"
    assert data["equity"] == {
        "ending_balance": original["equity"]["points"][-1]["balance"],
        "max_absolute_drawdown_amount": original["equity"]["max_absolute_drawdown"]["amount"],
        "max_relative_drawdown_fraction": original["equity"]["max_relative_drawdown"]["fraction"],
    }
    assert data["payoff"] == {
        key: original["payoff"][key]
        for key in ("win_count", "loss_count", "zero_count", "net", "payoff_ratio")
    }
    for mutation in (
        "negative-drawdown",
        "wrong-payoff-sign",
        "idle-nonzero",
        "unresolved-complete",
    ):
        changed = copy.deepcopy(data)
        if mutation == "negative-drawdown":
            changed["equity"]["max_relative_drawdown_fraction"] = "-1"
        elif mutation == "wrong-payoff-sign":
            changed["payoff"].update(win_count=0, loss_count=1)
        elif mutation == "idle-nonzero":
            changed["weeks"][2]["net"] = "1"
        else:
            changed["job_status_counts"].update(NO_SIGNAL=0, ENTRY_UNFILLED=1)
        with pytest.raises(ValueError):
            api.ApprovedSyntheticSplitExitData.model_validate(changed, strict=True)


def test_authorization_precedes_selector_and_registry(authorized, monkeypatch):
    client, db, _ = authorized

    def forbidden(*args, **kwargs):
        pytest.fail("unauthorized or extraneous request reached registry selection")

    monkeypatch.setattr(api, "_selected_report", forbidden)
    denied(client.get(PATH, params={"pin": "PRIVATE_SELECTOR"}), 401, "PRIVATE_SELECTOR")
    for scopes in ([], ["indicators:read"], ["workflows:read"], ["groups:read"]):
        db.record["scopes"] = scopes
        denied(client.get(PATH, headers=COOKIE), 401)
    db.record["scopes"] = ["indicators:read", "workflows:read"]
    db.record["subject_ref"] = "another-owner"
    denied(
        client.request("GET", PATH, headers=COOKIE, content=b"PRIVATE_BODY"), 403, "PRIVATE_BODY"
    )
    db.record["subject_ref"] = OWNER
    for key in (
        "owner",
        "job_id",
        "report_id",
        "registry_root",
        "report_sha256",
        "approval_sha256",
    ):
        denied(
            client.get(PATH, headers=COOKIE, params={key: "PRIVATE_SELECTOR"}),
            400,
            "PRIVATE_SELECTOR",
        )
    for content in (b" ", b"{}", b"PRIVATE_BODY"):
        denied(client.request("GET", PATH, headers=COOKIE, content=content), 400, "PRIVATE_BODY")
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        denied(client.request(method, PATH, headers=COOKIE), 405)


def test_absence_refresh_revoked_and_identity_outage(authorized, approved, monkeypatch):
    client, db, _ = authorized
    root, _, pin, approval, *_ = approved
    assert client.get(PATH, headers=COOKIE).status_code == 200
    for key in KEYS:
        monkeypatch.delenv(key)
    denied(client.get(PATH, headers=COOKIE), 404, RID, pin, approval)
    configure(monkeypatch, root, pin, approval)
    assert client.get(PATH, headers=COOKIE).status_code == 200
    db.record["current_version"] += 1
    denied(client.get(PATH, headers=COOKIE), 401, RID, pin, approval)

    def offline(*args, **kwargs):
        raise psycopg.OperationalError("PRIVATE_IDENTITY_DIAGNOSTIC")

    monkeypatch.setattr(friday.psycopg, "connect", offline)
    denied(client.get(PATH, headers=COOKIE), 503, "PRIVATE_IDENTITY_DIAGNOSTIC", RID, pin, approval)


@pytest.mark.parametrize("key", KEYS)
def test_partial_config_never_falls_back(authorized, approved, monkeypatch, key):
    client, _, _ = authorized
    root, _, pin, approval, *_ = approved
    monkeypatch.delenv(key)
    denied(client.get(PATH, headers=COOKIE), 503, str(root), RID, pin, approval)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        (ROOT, ""),
        (ROOT, "relative-private-root"),
        (ID, ""),
        (ID, "../private"),
        (ID, "another-private-id"),
        (REPORT, "f" * 64),
        (REPORT, "PRIVATE_PIN"),
        (APPROVAL, "e" * 64),
        (APPROVAL, "PRIVATE_APPROVAL"),
    ],
)
def test_bad_server_selection_sanitized(authorized, approved, monkeypatch, key, value):
    client, _, _ = authorized
    root, _, pin, approval, *_ = approved
    monkeypatch.setenv(key, value)
    denied(client.get(PATH, headers=COOKIE), 503, str(root), RID, pin, approval, "PRIVATE_PIN")


@pytest.mark.parametrize("asset_side", [True, False])
@pytest.mark.parametrize("remove", [True, False])
def test_corrupt_or_missing_registry_never_repaired(authorized, approved, asset_side, remove):
    client, _, _ = authorized
    root, _, pin, approval, _, asset, marker = approved
    target = asset if asset_side else marker
    if remove:
        target.unlink()
    else:
        target.write_bytes(b"PRIVATE_CORRUPT_BYTES")
    before = sorted((file.name, file.read_bytes()) for file in root.iterdir())
    denied(
        client.get(PATH, headers=COOKIE),
        503,
        str(root),
        RID,
        pin,
        approval,
        "PRIVATE_CORRUPT_BYTES",
    )
    assert sorted((file.name, file.read_bytes()) for file in root.iterdir()) == before


def test_changed_owner_same_config_cannot_read_previous_approval(authorized, approved, monkeypatch):
    client, db, _ = authorized
    _, _, pin, approval, *_ = approved
    assert client.get(PATH, headers=COOKIE).status_code == 200
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", "another-owner")
    db.record["subject_ref"] = "another-owner"
    denied(client.get(PATH, headers=COOKIE), 503, RID, pin, approval, "another-owner")


@pytest.mark.parametrize("mutation", ["extra", "hidden", "wrong-scope", "owner", "extra-job"])
def test_api_revalidates_even_rehashed_registry_result(authorized, approved, monkeypatch, mutation):
    client, _, _ = authorized
    _, body, pin, approval, *_ = approved
    wire = json.loads(body)
    if mutation == "extra":
        wire["raw_private"] = "PRIVATE_UNAPPROVED"
    elif mutation == "hidden":
        wire["artifact"]["weekly_returns"][1]["net"] = "999999999"
        new = digest(canonical(wire["artifact"]))
        wire["artifact_sha256"] = wire["cohort"]["artifact_sha256"] = new
        wire["cohort_sha256"] = digest(canonical(wire["cohort"]))
    elif mutation == "wrong-scope":
        wire["scope"] = "LIVE"
    elif mutation == "owner":
        wire["owner_sha256"] = digest(b"other-owner")
    else:
        wire["jobs"][0]["raw_sources"] = ["PRIVATE_UNAPPROVED"]
    mutated = canonical(wire)
    monkeypatch.setenv(REPORT, digest(mutated))
    monkeypatch.setattr(api, "read_approved_completed_split_exit_report", lambda **kwargs: mutated)
    denied(client.get(PATH, headers=COOKIE), 503, pin, approval, "PRIVATE_UNAPPROVED", "999999999")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("format_version", "other"),
        ("scope", "LIVE"),
        ("external_order_allowed", 0),
        ("external_order_allowed", True),
        ("job_count", True),
        ("job_count", "6"),
        ("job_count", 0),
        ("job_count", 33),
        ("currency", "KRW"),
        ("opening_balance", "NaN"),
        ("start_at", "2026-01-01T00:00:00Z"),
        ("raw_price", "PRIVATE"),
        ("report_sha256", "0" * 64),
    ],
)
def test_transport_shape_strict_native_and_no_pins(authorized, approved, key, value):
    client, _, _ = authorized
    valid = client.get(PATH, headers=COOKIE).json()["data"]
    assert (
        api.ApprovedSyntheticSplitExitData.model_validate(valid, strict=True).model_dump() == valid
    )
    with pytest.raises(ValueError):
        api.ApprovedSyntheticSplitExitData.model_validate(valid | {key: value}, strict=True)


@pytest.mark.parametrize(
    "mutation",
    [
        "unknown-job-status",
        "wrong-job-partition",
        "promote-coverage",
        "hidden-zero-net",
        "hidden-close",
        "late-balance",
        "bad-activity",
        "wrong-close-count",
        "bad-chain",
        "fake-equity",
        "fake-sharpe",
        "wrong-horizon",
        "extra-nested",
    ],
)
def test_public_disclosure_partitions_reject_mutation(authorized, approved, mutation):
    client, _, _ = authorized
    original = client.get(PATH, headers=COOKIE).json()["data"]
    data = copy.deepcopy(original)
    if mutation == "unknown-job-status":
        data["job_status_counts"]["WAIT_EXIT"] = 0
    elif mutation == "wrong-job-partition":
        data["job_status_counts"]["CLOSED"] = 0
    elif mutation == "promote-coverage":
        data["weeks"][1]["effective_complete"] = True
    elif mutation == "hidden-zero-net":
        data["weeks"][1]["net"] = "0"
    elif mutation == "hidden-close":
        data["trade_log"].insert(1, {"closed_at": data["weeks"][1]["end_at"], "net": "0"})
    elif mutation == "late-balance":
        data["weeks"][4]["opening_balance"] = "1000"
    elif mutation == "bad-activity":
        data["weeks"][2]["activity_status"] = "ACTIVE"
    elif mutation == "wrong-close-count":
        data["weeks"][0]["trade_count"] = 2
    elif mutation == "bad-chain":
        data["weeks"][0]["opening_balance"] = "1001"
    elif mutation == "fake-equity":
        data["equity"] = dict(
            ending_balance="0", max_absolute_drawdown_amount="0", max_relative_drawdown_fraction="0"
        )
    elif mutation == "fake-sharpe":
        data["sharpe"]["weekly_sharpe"] = "0"
    elif mutation == "wrong-horizon":
        data["end_at"] = data["start_at"]
    else:
        data["weeks"][0]["job_id"] = "forged"
    with pytest.raises(ValueError):
        api.ApprovedSyntheticSplitExitData.model_validate(data, strict=True)


@pytest.mark.parametrize("version", [True, "1", 1.0, 0, 2])
def test_transport_meta_requires_native_version(version):
    with pytest.raises(ValueError):
        api.ApprovedSyntheticSplitExitMeta.model_validate(
            {"request_id": "fixture-id", "schema_version": version}, strict=True
        )


def test_openapi_operation_and_public_shape(authorized):
    _, _, app = authorized
    doc = app.openapi()
    op = doc["paths"][PATH]["get"]
    assert op["operationId"] == "getAuthorizedApprovedSyntheticSplitExitReport"
    assert "requestBody" not in op and all(p["in"] == "cookie" for p in op["parameters"])
    assert {"200", "400", "401", "403", "404", "503"} <= op["responses"].keys()
    schemas = doc["components"]["schemas"]
    assert set(schemas["ApprovedSyntheticSplitExitData"]["properties"]) == DATA_KEYS
    assert set(schemas["SplitExitJobStatusCounts"]["properties"]) == STATUSES
    assert "report_id" not in schemas["ApprovedSyntheticSplitExitMeta"]["properties"]
    assert "approval_sha256" not in json.dumps(op)

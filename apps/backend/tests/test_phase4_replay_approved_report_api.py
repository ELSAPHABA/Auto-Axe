"""S72: actual ASGI, existing SQL-shaped identity authority and real approved S71 files."""

import copy
import json

import psycopg
import pytest
import test_phase4_friday_research_api as identity
from test_phase4_replay_report_registry import canonical, envelope, fixture_report, paths, publish

from autoaxe.adapters import friday_research_api as friday
from autoaxe.adapters import synthetic_replay_report_api as api

PATH = "/api/v1/dashboard/authorized/synthetic-replay-report/approved"
COOKIE, endpoint = identity.COOKIE, identity.endpoint
OWNER = "fixture-owner"
RID = "private-replay-alias"
PREFIX = "AUTOAXE_SYNTHETIC_REPLAY_REPORT_"
ROOT, ID, REPORT, APPROVAL = (
    PREFIX + suffix for suffix in ("REGISTRY_ROOT", "REPORT_ID", "REPORT_SHA256", "APPROVAL_SHA256")
)
KEYS = (ROOT, ID, REPORT, APPROVAL)
PIN_FIELDS = {"request_sha256", "checkpoint_sha256"}
TRUTH = {"TRUE", "FALSE", "UNKNOWN", "SKIPPED", "UNEVALUATED"}


@pytest.fixture
def authorized(endpoint, monkeypatch):
    client, db, app = endpoint
    db.record["scopes"] = ["indicators:read", "workflows:read"]
    for name in KEYS:
        monkeypatch.delenv(name, raising=False)
    return client, db, app


@pytest.fixture
def approved(tmp_path, monkeypatch):
    root = tmp_path / "registry"
    root.mkdir()
    body, pin, expected = fixture_report()
    approval = publish(root, body, pin, owner=OWNER, rid=RID)
    for name, value in zip(KEYS, (str(root), RID, pin, approval), strict=True):
        monkeypatch.setenv(name, value)
    return root, body, pin, approval, expected


def denied(response, status, *hidden):
    assert response.status_code == status, response.text
    assert response.headers["cache-control"] == "no-store"
    obj = response.json()
    assert set(obj) == {"error"}
    assert obj["error"]["request_id"] == response.headers["x-request-id"]
    assert all(str(value) not in response.text for value in hidden)


def redacted(report):
    return {key: value for key, value in report.items() if key not in PIN_FIELDS}


def test_actual_owner_bff_projects_exact_registry_data_and_reauthorizes(authorized, approved):
    client, db, _ = authorized
    root, _, pin, approval, expected = approved
    first = client.get(PATH, headers={**COOKIE, "X-Owner-Subject": "not-a-selector"})
    second = client.get(PATH, headers=COOKIE)
    for response in (first, second):
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        obj = response.json()
        assert set(obj) == {"data", "meta"}
        assert canonical(obj["data"]) == canonical(redacted(expected))
        assert obj["data"]["external_order_allowed"] is False
        assert set(obj["data"]["effective_truth_counts"]) == TRUTH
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
            *[expected[key] for key in PIN_FIELDS],
        ):
            assert secret not in response.text
    assert first.headers["x-request-id"] != second.headers["x-request-id"]
    assert db.connections == ["identity", "identity"]
    assert not any(call.startswith("UPDATE") for call in db.calls)


def test_wrong_owner_missing_scopes_or_bad_inputs_never_reach_registry(authorized, monkeypatch):
    client, db, _ = authorized

    def unexpected(*args, **kwargs):
        pytest.fail("unauthorized or extraneous request reached registry selection")

    monkeypatch.setattr(api, "_selected_report", unexpected)
    denied(client.get(PATH, params={"pin": "PRIVATE_SELECTOR"}), 401, "PRIVATE_SELECTOR")
    for scopes in ([], ["indicators:read"], ["workflows:read"], ["groups:read"]):
        db.record["scopes"] = scopes
        denied(client.get(PATH, headers=COOKIE), 401)
    db.record["scopes"] = ["indicators:read", "workflows:read"]
    db.record["subject_ref"] = "other-owner"
    denied(
        client.request("GET", PATH, headers=COOKIE, content=b"PRIVATE_BODY"), 403, "PRIVATE_BODY"
    )
    db.record["subject_ref"] = OWNER
    for selector in (
        "owner",
        "report_id",
        "job_id",
        "registry_root",
        "report_sha256",
        "approval_sha256",
    ):
        denied(
            client.get(PATH, headers=COOKIE, params={selector: "PRIVATE_SELECTOR"}),
            400,
            "PRIVATE_SELECTOR",
        )
    for body in (b" ", b"{}", b"PRIVATE_BODY"):
        denied(client.request("GET", PATH, headers=COOKIE, content=body), 400, "PRIVATE_BODY")
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        denied(client.request(method, PATH, headers=COOKIE), 405)


def test_config_absent_no_alternate_report_and_fresh_authority(authorized, approved, monkeypatch):
    client, db, _ = authorized
    root, _, pin, approval, expected = approved
    assert client.get(PATH, headers=COOKIE).status_code == 200
    for key in KEYS:
        monkeypatch.delenv(key)
    denied(client.get(PATH, headers=COOKIE), 404, RID, pin, approval)
    for name, value in zip(KEYS, (str(root), RID, pin, approval), strict=True):
        monkeypatch.setenv(name, value)
    assert client.get(PATH, headers=COOKIE).json()["data"] == redacted(expected)
    db.record["current_version"] += 1
    denied(client.get(PATH, headers=COOKIE), 401, RID, pin, approval)

    def offline(*args, **kwargs):
        raise psycopg.OperationalError("PRIVATE_IDENTITY_DIAGNOSTIC")

    monkeypatch.setattr(friday.psycopg, "connect", offline)
    denied(client.get(PATH, headers=COOKIE), 503, "PRIVATE_IDENTITY_DIAGNOSTIC", RID, pin, approval)


@pytest.mark.parametrize("missing", KEYS)
def test_partial_configuration_is_not_absence(authorized, approved, monkeypatch, missing):
    client, _, _ = authorized
    root, _, pin, approval, _ = approved
    monkeypatch.delenv(missing)
    denied(client.get(PATH, headers=COOKIE), 503, str(root), RID, pin, approval)


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        (ROOT, ""),
        (ROOT, "relative-private-root"),
        (ROOT, "MISSING_PRIVATE_ROOT"),
        (ID, ""),
        (ID, "alternate-private-id"),
        (ID, "../private-id"),
        (REPORT, ""),
        (REPORT, "f" * 64),
        (REPORT, "PRIVATE_PIN"),
        (APPROVAL, ""),
        (APPROVAL, "e" * 64),
        (APPROVAL, "PRIVATE_APPROVAL"),
    ],
)
def test_bad_configuration_is_sanitized_without_fallback(
    authorized, approved, monkeypatch, variable, value
):
    client, _, _ = authorized
    root, _, pin, approval, _ = approved
    monkeypatch.setenv(variable, str(root / value) if value == "MISSING_PRIVATE_ROOT" else value)
    denied(client.get(PATH, headers=COOKIE), 503, str(root), RID, pin, approval, "PRIVATE_PIN")


@pytest.mark.parametrize("asset", [True, False])
@pytest.mark.parametrize("remove", [True, False])
def test_actual_missing_or_corrupted_registry_not_repaired(authorized, approved, asset, remove):
    client, _, _ = authorized
    root, body, pin, approval, _ = approved
    asset_path, marker_path, _, _ = paths(root, body, pin, owner=OWNER, rid=RID)
    target = asset_path if asset else marker_path
    if remove:
        target.unlink()
    else:
        target.write_bytes(b"PRIVATE_CORRUPT_BYTES")
    before = sorted((file.name, file.read_bytes()) for file in root.iterdir())
    denied(client.get(PATH, headers=COOKIE), 503, RID, pin, approval, "PRIVATE_CORRUPT_BYTES")
    assert sorted((file.name, file.read_bytes()) for file in root.iterdir()) == before


def test_owner_scope_enforced_for_registry_and_changed_selection(authorized, approved, monkeypatch):
    client, db, _ = authorized
    root, _, pin, approval, expected = approved
    replacement = expected | {
        "effective_truth_counts": dict.fromkeys(TRUTH, 0)
        | {"UNKNOWN": expected["cut_count"] * expected["condition_result_count"]},
        "definite_support_count": 0,
    }
    different, other_pin = envelope(replacement)
    other_id = "another-opaque-report"
    other_approval = publish(root, different, other_pin, owner=OWNER, rid=other_id)
    assert client.get(PATH, headers=COOKIE).json()["data"] == redacted(expected)
    monkeypatch.setenv(ID, other_id)
    denied(client.get(PATH, headers=COOKIE), 503, other_id, other_pin, other_approval)
    monkeypatch.setenv(REPORT, other_pin)
    monkeypatch.setenv(APPROVAL, other_approval)
    assert client.get(PATH, headers=COOKIE).json()["data"] == redacted(replacement)
    # This is a valid session for a different configured owner, not an authorization
    # to access the first owner's otherwise correct immutable selection.
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", "another-owner")
    db.record["subject_ref"] = "another-owner"
    denied(client.get(PATH, headers=COOKIE), 503, RID, pin, approval, "another-owner", other_id)


@pytest.mark.parametrize(
    "inj",
    [
        {"injected": "PRIVATE_UNAPPROVED"},
        {"external_order_allowed": True},
        {"external_order_allowed": 0},
        {"cut_count": True},
        {"cut_count": 257},
        {"condition_result_count": 100},
        {"offered_cut_count": 0},
        {"definite_support_count": 100},
    ],
)
def test_revalidation_rejects_rehashed_invalid_registry_bytes(
    authorized, approved, monkeypatch, inj
):
    client, _, _ = authorized
    _, _, pin, approval, report = approved
    mutated, new_pin = envelope(report | inj)
    monkeypatch.setenv(REPORT, new_pin)
    monkeypatch.setattr(api, "read_approved_synthetic_replay_report", lambda **kwargs: mutated)
    denied(client.get(PATH, headers=COOKIE), 503, pin, approval, "PRIVATE_UNAPPROVED")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("format_version", "another"),
        ("scope", "LIVE"),
        ("external_order_allowed", 0),
        ("external_order_allowed", True),
        ("cut_count", True),
        ("cut_count", "6"),
        ("cut_count", 0),
        ("condition_result_count", 100),
        ("offered_cut_count", -1),
        ("source_quality_ok_cut_count", 256),
        ("effective_truth_counts", {"TRUE": 6}),
        ("effective_truth_counts", dict.fromkeys(TRUTH, False)),
        ("definite_support_count", 100),
        ("raw_value", "PRIVATE"),
        ("report_sha256", "0" * 64),
    ],
)
def test_strict_native_transport_shape_and_partitions(field, value):
    _, _, report = fixture_report()
    valid = redacted(report)
    assert api.ApprovedSyntheticReplayData.model_validate(valid, strict=True).model_dump() == valid
    with pytest.raises(ValueError):
        api.ApprovedSyntheticReplayData.model_validate(valid | {field: value}, strict=True)


def test_nested_extra_and_wrong_truth_partition_rejected():
    _, _, report = fixture_report()
    original = redacted(report)
    for mutation in ("extra", "counter"):
        data = copy.deepcopy(original)
        data["effective_truth_counts"]["OTHER" if mutation == "extra" else "UNKNOWN"] = 0
        with pytest.raises(ValueError):
            api.ApprovedSyntheticReplayData.model_validate(data, strict=True)


def test_openapi_exact_operation_and_no_browser_selectors(authorized):
    _, _, app = authorized
    doc = app.openapi()
    op = doc["paths"][PATH]["get"]
    assert op["operationId"] == "getAuthorizedApprovedSyntheticReplayReport"
    assert "requestBody" not in op
    assert all(parameter["in"] == "cookie" for parameter in op["parameters"])
    assert {"200", "400", "401", "403", "404", "503"} <= op["responses"].keys()
    schema = doc["components"]["schemas"]
    assert set(schema["ApprovedSyntheticReplayData"]["properties"]) == (
        fixture_report()[2].keys() - PIN_FIELDS
    )
    assert "report_id" not in schema["ApprovedSyntheticReplayMeta"]["properties"]
    assert "approval_sha256" not in json.dumps(op)

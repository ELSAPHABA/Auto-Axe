"""Approved S62 report via the real BFF, real local registry and isolated identity fixture."""

import json
from dataclasses import replace
from datetime import timedelta

import psycopg
import pytest
import test_phase4_friday_research_api as demo_tests
from test_phase4_friday_research_registry import canonical, publish, receipt
from test_phase4_friday_research_report import WA, WB, A, B, _bundle, _issue, _pin, _read, _tape
from test_phase4_weekly_daily_pooled_score import EVIDENCE, RAW

from autoaxe.adapters import friday_research_api as api
from autoaxe.entrypoints.auth import SESSION_COOKIE

PATH, COOKIE, endpoint = demo_tests.PATH, demo_tests.COOKIE, demo_tests.endpoint
APPROVED = PATH + "/approved"
OWNER = "fixture-owner"
RID = "personal-synthetic-2025"
SERIES = "Fixture \N{SNOWMAN}"
ROOT = "AUTOAXE_FRIDAY_REPORT_REGISTRY_ROOT"
ID = "AUTOAXE_FRIDAY_REPORT_ID"
PIN = "AUTOAXE_FRIDAY_REPORT_APPROVAL_SHA256"


@pytest.fixture(scope="module")
def snapshots(tmp_path_factory):
    root = tmp_path_factory.mktemp("operator-only")
    src, store = root / "source", root / "registry"
    store.mkdir()
    evidence = tuple(replace(row, series_id=SERIES) for row in EVIDENCE)
    outcomes = tuple(replace(row, series_id=SERIES) for i, row in enumerate(RAW) if i % 8 >= 6)
    results = {}
    for target in ("MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"):
        pins = tuple(
            _pin(_issue(a, w, series=SERIES, target=target, rows=evidence))
            for a, w in ((A, WA), (B, WB))
        )
        mf, _ = _bundle(src, pins, _tape(outcomes, SERIES))
        rid = RID + "-" + target.lower()
        approval = publish(src, store, mf, OWNER, rid)
        results[target] = store, rid, approval, _read(src, mf), mf
    src.rename(root / "removed-source")
    return results


def configured(monkeypatch, store, rid, approval):
    monkeypatch.setenv(ROOT, str(store))
    monkeypatch.setenv(ID, rid)
    monkeypatch.setenv(PIN, approval)


def empty(monkeypatch):
    for key in (ROOT, ID, PIN):
        monkeypatch.delenv(key, raising=False)


def denied(response, status, *hidden):
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    doc = response.json()
    assert set(doc) == {"error"}
    assert doc["error"]["request_id"] == response.headers["x-request-id"]
    assert all(str(value) not in response.text for value in hidden)


@pytest.mark.parametrize("target", ["MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"])
def test_owner_only_exact_offline_replay_all_targets(endpoint, monkeypatch, snapshots, target):
    client, db, _ = endpoint
    store, rid, pin, expected, manifest = snapshots[target]
    configured(monkeypatch, store, rid, pin)
    res = client.get(APPROVED, headers={**COOKIE, "X-Owner-Subject": "untrusted-header"})
    assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
    body = res.json()
    assert canonical(body["data"]) == expected
    assert body["data"]["series_id"] == SERIES and body["data"]["target"] == target
    assert body["data"]["pooled"]["counts"]["scored_count"] == 4
    assert body["meta"] == {
        "request_id": res.headers["x-request-id"],
        "schema_version": 1,
        "source": "synthetic_fixture",
        "permission": "fixture_only",
        "report_id": rid,
        "report_kind": "approved_registry",
    }
    assert all(s not in res.text for s in (pin, manifest, str(store), OWNER, "feature_refs"))
    assert db.connections == ["identity"]


def test_no_demo_fallback_or_session_cache(endpoint, monkeypatch, snapshots):
    client, db, _ = endpoint
    store, rid, pin, expected, _ = snapshots["MONDAY_GAP"]
    empty(monkeypatch)
    denied(client.get(APPROVED, headers=COOKIE), 404)
    configured(monkeypatch, store, rid, pin)
    assert canonical(client.get(APPROVED, headers=COOKIE).json()["data"]) == expected
    monkeypatch.setenv(PIN, "0" * 64)
    denied(client.get(APPROVED, headers=COOKIE), 503, pin, rid)
    assert client.get(PATH, headers=COOKIE).json()["meta"]["report_id"] == "friday-demo-v1"
    configured(monkeypatch, store, rid, pin)
    db.record["scopes"] = ["groups:read"]
    denied(client.get(APPROVED, headers=COOKIE), 401)
    assert db.connections == ["identity"] * 5


def test_auth_and_input_rejection_precede_registry(endpoint, monkeypatch):
    client, db, _ = endpoint
    empty(monkeypatch)

    def unexpected(*args, **kwargs):
        pytest.fail("unauthorized or malformed request reached the registry")

    monkeypatch.setattr(api, "_selected_report", unexpected)
    denied(client.get(APPROVED, params={"owner": OWNER}), 401)
    assert not db.connections
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", "other-fixture")
    denied(client.request("GET", APPROVED, headers=COOKIE, content=b"x"), 403)
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    for key in ("owner", "report_id", "pin", "path", "score_at"):
        denied(
            client.get(APPROVED, headers=COOKIE, params={key: "private-selector"}),
            400,
            "private-selector",
        )
    denied(client.request("GET", APPROVED, headers=COOKIE, content=b" "), 400)
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        denied(client.request(method, APPROVED, headers=COOKIE), 405)


def test_owner_revoked_after_success_and_identity_outage(endpoint, snapshots, monkeypatch):
    client, db, _ = endpoint
    root, rid, pin, *_ = snapshots["MONDAY_CLOSE"]
    configured(monkeypatch, root, rid, pin)
    assert client.get(APPROVED, headers=COOKIE).status_code == 200
    db.record["current_version"] += 1
    denied(client.get(APPROVED, headers=COOKIE), 401, pin, rid)

    def offline(*args, **kwargs):
        raise psycopg.OperationalError("private-identity-error")

    monkeypatch.setattr(api.psycopg, "connect", offline)
    denied(client.get(APPROVED, headers=COOKIE), 503, "private-identity-error")


@pytest.mark.parametrize(
    "case", ["partial", "empty", "relative", "wrong-id", "demo-id", "bad-pin", "missing"]
)
def test_malformed_server_selection_is_sanitized(endpoint, snapshots, monkeypatch, case):
    client, _, _ = endpoint
    root, rid, pin, *_ = snapshots["MONDAY_CLOSE"]
    configured(monkeypatch, root, rid, pin)
    if case == "partial":
        monkeypatch.delenv(ID)
    elif case == "empty":
        monkeypatch.setenv(PIN, "")
    elif case == "relative":
        monkeypatch.setenv(ROOT, "relative-private-file")
    elif case in ("wrong-id", "demo-id"):
        monkeypatch.setenv(ID, "other" if case == "wrong-id" else "friday-demo-v1")
    elif case == "bad-pin":
        monkeypatch.setenv(PIN, "invalid-private-pin")
    else:
        monkeypatch.setenv(ROOT, str(root / "missing-private-file"))
    denied(
        client.get(APPROVED, headers=COOKIE), 503, rid, pin, "private-file", "invalid-private-pin"
    )


def mutate(body, case):
    doc = json.loads(body)
    fold, pool = doc["folds"][0], doc["pooled"]
    metrics = fold["baseline"]
    if case == "mixed-scope":
        doc["scope"] = "live"
    elif case == "external-orders":
        doc["external_order_allowed"] = True
    elif case == "coerced-false":
        doc["external_order_allowed"] = 0
    elif case == "target":
        doc["target"] = "OTHER"
    elif case == "long-series":
        doc["series_id"] = "x" * 257
    elif case == "padded-series":
        doc["series_id"] = " x "
    elif case == "control-series":
        doc["series_id"] = "safe\N{RIGHT-TO-LEFT OVERRIDE}private"
    elif case == "raw-evidence":
        fold["predictions"] = [{"raw": "private-fixture"}]
    elif case == "unknown-metric":
        metrics["secret"] = "private-fixture"
    elif case == "unknown-reason":
        pool["reason_counts"]["raw-reason"] = 1
    elif case == "zero-sparse-reason":
        pool["reason_counts"]["incomplete_features"] = 0
    elif case == "float-count":
        fold["counts"]["scored_count"] = 1.0
    elif case == "bool-count":
        fold["counts"]["scored_count"] = True
    elif case == "wrong-issue-count":
        fold["counts"]["validation_count"] += 1
    elif case == "wrong-pair-count":
        fold["counts"]["paired_count"] -= 1
    elif case == "wrong-abstention":
        fold["counts"]["baseline_abstained_count"] = 1
    elif case == "wrong-reason-count":
        fold["reason_counts"] = {"incomplete_features": 1}
    elif case == "pooled-not-sum":
        pool["counts"]["not_yet_issued_count"] += 1
        pool["counts"]["validation_count"] += 1
    elif case == "unreduced":
        metrics["brier_exact"], metrics["brier"] = "2/4", "0.5"
    elif case == "out-of-range":
        metrics["brier_exact"] = "2/1"
    elif case == "bad-display":
        metrics["brier"] = "0" if metrics["brier"] != "0" else "1"
    elif case == "fractional-classified":
        metrics["accuracy_exact"], metrics["accuracy"] = "1/2", "0.5"
    elif case == "supported-null":
        metrics["brier_exact"] = metrics["brier"] = None
    elif case == "pooled-not-weighted":
        n = "1" if pool["baseline"]["brier_exact"] == "0/1" else "0"
        pool["baseline"]["brier_exact"], pool["baseline"]["brier"] = n + "/1", n
    elif case == "overlap":
        doc["folds"][1]["fit_at"] = fold["fit_at"]
    elif case == "early-score":
        doc["score_at"] = doc["folds"][1]["fit_at"]
    elif case == "score-at-holdout":
        doc["score_at"] = doc["holdout_start"]
    elif case == "noncanonical-time":
        doc["score_at"] = doc["score_at"].replace("Z", "+00:00")
    elif case == "duplicate":
        return b'{"scope":"synthetic-development",' + body[1:]
    elif case == "trailing":
        return body + b"\n"
    else:
        raise AssertionError(case)
    return canonical(doc)


@pytest.mark.parametrize(
    "case",
    [
        "mixed-scope",
        "external-orders",
        "coerced-false",
        "target",
        "long-series",
        "padded-series",
        "control-series",
        "raw-evidence",
        "unknown-metric",
        "unknown-reason",
        "zero-sparse-reason",
        "float-count",
        "bool-count",
        "wrong-issue-count",
        "wrong-pair-count",
        "wrong-abstention",
        "wrong-reason-count",
        "pooled-not-sum",
        "unreduced",
        "out-of-range",
        "bad-display",
        "fractional-classified",
        "supported-null",
        "pooled-not-weighted",
        "overlap",
        "early-score",
        "score-at-holdout",
        "noncanonical-time",
        "duplicate",
        "trailing",
    ],
)
def test_bad_re_pinned_projection_is_never_served(endpoint, snapshots, monkeypatch, tmp_path, case):
    client, _, _ = endpoint
    _, rid, _, original, source = snapshots["MONDAY_GAP"]
    body = mutate(original, case)
    asset, marker, meta, pin = receipt(tmp_path, source, body, OWNER, rid)
    asset.write_bytes(body)
    marker.write_bytes(meta)
    configured(monkeypatch, tmp_path, rid, pin)
    denied(client.get(APPROVED, headers=COOKIE), 503, pin, rid, "raw-reason", "private-fixture")


def test_exact_windows_allow_score_before_validation_end_and_no_observations(
    endpoint, monkeypatch, tmp_path
):
    client, _, _ = endpoint
    window = WB
    # At the first possible scoring instant, later validation anchors remain hidden.
    pin = _pin(_issue(B, window))
    src, store = tmp_path / "src", tmp_path / "store"
    store.mkdir()
    mf, _ = _bundle(src, (pin,), cut=window.fit_at + timedelta(microseconds=1))
    approval = publish(src, store, mf, OWNER, RID)
    configured(monkeypatch, store, RID, approval)
    data = client.get(APPROVED, headers=COOKIE).json()["data"]
    assert data["pooled"]["counts"]["scored_count"] == 0
    assert data["pooled"]["counts"]["not_yet_issued_count"] > 0
    assert set(data["pooled"]["knn"].values()) == {None}


def test_corruption_after_warm_read_is_observed(endpoint, monkeypatch, snapshots, tmp_path):
    client, _, _ = endpoint
    _, rid, pin, body, source = snapshots["MONDAY_GAP"]
    asset, marker, meta, expected = receipt(tmp_path, source, body, OWNER, rid)
    assert expected == pin
    asset.write_bytes(body)
    marker.write_bytes(meta)
    configured(monkeypatch, tmp_path, rid, pin)
    assert client.get(APPROVED, headers=COOKIE).status_code == 200
    asset.write_bytes(body + b" ")
    denied(client.get(APPROVED, headers=COOKIE), 503, rid, pin)


def test_openapi_reports_are_distinct_no_parameters_beyond_cookie(endpoint):
    _, _, app = endpoint
    doc = app.openapi()
    op = doc["paths"][APPROVED]
    assert set(op) == {"get"}
    get = op["get"]
    assert get["operationId"] == "getAuthorizedApprovedFridayResearchReport"
    assert "requestBody" not in get
    assert [(p["in"], p["name"]) for p in get["parameters"]] == [("cookie", SESSION_COOKIE)]
    assert {"200", "400", "401", "403", "404", "503"} <= set(get["responses"])
    schemas = doc["components"]["schemas"]
    assert schemas["FridayResearchData"]["properties"]["target"]["const"] == "MONDAY_GAP"
    assert set(schemas["ApprovedFridayResearchData"]["properties"]["target"]["enum"]) == {
        "MONDAY_CLOSE",
        "MONDAY_GAP",
        "MONDAY_INTRADAY",
    }


@pytest.mark.parametrize(
    "kind,reason",
    [
        ("empty", None),
        ("dropped", "incomplete_features"),
        ("no_train", "no_training_rows"),
        ("too_few", "insufficient_training_rows"),
        ("no_target", "target_unavailable_at_score"),
        ("wrong_basis", "target_basis_mismatch"),
    ],
)
def test_legitimate_withheld_statuses_are_not_rejected(
    endpoint, monkeypatch, tmp_path, kind, reason
):
    client, _, _ = endpoint
    anchors = {
        "empty": (),
        "dropped": (A[-1],),
        "no_train": (A[-1],),
        "too_few": (A[0], A[-1]),
    }.get(kind, A)
    tape = _tape(())
    if kind == "wrong_basis":
        tape = _tape((replace(RAW[8 * 4 + 6], generation="different"),))
    selected = () if kind == "dropped" else EVIDENCE
    issue = _pin(_issue(anchors, WA, rows=selected))
    src, store = tmp_path / "source", tmp_path / "approved"
    store.mkdir()
    mf, _ = _bundle(src, (issue,), tape)
    approved = publish(src, store, mf, OWNER, RID)
    configured(monkeypatch, store, RID, approved)
    response = client.get(APPROVED, headers=COOKIE)
    assert response.status_code == 200
    data = response.json()["data"]
    assert canonical(data) == _read(src, mf)
    assert data["pooled"]["reason_counts"] == ({} if reason is None else {reason: 1})
    assert all(v is None for v in data["pooled"]["baseline"].values())

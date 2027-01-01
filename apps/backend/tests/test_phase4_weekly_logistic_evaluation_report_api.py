"""S96 actual S93/S94/S95 approval, registry and HTTP; identity SQL fixture only."""

import copy
import json
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction

import psycopg
import pytest
import test_phase4_friday_research_api as identity
import test_phase4_weekly_logistic_evaluation_report as s95

from autoaxe.adapters import friday_research_api as friday
from autoaxe.adapters import weekly_logistic_evaluation_report_api as api
from autoaxe.infrastructure import weekly_logistic_evaluation_report_registry as registry

PATH = "/api/v1/dashboard/authorized/weekly-logistic-evaluation-report/approved"
PREFIX = "AUTOAXE_WEEKLY_LOGISTIC_EVALUATION_REPORT_"
KEYS = ROOT, ID, REPORT, APPROVAL = tuple(
    PREFIX + name for name in ("REGISTRY_ROOT", "REPORT_ID", "REPORT_SHA256", "APPROVAL_SHA256")
)
COOKIE, endpoint = identity.COOKIE, identity.endpoint
OWNER, RID = s95.OWNER, s95.REPORT_ID
PRIVATE_FIELDS = {
    "owner_sha256",
    "issue_report_id",
    "issue_sha256",
    "issue_approval_sha256",
    "series_id",
    "rows",
}
DATA_KEYS = set(s95.FIELDS.split()) - PRIVATE_FIELDS


def configure(monkeypatch, root, pin, approval):
    for key, value in zip(KEYS, (str(root), RID, pin, approval), strict=True):
        monkeypatch.setenv(key, value)


@pytest.fixture
def authorized(endpoint, monkeypatch):
    client, db, app = endpoint
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    db.record["subject_ref"] = OWNER
    db.record["scopes"] = ["indicators:read", "workflows:read"]
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)
    return client, db, app


def publish(root, monkeypatch, *, outcomes=None, **archive_changes):
    issue, issue_pin, _, args = s95._args(root, **archive_changes)
    if outcomes is not None:
        args["outcome_rows"] = outcomes
    report = s95._build(args)
    approval = s95._approve(args, report)
    configure(monkeypatch, root, report.sha256, approval)
    return issue, issue_pin, report, approval, args


@pytest.fixture
def approved(tmp_path, monkeypatch):
    return publish(tmp_path, monkeypatch)


def denied(response, status, *hidden):
    assert response.status_code == status, response.text
    assert response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {"error"}
    assert response.json()["error"]["request_id"] == response.headers["x-request-id"]
    assert all(str(value) not in response.text for value in hidden)


def public(report):
    source = json.loads(report.payload)
    return {k: source[k] for k in DATA_KEYS}


def test_actual_owner_exact_approved_aggregate_fresh_authority_only(authorized, approved):
    client, db, _ = authorized
    issue, issue_pin, report, approval, args = approved
    original = json.loads(report.payload)
    for response in (
        client.get(PATH, headers={**COOKIE, "X-Owner-Subject": "untrusted-claimed-owner"}),
        client.get(PATH, headers=COOKIE),
    ):
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        wire = response.json()
        assert set(wire) == {"data", "meta"} and set(wire["data"]) == DATA_KEYS
        assert wire["data"] == public(report)
        assert wire["meta"] == {
            "request_id": response.headers["x-request-id"],
            "schema_version": 1,
            "source": "synthetic_fixture",
            "permission": "fixture_only",
            "report_kind": "approved_registry",
        }
        assert original["rows"][0]["status"] == "SCORED"
        assert not PRIVATE_FIELDS.intersection(wire["data"])
        for secret in (
            OWNER,
            RID,
            args["registry_root"],
            original["owner_sha256"],
            original["issue_report_id"],
            issue.sha256,
            issue_pin,
            report.sha256,
            approval,
            original["series_id"],
            "untrusted-claimed-owner",
        ):
            assert str(secret) not in response.text
    assert db.connections == ["identity", "identity"]
    # Authorization may take a SELECT ... FOR UPDATE lock; no SQL write.
    assert not any(query.lstrip().startswith(("UPDATE", "INSERT", "DELETE")) for query in db.calls)


@pytest.mark.parametrize("target", ["MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"])
@pytest.mark.parametrize(
    "kind",
    [
        "scored",
        "unresolved",
        "empty",
        "feature_dropped",
        "fit_abstained",
        "projection",
        "saturated",
    ],
)
def test_actual_approval_each_target_support_and_null_metrics(
    authorized, tmp_path, monkeypatch, target, kind
):
    client, _, _ = authorized
    anchors = s95.ANCHORS if kind == "empty" else s95.PINS
    # All three target returns are positive with this train-only tape.
    single_class = tuple(
        replace(row, price=Decimal(200 if row.ref.endswith("-open") else 300))
        if row.ref.endswith(("-open", "-close"))
        else row
        for row in s95.TRAIN
    )
    raw = {
        "empty": s95.TRAIN,
        "feature_dropped": s95.TRAIN,
        "fit_abstained": (*single_class, s95.V_FIX),
        "projection": (*s95.TRAIN, replace(s95.V_FIX, price=Decimal("1e400"))),
        "saturated": (*s95.REVERSE, replace(s95.V_FIX, price=Decimal(100000))),
    }.get(kind, s95.RAW)
    outcomes = () if kind == "unresolved" else (s95.OPEN, s95.CLOSE)
    _, _, report, _, _ = publish(
        tmp_path, monkeypatch, outcomes=outcomes, target=target, anchors=anchors, issue_rows=raw
    )
    response = client.get(PATH, headers=COOKIE)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data == public(report)
    c = data["counts"]
    assert c["not_yet_issued_count"] == 0
    if kind == "scored":
        assert c["scored_count"] == c["paired_count"] == 1
        assert all(metric is not None for metric in data["logistic"].values())
    else:
        assert c["scored_count"] == 0
        assert all(
            metric is None for model in ("baseline", "logistic") for metric in data[model].values()
        )
    if kind == "fit_abstained":
        assert c["logistic_abstained_count"] == c["baseline_abstained_count"] == 1
    if kind in ("projection", "saturated"):
        assert c["logistic_abstained_count"] == 1 and c["baseline_abstained_count"] == 0
    if kind == "feature_dropped":
        assert c["feature_dropped_count"] == 1
    if kind == "unresolved":
        assert c["unresolved_count"] == c["paired_count"] == 1
    if kind == "empty":
        assert c["validation_count"] == 0


@pytest.mark.parametrize("up", [False, True])
def test_actual_minsubnormal_exact_brier_decimal34_without_float_conversion(
    authorized, tmp_path, monkeypatch, up
):
    client, _, _ = authorized
    raw = (*s95.REVERSE, replace(s95.V_FIX, price=Decimal(7244)))
    close = replace(s95.CLOSE, price=Decimal(121 if up else 120))
    _, _, report, _, _ = publish(tmp_path, monkeypatch, issue_rows=raw, outcomes=(s95.OPEN, close))
    response = client.get(PATH, headers=COOKIE)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data == public(report)
    metric = data["logistic"]
    assert Fraction(*map(int, metric["brier_exact"])) == (Fraction(1, 2**1074) - int(up)) ** 2
    assert Decimal(metric["log_loss"]) > 0
    if up:
        assert metric["brier"] == "1e0"  # Exact loss remains strictly less than one.
    else:
        assert Decimal(metric["brier"]) > 0 and Decimal(metric["brier"]).adjusted() < -640


@pytest.mark.parametrize(
    "key,value",
    [
        ("revoked_at", identity.NOW),
        ("grant_revoked", identity.NOW),
        ("idle_expires_at", identity.NOW),
        ("absolute_expires_at", identity.NOW),
        ("current_version", 5),
        ("scopes", ["indicators:read"]),
        ("scopes", ["workflows:read"]),
        ("scopes", []),
    ],
)
def test_reauthorize_each_read_after_warm_valid_approval(authorized, approved, key, value):
    client, db, _ = authorized
    assert client.get(PATH, headers=COOKIE).status_code == 200
    db.record[key] = value
    denied(client.get(PATH, headers=COOKIE), 401, RID)
    assert len(db.connections) == 2


def test_auth_before_any_selector_or_registry_access(authorized, monkeypatch):
    client, db, _ = authorized

    def forbidden(*args, **kwargs):
        pytest.fail("unauthorized or parameterized request reached local registry")

    monkeypatch.setattr(api, "_selected_report", forbidden)
    denied(client.get(PATH, params={"report": RID}), 401, RID)
    denied(client.request("GET", PATH, content=b"private-body"), 401, "private-body")
    db.record["scopes"] = ["indicators:read"]
    denied(client.get(PATH, headers=COOKIE, params={"report": RID}), 401, RID)
    db.record["scopes"] = ["indicators:read", "workflows:read"]
    db.record["subject_ref"] = "other-owner"
    denied(
        client.request("GET", PATH, headers=COOKIE, content=b"private-body"), 403, "private-body"
    )
    db.record["subject_ref"] = OWNER
    denied(client.get(PATH, headers=COOKIE, params={"report": RID}), 400, RID)
    denied(
        client.request("GET", PATH, headers=COOKIE, content=b"private-body"), 400, "private-body"
    )


@pytest.mark.parametrize("owner", [None, "another-owner", "non-ascii-\N{SNOWMAN}"])
def test_configured_owner_not_claimed_role_or_header(authorized, approved, monkeypatch, owner):
    client, db, _ = authorized
    if owner is None:
        monkeypatch.delenv("AUTOAXE_OWNER_SUBJECT_REF")
    else:
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
    db.record["role"] = "security_admin"
    denied(client.get(PATH, headers={**COOKIE, "X-Owner-Subject": OWNER}), 403, OWNER)


def test_identity_authority_failure_no_cached_report(authorized, approved, monkeypatch):
    client, _, _ = authorized
    assert client.get(PATH, headers=COOKIE).status_code == 200

    def broken(*args, **kwargs):
        raise psycopg.OperationalError("secret-identity-path")

    monkeypatch.setattr(friday.psycopg, "connect", broken)
    denied(client.get(PATH, headers=COOKIE), 503, "secret-identity-path")


def test_absent_configuration_404_and_no_demo_fallback(authorized, monkeypatch):
    client, _, _ = authorized

    def forbidden(*args, **kwargs):
        pytest.fail("missing configuration attempted to load report")

    monkeypatch.setattr(api, "read_approved_weekly_logistic_evaluation_report", forbidden)
    denied(client.get(PATH, headers=COOKIE), 404)


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("value", [None, ""])
def test_partial_or_empty_configuration_fails_closed(authorized, approved, monkeypatch, key, value):
    client, _, _ = authorized
    if value is None:
        monkeypatch.delenv(key)
    else:
        monkeypatch.setenv(key, value)
    denied(client.get(PATH, headers=COOKIE), 503, RID)


@pytest.mark.parametrize(
    "key,value",
    [(ROOT, "relative/root"), (ID, "../private-file"), (REPORT, "F" * 64), (APPROVAL, "1" * 64)],
)
def test_malformed_or_wrong_configuration_fails_closed(
    authorized, approved, monkeypatch, key, value
):
    client, _, _ = authorized
    monkeypatch.setenv(key, value)
    denied(client.get(PATH, headers=COOKIE), 503, value)


def test_registry_only_cold_read_after_issue_assets_absent(authorized, approved, monkeypatch):
    client, _, _ = authorized
    issue, _, report, _, args = approved
    root = args["registry_root"]
    for source_file in s95._paths(root, issue):
        source_file.unlink()
    before = s95._snapshot(root)

    def forbidden(*args, **kwargs):
        pytest.fail("approved read re-evaluated an absent issue")

    monkeypatch.setattr(registry, "build_approved_weekly_logistic_evaluation_report", forbidden)
    response = client.get(PATH, headers=COOKIE)
    assert response.status_code == 200 and response.json()["data"] == public(report)
    assert before == s95._snapshot(root)


@pytest.mark.parametrize("which", ["asset", "marker"])
def test_corrupt_or_missing_approved_files_no_repair_or_fallback(authorized, approved, which):
    client, _, _ = authorized
    _, _, report, _, args = approved
    marker, asset = s95._report_paths(args["registry_root"], report)
    path = asset if which == "asset" else marker
    original = path.read_bytes()
    assert client.get(PATH, headers=COOKIE).status_code == 200
    path.write_bytes(b"tampered-private-evidence")
    denied(client.get(PATH, headers=COOKIE), 503, "tampered-private-evidence", RID, report.sha256)
    assert path.read_bytes() == b"tampered-private-evidence"
    path.unlink()
    denied(client.get(PATH, headers=COOKIE), 503, RID, report.sha256)
    assert not path.exists()
    path.write_bytes(original)
    assert client.get(PATH, headers=COOKIE).status_code == 200


def test_repinned_inconsistent_report_rejects_even_if_all_hashes_match(
    authorized, approved, monkeypatch
):
    client, _, _ = authorized
    _, _, report, _, args = approved
    root = args["registry_root"]
    raw = json.loads(report.payload)
    raw["baseline"]["brier_exact"] = ["0", "1"]
    body = s95.canonical(raw)
    pin = s95.digest(body)
    forged = s95.report_module.WeeklyLogisticEvaluationReport(body, pin)
    receipt = s95._marker(forged)
    marker, asset = s95._report_paths(root, forged)
    marker.write_bytes(receipt)
    asset.write_bytes(body)
    configure(monkeypatch, root, pin, s95.digest(receipt))
    denied(client.get(PATH, headers=COOKIE), 503, pin)
    assert marker.read_bytes() == receipt and asset.read_bytes() == body


@pytest.mark.parametrize(
    "path,value",
    [
        (("schema",), "unsupported-version"),
        (("scope",), "real"),
        (("external_order_allowed",), 0),
        (("mode",), "PRE_CLOSE"),
        (("target",), "UNKNOWN"),
        (("model_version",), "unknown"),
        (("n_train",), True),
        (("n_train",), 1025),
        (("up_count",), -1),
        (("counts", "scored_count"), True),
        (("counts", "not_yet_issued_count"), 1),
        (("counts", "paired_count"), 0),
        (("counts", "validation_count"), 0),
        (("counts", "baseline_abstained_count"), 1),
        (("fit_reason",), "single_training_class"),
        (("baseline_reason",), "single_training_class"),
        (("baseline_probability_exact",), ["0", "0"]),
        (("baseline_probability_exact",), ["2", "4"]),
        (("baseline_probability_exact",), ["01", "2"]),
        (("baseline_probability_exact",), ["1\n", "2"]),
        (("baseline_probability_exact",), [1, 2]),
        (("baseline_probability_exact",), ["1" * 701, "2"]),
        (("baseline_probability_exact",), ["1", "3"]),
        (("baseline_probability_exact",), None),
        (("window", "fit_at"), "2025-02-30T14:30:00Z"),
        (("window", "fit_at"), "2025-02-01T00:00:00.000000Z"),
        (("score_at",), "2025-05-05T13:30:00+00:00"),
        (("score_at",), "2025-05-05T13:30:00Z\n"),
        (("score_at",), "2025-02-01T00:00:00Z"),
        (("holdout_start",), "2025-02-01T00:00:00Z"),
        (("logistic", "brier_exact"), ["0", "1"]),
        (("logistic", "brier_exact"), ["1", "1"]),
        (("logistic", "accuracy_exact"), ["1", "2"]),
        (("logistic", "accuracy_exact"), ["1", "0"]),
        (("logistic", "brier"), "0"),
        (("logistic", "brier"), "2e0"),
        (("logistic", "accuracy"), "-1e0"),
        (("logistic", "accuracy"), "2e0"),
        (("logistic", "log_loss"), "0"),
        (("logistic", "log_loss"), "1e-1001"),
        (("logistic", "log_loss"), "10e-1"),
        (("logistic", "log_loss"), "1e-0"),
        (("logistic", "log_loss"), "1e+0"),
        (("logistic", "log_loss"), "1e0\n"),
        (("logistic", "log_loss"), 1),
        (("logistic", "log_loss"), None),
        (("rows",), []),
        (("owner_sha256",), "1" * 64),
        (("logistic", "up"), True),
    ],
)
def test_public_dto_rejects_invalid_shape_partition_and_text(approved, path, value):
    _, _, report, _, _ = approved
    data = copy.deepcopy(public(report))
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValueError):
        api.ApprovedWeeklyLogisticEvaluationData.model_validate(data, strict=True)


def test_meta_literal_native_and_every_public_field_required(authorized, approved):
    client, _, _ = authorized
    response = client.get(PATH, headers=COOKIE)
    envelope = response.json()
    for key in envelope["meta"]:
        bad = copy.deepcopy(envelope)
        del bad["meta"][key]
        with pytest.raises(ValueError):
            api.ApprovedWeeklyLogisticEvaluationResponse.model_validate(bad, strict=True)
    for key in envelope["data"]:
        bad = copy.deepcopy(envelope)
        del bad["data"][key]
        with pytest.raises(ValueError):
            api.ApprovedWeeklyLogisticEvaluationResponse.model_validate(bad, strict=True)
    for invalid in (True, 1.0, "1", 2):
        bad = copy.deepcopy(envelope)
        bad["meta"]["schema_version"] = invalid
        with pytest.raises(ValueError):
            api.ApprovedWeeklyLogisticEvaluationResponse.model_validate(bad, strict=True)


def test_actual_openapi_operation_has_no_selector_or_request_body_and_declares_errors(authorized):
    _, _, app = authorized
    route = app.openapi()["paths"][PATH]["get"]
    assert route["operationId"] == "getAuthorizedApprovedWeeklyLogisticEvaluationReport"
    assert "requestBody" not in route
    assert len(route.get("parameters", [])) == 1 and route["parameters"][0]["in"] == "cookie"
    assert {"200", "400", "401", "403", "404", "503"} <= set(route["responses"])

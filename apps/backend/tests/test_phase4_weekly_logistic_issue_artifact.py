"""S83: portable canonical S79 issuance artifact and raw-only reproducibility."""

import base64
import builtins
import json
import os
import subprocess
import sys
from dataclasses import FrozenInstanceError, fields, replace
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal, Inexact, Rounded, localcontext
from hashlib import sha256
from math import isfinite
from pathlib import Path

import pytest
from test_phase4_weekly_correlation import (
    ANCHORS,
    FIT,
    HOLD,
    PLAN,
    SERIES,
    US,
    _fix,
    _pairs,
    _raw,
    _t,
)
from test_phase4_weekly_logistic_inputs import PINS, TRAIN, V_FIX, H, V
from test_phase4_weekly_logistic_issue import LONG_PLAN, REVERSE

from autoaxe.domain import weekly_logistic_issue_artifact as artifact_module
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_fold import WeeklyAnchor, build_weekly_fold
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_issue import issue_development_logistic
from autoaxe.domain.weekly_manifest import POLICY_VERSION
from autoaxe.domain.weekly_preprocessing import PREPROCESSING_VERSION
from autoaxe.domain.weekly_research import resolve_weekly_inputs
from autoaxe.domain.workflow_calendar import XNYS_VERSION

D = Decimal
OFFSET = timezone(timedelta(hours=5, minutes=45))


def _args(rows=(*TRAIN, V_FIX), **changes):
    return (
        dict(series_id=SERIES, target="MONDAY_INTRADAY", plan=PLAN, anchors=PINS, rows=rows)
        | changes
    )


def build(rows=(*TRAIN, V_FIX), **changes):
    return artifact_module.build_weekly_logistic_issue_artifact(**_args(rows, **changes))


def verify(artifact, rows=(*TRAIN, V_FIX), *, payload=None, pin=None, **changes):
    return artifact_module.verify_weekly_logistic_issue_artifact(
        expected_payload=artifact.payload if payload is None else payload,
        trusted_sha256=artifact.sha256 if pin is None else pin,
        **_args(rows, **changes),
    )


def _canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _unique_object(pairs):
    obj = dict(pairs)
    assert len(obj) == len(pairs), "artifact contains duplicate keys"
    return obj


def _reject_json_number(value):
    pytest.fail(f"artifact used a noninteger JSON number rather than exact numeric text: {value}")


def decode(artifact):
    assert type(artifact.payload) is bytes and type(artifact.sha256) is str
    assert artifact.sha256 == sha256(artifact.payload).hexdigest()
    result = json.loads(
        artifact.payload.decode("utf-8"),
        object_pairs_hook=_unique_object,
        parse_float=_reject_json_number,
        parse_constant=_reject_json_number,
    )
    assert artifact.payload == _canonical(result)
    assert result["format_version"] == "weekly-logistic-issue-v1"
    assert result["scope"] == "synthetic-development"
    assert result["external_order_allowed"] is False
    assert result["calendar_version"] == XNYS_VERSION
    assert result["policy_version"] == POLICY_VERSION
    assert result["scaler_version"] == PREPROCESSING_VERSION
    assert set(result) == {
        "format_version",
        "scope",
        "external_order_allowed",
        "calendar_version",
        "policy_version",
        "scaler_version",
        "series_id",
        "target",
        "window",
        "holdout_start",
        "fit",
        "training",
        "n_validation",
        "predictions",
    }
    return result


def _compact_decimal(value):
    if value is None:
        return None
    if value.is_zero():
        return "0"
    sign, digits, exponent = value.as_tuple()
    digits = list(digits)
    while digits[-1] == 0:
        digits.pop()
        exponent += 1
    return ("-" if sign else "") + "".join(map(str, digits)) + "e" + str(exponent)


def _decimal(wire, expected):
    if expected is None:
        assert wire is None
    else:
        assert type(wire) is str and D(wire) == expected
        assert wire == _compact_decimal(expected)


def _float(wire, expected):
    if expected is None:
        assert wire is None
    else:
        assert type(wire) is str and isfinite(expected)
        assert wire == expected.hex()
        assert float.fromhex(wire).hex() == expected.hex()


def _instant(wire, expected):
    assert wire == expected.isoformat().replace("+00:00", "Z")
    assert datetime.fromisoformat(wire) == expected


def _anchor(wire, expected):
    assert wire["friday"] == expected.friday.isoformat()
    _instant(wire["cutoff"], expected.cutoff)


def _feature(wire, expected):
    if expected is None:
        assert wire is None
        return
    assert set(wire) == {
        "series_id",
        "ref",
        "revision",
        "event_at",
        "available_at",
        "ingested_at",
        "price",
        "currency",
        "adjustment",
        "generation",
        "final",
    }
    for key in ("series_id", "ref", "revision", "currency", "adjustment", "generation", "final"):
        assert wire[key] == getattr(expected, key)
    for key in ("event_at", "available_at", "ingested_at"):
        _instant(wire[key], getattr(expected, key))
    _decimal(wire["price"], expected.price)


def _assert_actual(document, args):
    actual = issue_development_logistic(**args)
    fitted = actual.fit
    assert (document["series_id"], document["target"], document["n_validation"]) == (
        fitted.series_id,
        fitted.target,
        actual.n_validation,
    )
    _instant(document["window"]["fit_at"], fitted.window.fit_at)
    _instant(document["window"]["validation_end"], fitted.window.validation_end)
    _instant(document["holdout_start"], fitted.holdout_start)
    fit = document["fit"]
    assert fit["model_version"] == fitted.model_version
    assert (fit["n_train"], fit["iterations"], fit["reason"]) == (
        fitted.n_train,
        fitted.iterations,
        fitted.reason,
    )
    _float(fit["intercept_hex"], fitted.intercept)
    _float(fit["coefficient_hex"], fitted.coefficient)
    if fitted.preprocessing is None:
        assert fit["preprocessing"] is None
    else:
        source, view = fitted.preprocessing, fit["preprocessing"]
        _instant(view["fit_at"], source.fit_at)
        assert view["basis"] == list(source.basis) and view["train_refs"] == list(source.train_refs)
        assert view["version"] == source.version and view["abstention"] == source.abstention
        for key in ("mean", "stddev", "scale"):
            _decimal(view[key], getattr(source, key))
    if fitted.diagnostics is None:
        assert fit["diagnostics"] is None
    else:
        diag = fit["diagnostics"]
        assert diag["within_tolerance"] is fitted.diagnostics.within_tolerance
        for key in (
            "data_loss",
            "penalty",
            "objective",
            "grad_intercept",
            "grad_coefficient",
            "residual_inf",
        ):
            _float(diag[key + "_hex"], getattr(fitted.diagnostics, key))
    # Independent projection from existing S05 exact raw fixture, restricted
    # to the training cut. S83 must retain even a withheld training cohort.
    cut = fitted.window.fit_at
    train = build_weekly_fold(
        args["series_id"],
        args["target"],
        tuple(a for a in args["anchors"] if a.cutoff < cut),
        tuple(
            r
            for r in args["rows"]
            if r.series_id == args["series_id"] and r.available_at < cut and r.ingested_at < cut
        ),
        cut,
        fitted.window.validation_end,
    ).train
    assert len(document["training"]) == len(train) == fitted.n_train
    for item, row in zip(document["training"], train, strict=True):
        _anchor(item["anchor"], row.anchor)
        _feature(item["feature"], row.feature)
        label = item["label"]
        assert label["target_id"] == row.label.target_id and label["refs"] == list(row.label.refs)
        assert label["up"] is row.label.up
        _decimal(label["return_pct"], row.label.return_pct)
        _instant(label["known_at"], row.label.known_at)
        fixed = resolve_weekly_inputs(
            row.anchor.friday, args["series_id"], row.anchor.cutoff, cut - US, args["rows"]
        )
        picks = {
            "MONDAY_GAP": (fixed.monday_open,),
            "MONDAY_CLOSE": (fixed.monday_close,),
            "MONDAY_INTRADAY": (fixed.monday_open, fixed.monday_close),
        }[args["target"]]
        assert len(item["target_fixes"]) == len(picks)
        for wire, selected in zip(item["target_fixes"], picks, strict=True):
            assert selected is not None
            _feature(wire, selected)
    assert len(document["predictions"]) == len(actual.predictions)
    for item, row in zip(document["predictions"], actual.predictions, strict=True):
        assert set(item) == {"anchor", "feature", "x_hex", "probability_hex", "reason"}
        _anchor(item["anchor"], row.anchor)
        _feature(item["feature"], row.feature)
        _float(item["x_hex"], row.x)
        _float(item["probability_hex"], row.probability)
        assert item["reason"] == row.reason
    return actual


@pytest.mark.parametrize("target", ("MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"))
def test_canonical_issuance_matches_actual_train_fit_preprocessing_and_validation_bits(target):
    rows = (*_raw((100, 200, 300, 400), (100, 210, 270, 400), (95, 205, 290, 401)), V_FIX)
    expected = build(rows, target=target)
    body = decode(expected)
    _assert_actual(body, _args(rows, target=target))
    assert body["fit"]["model_version"] == "weekly-logistic-l2-c1-v1"
    assert len(body["training"]) == 4
    assert "label" not in body["predictions"][0]
    assert "outcome" not in body["predictions"][0]
    assert verify(expected, rows, target=target) == expected
    assert build(rows[::-1], anchors=PINS[::-1], target=target) == expected


@pytest.mark.parametrize(
    "source,price,reason",
    [
        (TRAIN, "455", None),
        (REVERSE, "7244", None),
        (TRAIN, "460", "probability_saturated"),
        (REVERSE, "7300", "probability_saturated"),
        (TRAIN, "1.77e309", "nonfinite_logit"),
        (TRAIN, "1e400", "unsupported_projection"),
        (TRAIN, "100." + "0" * 399 + "1", "unsupported_projection"),
        (TRAIN, "1e-1000000", None),
    ],
)
def test_every_float_hex_or_withheld_reason_includes_frozen_exact_price_even_extreme_scale(
    source, price, reason
):
    feature = replace(V_FIX, price=D(price))
    rows = (*source, feature)
    artifact = build(rows)
    body = decode(artifact)
    actual = _assert_actual(body, _args(rows))
    item = body["predictions"][0]
    assert item["reason"] == reason and item["feature"]["ref"] == feature.ref
    assert D(item["feature"]["price"]) == feature.price
    assert verify(artifact, rows) == artifact
    if price == "7244":
        assert actual.predictions[0].probability == float.fromhex("0x0.0000000000001p-1022")
        assert item["probability_hex"] == "0x0.0000000000001p-1022"
    if price == "455":
        assert item["probability_hex"] == (1 - 2**-53).hex()
    if price == "1e-1000000":
        assert item["feature"]["price"] == "1e-1000000" and len(artifact.payload) < 30000
    if reason in {"nonfinite_logit", "probability_saturated"}:
        assert item["x_hex"] is not None and item["probability_hex"] is None
    if reason == "unsupported_projection":
        assert item["x_hex"] is item["probability_hex"] is None


def test_predeclared_validation_rows_retained_without_validation_truth():
    second = _fix(_t("2026-04-10", "20:00"), 99, "second-available")
    second_anchor = WeeklyAnchor(second.event_at.date(), second.event_at)
    third = WeeklyAnchor(_t("2026-04-17", "20:00").date(), _t("2026-04-17", "20:00"))
    closed = WeeklyAnchor(_t("2026-04-03", "20:00").date(), _t("2026-04-03", "20:00"))
    anchors = (*ANCHORS, V, closed, second_anchor, third)
    rows = (*TRAIN, V_FIX, second)
    args = _args(rows, plan=LONG_PLAN, anchors=anchors)
    result = artifact_module.build_weekly_logistic_issue_artifact(**args)
    body = decode(result)
    _assert_actual(body, args)
    assert [row["reason"] for row in body["predictions"]] == [
        None,
        "feature_unavailable",
        None,
        "feature_unavailable",
    ]
    assert all(
        body["predictions"][i][k] is None
        for i in (1, 3)
        for k in ("feature", "x_hex", "probability_hex")
    )


@pytest.mark.parametrize(
    "source,reason,n_train",
    [
        ((), "insufficient_training_rows", 0),
        (TRAIN[:3], "insufficient_training_rows", 1),
        (_pairs((90, 90, 110, 110), (0, 0, 0, 0)), "single_training_class", 4),
        (_pairs((100, 100, 100, 100), (0, 0, 1, 1)), "constant_training_feature", 4),
        (
            _pairs((100, 200, 300, D("300." + "0" * 27 + "1")), (0, 0, 1, 1)),
            "unsupported_projection",
            4,
        ),
    ],
)
def test_withheld_fit_has_no_provisional_coefficients_but_mature_training_lineage_is_retained(
    source, reason, n_train
):
    # Conflicting validation payload was never selected by S79. It cannot
    # leak into the artifact just because all predictions are withheld.
    bad = (replace(V_FIX, price=D(1), generation="wrong"), replace(V_FIX, price=D(999)))
    rows = (*source, *bad)
    artifact = build(rows)
    body = decode(artifact)
    _assert_actual(body, _args(rows))
    assert artifact == build(source)
    assert len(body["training"]) == n_train
    assert body["fit"]["reason"] == reason
    assert all(
        body["fit"][k] is None
        for k in ("intercept_hex", "coefficient_hex", "diagnostics", "preprocessing")
    )
    row = body["predictions"][0]
    assert (
        row["reason"] == "fit_abstained"
        and row["feature"] is row["x_hex"] is row["probability_hex"] is None
    )
    assert verify(artifact, rows) == artifact


def test_no_validation_anchors_still_binds_actual_development_train_fit_without_forecasts():
    artifact = build(TRAIN, anchors=ANCHORS)
    body = decode(artifact)
    _assert_actual(body, _args(TRAIN, anchors=ANCHORS))
    assert body["n_validation"] == 0 and body["predictions"] == []
    assert body["fit"]["reason"] is None and len(body["training"]) == 4


def test_ignored_validation_monday_holdout_and_future_corrections_do_not_change_the_artifact():
    original = build()
    # Validation Monday conflicts and holdout feature conflict are outside the
    # admitted training or frozen Friday issue. Neither may appear in bytes.
    unexpected = (
        _fix(_t("2026-03-30", "13:30"), 999, "validation-open-unseen"),
        _fix(_t("2026-03-30", "20:00"), 1, "validation-close-unseen-a"),
        _fix(_t("2026-03-30", "20:00"), 999, "validation-close-unseen-b"),
        _fix(HOLD, "1e400", "holdout-a"),
        _fix(HOLD, 1, "holdout-b"),
        replace(V_FIX, available_at=FIT + US, revision=2, ref="later-validation"),
        replace(TRAIN[-1], available_at=FIT, revision=3, ref="later-training"),
        replace(TRAIN[0], ingested_at=FIT, revision=4, price=D("1e1025"), ref="future-price"),
    )
    assert build((*unexpected, *TRAIN, V_FIX), anchors=(*PINS, H, H)) == original
    for item in unexpected:
        assert item.ref.encode("utf-8") not in original.payload
    assert verify(original, (*unexpected, *TRAIN, V_FIX), anchors=(*PINS, H, H)) == original


def test_changed_admitted_training_label_reference_binds_pin_even_when_s79_fit_is_equal():
    original = build()
    changed_label = replace(TRAIN[-1], ref="changed-admitted-label-reference")
    rows = (*TRAIN[:-1], changed_label, V_FIX)
    # Same exact labels/probabilities produce identical S79 result, but the
    # admitted target receipt provenance has changed and must be bound.
    assert issue_development_logistic(**_args(rows)) == issue_development_logistic(**_args())
    altered = build(rows)
    assert altered.sha256 != original.sha256
    assert decode(altered)["training"][-1]["label"]["refs"][-1] == changed_label.ref
    with pytest.raises(ValueError):
        verify(original, rows)


def test_changed_admitted_training_and_validation_prices_or_clock_receipts_change_pin():
    baseline = build()
    timely_label = replace(TRAIN[-1], available_at=TRAIN[-1].available_at + US)
    training = (*TRAIN[:-1], timely_label, V_FIX)
    assert build(training).sha256 != baseline.sha256
    selected = replace(V_FIX, ref="admitted-feature-identity", revision=9, price=D(170))
    altered = build((*TRAIN, selected))
    assert altered.sha256 != baseline.sha256
    body = decode(altered)
    assert body["predictions"][0]["feature"]["revision"] == 9
    assert (
        body["predictions"][0]["probability_hex"]
        != decode(baseline)["predictions"][0]["probability_hex"]
    )
    for rows in (training, (*TRAIN, selected), (*TRAIN[:-1], V_FIX)):
        with pytest.raises(ValueError):
            verify(baseline, rows)


def test_equivalent_decimal_spellings_context_flags_and_utc_aliases_preserve_canonical_bytes():
    baseline = build()
    shifted = tuple(replace(a, cutoff=a.cutoff.astimezone(OFFSET)) for a in PINS)
    rows = tuple(
        replace(
            r,
            event_at=r.event_at.astimezone(OFFSET),
            available_at=r.available_at.astimezone(OFFSET),
            ingested_at=r.ingested_at.astimezone(OFFSET),
            price=D(str(r.price) + ".000"),
        )
        for r in (*TRAIN, V_FIX)[::-1]
    )
    plan = DevelopmentPlan(
        HOLD.astimezone(OFFSET), (BaselineWindow(FIT.astimezone(OFFSET), HOLD.astimezone(OFFSET)),)
    )
    assert build(rows, anchors=shifted, plan=plan) == baseline
    for sticky in (False, True):
        with localcontext() as ctx:
            ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax = 3, ROUND_DOWN, -9, 9
            ctx.traps[Inexact] = ctx.traps[Rounded] = True
            ctx.clear_flags()
            ctx.flags[Inexact] = sticky
            saved = (ctx.flags.copy(), ctx.traps.copy(), ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax)
            assert build(rows, anchors=shifted, plan=plan) == baseline
            assert verify(baseline, rows, anchors=shifted, plan=plan) == baseline
            assert (ctx.flags, ctx.traps, ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax) == saved


def test_forged_model_prediction_provenance_or_header_is_rejected_even_with_recomputed_pin():
    authentic = build()
    mutations = (
        lambda b: b["fit"].update(intercept_hex="0x1.0000000000000p+1"),
        lambda b: b["fit"]["diagnostics"].update(objective_hex="0x1.0000000000000p+0"),
        lambda b: b["fit"]["preprocessing"].update(mean="1e0"),
        lambda b: b["predictions"][0].update(probability_hex="0x1.0000000000000p-1"),
        lambda b: b["predictions"][0]["feature"].update(ref="forged-friday"),
        lambda b: b["training"][0]["label"].update(refs=["forged-open", "forged-close"]),
        lambda b: b.update(scope="live"),
        lambda b: b.update(external_order_allowed=True),
        lambda b: b.update(holdout_start="2026-04-17T20:00:00Z"),
    )
    for mutate in mutations:
        parsed = decode(authentic)
        mutate(parsed)
        payload = _canonical(parsed)
        assert payload != authentic.payload
        with pytest.raises(ValueError):
            verify(authentic, payload=payload, pin=sha256(payload).hexdigest())


def test_exact_bytes_not_semantic_json_and_expected_payload_never_parsed(monkeypatch):
    authentic = build()
    # Semantically equivalent but noncanonical bytes must not be accepted.
    pretty = json.dumps(decode(authentic), indent=2, ensure_ascii=False).encode("utf-8")
    malformed = b"not JSON\x00\xff"

    def forbidden(*args, **kwargs):
        pytest.fail("verification attempted to deserialize caller-controlled artifact")

    with monkeypatch.context() as guard:
        guard.setattr(json, "loads", forbidden)
        assert verify(authentic) == authentic
        for payload in (pretty, authentic.payload + b"\n", malformed):
            with pytest.raises(ValueError):
                verify(authentic, payload=payload, pin=sha256(payload).hexdigest())


@pytest.mark.parametrize(
    "bad", ["", "A" * 64, "g" * 64, "0" * 63, "0" * 65, "0" * 64, 123, b"0" * 64]
)
def test_pin_syntax_or_digest_must_match_before_raw_model_recomputation(monkeypatch, bad):
    authentic = build()

    def forbidden(*args, **kwargs):
        pytest.fail("invalid external pin reached actual S79 recomputation")

    monkeypatch.setattr(artifact_module, "issue_development_logistic", forbidden)
    with pytest.raises(ValueError):
        verify(authentic, pin=bad)


@pytest.mark.parametrize("kind", ["empty", "large", "bytearray", "str", "memoryview", "none"])
def test_bad_expected_payload_type_and_size_fail_before_model_recomputation(monkeypatch, kind):
    valid = build()
    raw = {
        "empty": b"",
        "large": b"a" * (8 * 1024 * 1024 + 1),
        "bytearray": bytearray(valid.payload),
        "str": valid.payload.decode("utf-8"),
        "memoryview": memoryview(valid.payload),
        "none": None,
    }[kind]

    def forbidden(*args, **kwargs):
        pytest.fail("invalid supplied artifact bytes reached S79 recomputation")

    monkeypatch.setattr(artifact_module, "issue_development_logistic", forbidden)
    with pytest.raises(ValueError):
        artifact_module.verify_weekly_logistic_issue_artifact(
            expected_payload=raw, trusted_sha256=valid.sha256, **_args()
        )


@pytest.mark.parametrize(
    "feature",
    [
        replace(V_FIX, revision=True),
        replace(V_FIX, revision=2.0),
        replace(V_FIX, revision=2**53),
        replace(V_FIX, final=1),
        replace(V_FIX, ref=" "),
        replace(V_FIX, ref="é" * 2049),
        replace(V_FIX, price=D("1e-1000001")),
        replace(V_FIX, price=D("1." + "2" * 1024)),
    ],
)
def test_artifact_selected_price_id_native_revision_final_and_compact_decimal_bounds(feature):
    with pytest.raises(ValueError):
        build((*TRAIN, feature))


def test_limits_utf8_identifier_bytes_and_max_safe_revision_are_inclusive_for_selected_feature():
    mark = replace(V_FIX, ref="é" * 2048, revision=2**53 - 1)
    artifact = build((*TRAIN, mark))
    wire = decode(artifact)["predictions"][0]["feature"]
    assert wire["ref"] == mark.ref and len(wire["ref"].encode("utf-8")) == 4096
    assert wire["revision"] == 2**53 - 1
    assert verify(artifact, (*TRAIN, mark)) == artifact


def test_raw_s79_tape_bounds_and_no_extra_holdout_payload_serialized():
    baseline = build()
    anchors = (*PINS, *((H,) * (1024 - len(PINS))))
    rows = (*TRAIN, V_FIX)
    irrelevant = replace(V_FIX, series_id="offscope")
    padded = (*rows, *((irrelevant,) * (8192 - len(rows))))
    assert build(padded, anchors=anchors) == baseline
    for changed in (
        {"anchors": (*anchors, H)},
        {"rows": (*padded, irrelevant)},
        {"anchors": list(PINS)},
        {"rows": list(rows)},
        {"anchors": (object(),)},
        {"rows": (object(),)},
    ):
        with pytest.raises(ValueError):
            artifact_module.build_weekly_logistic_issue_artifact(**(_args() | changed))


def test_same_artifact_reproduces_in_fresh_locked_python_process():
    feature = replace(V_FIX, price=D("7244"))
    baseline = build((*REVERSE, feature))
    script = """
import base64, json, sys
sys.path.insert(0, 'tests')
from dataclasses import replace
from decimal import Decimal
from test_phase4_weekly_correlation import PLAN, SERIES
from test_phase4_weekly_logistic_inputs import PINS, V_FIX
from test_phase4_weekly_logistic_issue import REVERSE
from autoaxe.domain.weekly_logistic_issue_artifact import build_weekly_logistic_issue_artifact
raw = (*REVERSE, replace(V_FIX, price=Decimal('7244')))
result = build_weekly_logistic_issue_artifact(
    series_id=SERIES, target='MONDAY_INTRADAY', plan=PLAN, anchors=PINS[::-1], rows=raw[::-1])
print(json.dumps({'payload':base64.b64encode(result.payload).decode('ascii'),'sha256':result.sha256}))
"""
    child = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=os.environ | {"PYTHONDONTWRITEBYTECODE": "1"},
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    observed = json.loads(child.stdout)
    assert observed["sha256"] == baseline.sha256
    assert base64.b64decode(observed["payload"]) == baseline.payload


def test_build_verify_offline_no_model_dependency_or_external_io_and_immutable_receipt(monkeypatch):
    baseline = build()
    original = builtins.__import__

    def forbidden(*args, **kwargs):
        pytest.fail("external model dependency or I/O reached artifact creation/verification")

    def no_model(name, *args, **kwargs):
        if name.split(".")[0] in {"sklearn", "scipy", "numpy", "joblib", "threadpoolctl"}:
            forbidden()
        return original(name, *args, **kwargs)

    with monkeypatch.context() as guard:
        guard.setattr(builtins, "__import__", no_model)
        for name in ("builtins.open", "socket.socket", "subprocess.Popen"):
            guard.setattr(name, forbidden)
        assert build() == baseline
        assert verify(baseline) == baseline
    assert {field.name for field in fields(baseline)} == {"payload", "sha256"}
    with pytest.raises(FrozenInstanceError):
        baseline.sha256 = "0" * 64


def test_same_training_return_and_same_refs_but_changed_admitted_monday_fixes_change_pin():
    original = build()
    # Intraday return is unchanged if both endpoints are scaled together;
    # retained fit, label and feature are identical but raw selected target
    # endpoint provenance is no longer the same evidence.
    raw = tuple(
        replace(r, price=r.price * 2) if i in (1, 2) else r for i, r in enumerate((*TRAIN, V_FIX))
    )
    assert issue_development_logistic(**_args(raw)) == issue_development_logistic(**_args())
    old, changed = decode(original), decode(build(raw))
    assert old["fit"] == changed["fit"]
    assert old["training"][0]["label"] == changed["training"][0]["label"]
    assert old["training"][0]["feature"] == changed["training"][0]["feature"]
    assert old["training"][0]["target_fixes"] != changed["training"][0]["target_fixes"]
    assert build(raw).sha256 != original.sha256
    with pytest.raises(ValueError):
        verify(original, raw)


@pytest.mark.parametrize("target,unused_index", [("MONDAY_GAP", 2), ("MONDAY_CLOSE", 1)])
def test_target_specific_unused_monday_endpoint_is_not_serialized_or_bound(target, unused_index):
    original = build(target=target)
    raw = tuple(
        replace(r, ref="unused-opposite-endpoint", price=D(4321)) if i == unused_index else r
        for i, r in enumerate((*TRAIN, V_FIX))
    )
    assert build(raw, target=target) == original
    body = decode(original)
    assert all(len(row["target_fixes"]) == 1 for row in body["training"])
    assert b"unused-opposite-endpoint" not in original.payload
    assert verify(original, raw, target=target) == original


def test_decimal_coefficient_cap_counts_meaningful_digits_only_and_never_expands_huge_exponents():
    one = replace(V_FIX, price=D("1"))
    padded = replace(one, price=D("1." + "0" * 2000))
    assert build((*TRAIN, one)) == build((*TRAIN, padded))
    exactly = replace(V_FIX, price=D("1." + "2" * 1023))
    artifact = build((*TRAIN, exactly))
    wire = decode(artifact)["predictions"][0]["feature"]["price"]
    assert D(wire) == exactly.price and len(wire.split("e")[0]) == 1024
    huge = replace(V_FIX, price=D("1e1000000"))
    huge_artifact = build((*TRAIN, huge))
    assert decode(huge_artifact)["predictions"][0]["feature"]["price"] == "1e1000000"
    assert len(huge_artifact.payload) < 30000
    with pytest.raises(ValueError):
        build((*TRAIN, replace(huge, price=D("1e1000001"))))


def test_exact_training_target_revision_cutoff_and_latest_nonfinal_no_fallback():
    baseline = build()
    prior = TRAIN[2]
    later = replace(
        prior, price=D(100), revision=2, ref="new-monday-close", available_at=FIT, ingested_at=FIT
    )
    assert build((*TRAIN, V_FIX, later)) == baseline
    known = replace(later, available_at=FIT - US, ingested_at=FIT - US)
    selected = build((*TRAIN, V_FIX, known))
    item = decode(selected)["training"][0]
    assert item["target_fixes"][-1]["ref"] == known.ref
    assert item["target_fixes"][-1]["revision"] == 2
    assert item["label"]["return_pct"] == "0"
    assert selected.sha256 != baseline.sha256
    withdrawn = replace(known, final=False)
    removed = build((*TRAIN, V_FIX, withdrawn))
    assert removed == build((*TRAIN[:2], *TRAIN[3:], V_FIX))
    assert len(decode(removed)["training"]) == 3


@pytest.mark.parametrize("change", [{"revision": True}, {"final": 1}, {"ref": "a" * 4097}])
def test_selected_training_target_fix_uses_same_strict_native_provenance_bounds(change):
    malformed = replace(TRAIN[2], **change)
    raw = (*TRAIN[:2], malformed, *TRAIN[3:], V_FIX)
    with pytest.raises(ValueError):
        build(raw)


def test_series_identifier_limit_inclusive_and_one_character_over_rejected():
    name = "s" * 256
    rows = tuple(replace(r, series_id=name) for r in (*TRAIN, V_FIX))
    artifact = build(rows, series_id=name)
    assert decode(artifact)["series_id"] == name
    assert verify(artifact, rows, series_id=name) == artifact
    invalid = name + "s"
    with pytest.raises(ValueError):
        build(tuple(replace(r, series_id=invalid) for r in rows), series_id=invalid)


def test_generated_byte_cap_and_invalid_none_pin_guard(monkeypatch):
    baseline = build()
    with monkeypatch.context() as guard:
        guard.setattr(artifact_module, "MAX_ARTIFACT_BYTES", len(baseline.payload) - 1)
        with pytest.raises(ValueError, match="byte limit"):
            build()
    assert artifact_module.MAX_ARTIFACT_BYTES == 8 * 1024 * 1024

    def forbidden(*args, **kwargs):
        pytest.fail("missing external pin reached actual issuance")

    monkeypatch.setattr(artifact_module, "issue_development_logistic", forbidden)
    with pytest.raises(ValueError):
        artifact_module.verify_weekly_logistic_issue_artifact(
            expected_payload=baseline.payload, trusted_sha256=None, **_args()
        )

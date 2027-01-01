"""S93: explicitly approved synthetic RESEARCH_EOD logistic issue archives.

Actual S83 raw recomputation is the authority at approval; detached registry
reads only check retained immutable pins, never load an executable estimator.
"""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from threading import Barrier

import pytest
from test_phase4_weekly_correlation import ANCHORS, FIT, HOLD, PLAN, SERIES, US, _pairs, _t
from test_phase4_weekly_logistic_comparison import CLOSE, FEATURE2, OPEN, VAL2
from test_phase4_weekly_logistic_inputs import PINS, TRAIN, V_FIX, H, V
from test_phase4_weekly_logistic_issue import LONG_PLAN, REVERSE

from autoaxe.domain import weekly_logistic_issue_artifact as artifact_module
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_issue_artifact import (
    WeeklyLogisticIssueArtifact,
    build_weekly_logistic_issue_artifact,
)
from autoaxe.infrastructure import weekly_logistic_issue_registry as registry

D = Decimal
OWNER = "fixture/Owner:Logistic"
OTHER = "fixture/owner:Logistic"
RID = "logistic-eod-01"
CUT = FIT + US
MODE = "RESEARCH_EOD"
RAW = (*TRAIN, V_FIX)
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
MAX_APPROVAL_BYTES = 4096
INVALID = (ValueError, OSError)
OFFSET = timezone(timedelta(hours=5, minutes=45))


def digest(data):
    return sha256(data).hexdigest()


def canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _raw_args(**changes):
    return {
        "series_id": SERIES,
        "target": "MONDAY_INTRADAY",
        "plan": PLAN,
        "anchors": PINS,
        "rows": RAW,
        **changes,
    }


def original(cut=CUT, **changes):
    """Independent explicit visible-prefix fixture; use preexisting actual S83."""
    args = _raw_args(**changes)
    at = cut.astimezone(UTC)
    keys = tuple(a for a in args["anchors"] if a.cutoff.astimezone(UTC) <= at)
    rows = tuple(
        r
        for r in args["rows"]
        if r.series_id == args["series_id"]
        and r.available_at.astimezone(UTC) <= at
        and r.ingested_at.astimezone(UTC) <= at
    )
    return build_weekly_logistic_issue_artifact(**(args | {"anchors": keys, "rows": rows}))


def approve(root, artifact, *, owner=OWNER, rid=RID, cut=CUT, mode=MODE, approved=True, **changes):
    return registry.approve_weekly_logistic_issue_artifact(
        registry_root=root,
        owner_subject_ref=owner,
        report_id=rid,
        expected_payload=artifact.payload,
        trusted_sha256=artifact.sha256,
        issued_as_of=cut,
        mode=mode,
        approved=approved,
        **_raw_args(**changes),
    )


def read(root, artifact, pin, *, owner=OWNER, rid=RID, cut=CUT, mode=MODE):
    return registry.read_approved_weekly_logistic_issue_artifact(
        registry_root=root,
        owner_subject_ref=owner,
        report_id=rid,
        trusted_sha256=artifact.sha256,
        approval_sha256=pin,
        issued_as_of=cut,
        mode=mode,
    )


def _paths(root, artifact, owner=OWNER, rid=RID):
    # These two immutable files are the complete trusted registry namespace.
    ownerhash = digest(owner.encode("utf-8"))
    marker = root / f"weekly-logistic-issue-approved-{ownerhash}-{rid}.json"
    asset = root / f"weekly-logistic-issue-artifact-{artifact.sha256}.json"
    return marker, asset


def _assert_read(root, artifact, pin, *, owner=OWNER, rid=RID, cut=CUT):
    loaded = read(root, artifact, pin, owner=owner, rid=rid, cut=cut)
    assert loaded == artifact
    marker, _ = _paths(root, artifact, owner, rid)
    body = json.loads(marker.read_bytes())
    assert body["mode"] == MODE
    assert body["issued_as_of"] == cut.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return loaded


@pytest.mark.parametrize("target", ["MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"])
def test_actual_s83_exact_owner_archive_raw_prefix_bytes_and_explicit_scope(tmp_path, target):
    issue = original(target=target)
    assert tuple(tmp_path.iterdir()) == ()
    pin = approve(tmp_path, issue, target=target)
    marker, asset = _paths(tmp_path, issue)
    assert set(tmp_path.iterdir()) == {marker, asset}
    assert asset.read_bytes() == issue.payload
    assert digest(marker.read_bytes()) == pin
    marker_wire = json.loads(marker.read_bytes())
    assert marker_wire["mode"] == MODE and marker_wire["issued_as_of"] == CUT.isoformat().replace(
        "+00:00", "Z"
    )
    assert marker_wire["external_order_allowed"] is False
    assert canonical(marker_wire) == marker.read_bytes()
    data = json.loads(issue.payload)
    assert data["target"] == target and data["external_order_allowed"] is False
    assert data["n_validation"] == 1 and len(data["predictions"]) == 1
    assert all("label" not in p for p in data["predictions"])
    assert _assert_read(tmp_path, issue, pin)
    times = (marker.stat().st_mtime_ns, asset.stat().st_mtime_ns)
    assert approve(tmp_path, issue, target=target) == pin
    assert (marker.stat().st_mtime_ns, asset.stat().st_mtime_ns) == times


@pytest.mark.parametrize("approved", [False, None, 1, "yes"])
def test_explicit_approval_is_identity_true_before_any_fs_or_raw_evaluation(
    tmp_path, monkeypatch, approved
):
    good = original()
    missing = tmp_path / "no-root"

    def fail(*args, **kwargs):
        raise AssertionError("not explicitly approved reached filesystem or replay")

    with monkeypatch.context() as m:
        m.setattr(registry, "_trusted_root", fail)
        if hasattr(registry, "verify_weekly_logistic_issue_artifact"):
            m.setattr(registry, "verify_weekly_logistic_issue_artifact", fail)
        with pytest.raises(ValueError):
            approve(missing, good, approved=approved)
    assert not missing.exists() and tuple(tmp_path.iterdir()) == ()


@pytest.mark.parametrize(
    "mode", ["EXECUTION_PRE_CLOSE", "LIVE", "PAPER_LOCAL", "research_eod", None, True]
)
def test_only_research_eod_archive_mode_never_exec_model_or_approval(tmp_path, mode):
    with pytest.raises(ValueError):
        approve(tmp_path, original(), mode=mode)
    assert tuple(tmp_path.iterdir()) == ()


@pytest.mark.parametrize("cut", [FIT - US, FIT, HOLD, HOLD + US, FIT.replace(tzinfo=None), None])
def test_strict_virtual_issue_cut_after_fit_before_final_holdout(tmp_path, cut):
    with pytest.raises(ValueError):
        approve(tmp_path, original(), cut=cut)
    assert tuple(tmp_path.iterdir()) == ()


def test_future_validation_and_future_price_conflicts_are_inert_and_full_batch_not_approved(
    tmp_path,
):
    args = {
        "plan": LONG_PLAN,
        "anchors": (
            *ANCHORS,
            V,
            VAL2,
            WeeklyAnchor(LONG_PLAN.holdout_start.date(), LONG_PLAN.holdout_start),
        ),
        "rows": (*TRAIN, V_FIX, FEATURE2),
    }
    selected = original(**args)
    full = build_weekly_logistic_issue_artifact(**_raw_args(**args))
    assert full.sha256 != selected.sha256
    assert json.loads(full.payload)["n_validation"] == 2
    assert json.loads(selected.payload)["n_validation"] == 1
    with pytest.raises(ValueError):
        approve(tmp_path, full, **args)
    assert tuple(tmp_path.iterdir()) == ()
    future_bad = replace(FEATURE2, ref="future-foreign-basis", generation="other")
    future_duplicate = replace(FEATURE2, ref="future-conflict", price=D(999))
    future_anchor_duplicate = replace(VAL2, cutoff=VAL2.cutoff + US)
    late = replace(V_FIX, revision=2, price=D(1), ref="late-friday", ingested_at=CUT + US)
    forged = replace(late, revision=3)
    object.__setattr__(forged, "price", "future-malformed-payload")
    noise = (*args["rows"], OPEN, CLOSE, future_bad, future_duplicate, late, forged)
    noisy = args | {"rows": noise, "anchors": (*args["anchors"], VAL2, future_anchor_duplicate)}
    pin = approve(tmp_path, selected, **noisy)
    assert _assert_read(tmp_path, selected, pin)
    payload = json.loads(selected.payload)
    assert all(datetime.fromisoformat(p["anchor"]["cutoff"]) <= CUT for p in payload["predictions"])
    for marker in (
        b"future-conflict",
        b"future-foreign-basis",
        b"late-friday",
        b"future-malformed-payload",
        b"val-open",
        b"val-close",
    ):
        assert marker not in selected.payload
    later = original(cut=VAL2.cutoff, **args)
    assert later != selected
    with pytest.raises(ValueError):
        approve(tmp_path, later, cut=VAL2.cutoff, **args)


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_both_clock_cut_equality_and_prior_frozen_friday_never_reselect_at_newer_issuance(
    tmp_path, clock
):
    late_feature = replace(V_FIX, **{clock: FIT + US})
    later_anchor = replace(V, cutoff=FIT + US)
    args = {"anchors": (*ANCHORS, later_anchor, H), "rows": (*TRAIN, late_feature)}
    # At FIT+1us both anchor and relevant price visible exactly; S83 prediction
    # remains frozen to its own cutoff, even when archival cut is later.
    at = original(cut=FIT + US, **args)
    receipt = approve(tmp_path, at, cut=FIT + US, **args)
    assert _assert_read(tmp_path, at, receipt, cut=FIT + US)
    row = json.loads(at.payload)["predictions"][0]
    assert row["feature"]["ref"] == V_FIX.ref and row["probability_hex"] is not None
    correction = replace(
        V_FIX, revision=2, price=D(4), ref="after-frozen-friday", **{clock: FIT + 2 * US}
    )
    later = args | {"rows": (*args["rows"], correction, OPEN, CLOSE)}
    assert original(cut=FIT + 3 * US, **later) == at
    new_pin = approve(tmp_path, at, rid="later-archive", cut=FIT + 3 * US, **later)
    assert new_pin != receipt
    assert _assert_read(tmp_path, at, new_pin, rid="later-archive", cut=FIT + 3 * US)


def test_archive_same_bytes_at_different_issue_time_is_a_different_immutable_binding(tmp_path):
    issue = original()
    p = approve(tmp_path, issue)
    later = CUT + US
    assert original(cut=later) == issue
    with pytest.raises(ValueError):
        approve(tmp_path, issue, cut=later)
    other = approve(tmp_path, issue, cut=later, rid="another-time")
    assert p != other and _assert_read(tmp_path, issue, p)
    assert _assert_read(tmp_path, issue, other, rid="another-time", cut=later)


@pytest.mark.parametrize(
    "kind", ["empty-validation", "fit-abstained", "feature-missing", "saturation", "minsub"]
)
def test_withheld_and_minimal_positive_probability_archived_without_approval_of_fitness(
    tmp_path, kind
):
    if kind == "empty-validation":
        args = {"anchors": ANCHORS, "rows": TRAIN}
    elif kind == "fit-abstained":
        args = {"rows": (*_pairs((90, 90, 110, 110), (1, 1, 1, 1)), V_FIX)}
    elif kind == "feature-missing":
        args = {"rows": TRAIN}
    elif kind == "saturation":
        args = {"rows": (*REVERSE, replace(V_FIX, price=D(100000)))}
    else:
        args = {"rows": (*REVERSE, replace(V_FIX, price=D(7244)))}
    issue = original(**args)
    data = json.loads(issue.payload)
    pin = approve(tmp_path, issue, **args)
    assert _assert_read(tmp_path, issue, pin)
    if kind == "empty-validation":
        assert data["n_validation"] == 0
    elif kind == "fit-abstained":
        assert data["fit"]["reason"] == "single_training_class"
        assert data["predictions"][0]["reason"] == "fit_abstained"
    elif kind == "feature-missing":
        assert data["predictions"][0]["reason"] == "feature_unavailable"
    elif kind == "saturation":
        assert data["predictions"][0]["reason"] == "probability_saturated"
    else:
        assert float.fromhex(data["predictions"][0]["probability_hex"]) == 5e-324


@pytest.mark.parametrize(
    "mutation",
    ["coefficient", "future-anchor", "training-ref", "whitespace", "mode", "pin", "bool"],
)
def test_rehashed_forged_artifact_never_approves_without_real_original_s83_match(
    tmp_path, mutation
):
    issue = original()
    raw = json.loads(issue.payload)
    if mutation == "coefficient":
        raw["fit"]["coefficient_hex"] = "0x1.0p+3"
    elif mutation == "future-anchor":
        raw["predictions"][0]["anchor"]["cutoff"] = VAL2.cutoff.isoformat().replace("+00:00", "Z")
    elif mutation == "training-ref":
        raw["training"][0]["feature"]["ref"] = "fake-provenance"
    elif mutation == "mode":
        raw["mode"] = "EXECUTION_PRE_CLOSE"
    elif mutation == "bool":
        raw["external_order_allowed"] = True
    if mutation == "pin":
        fake = WeeklyLogisticIssueArtifact(issue.payload, "0" * 64)
    else:
        body = issue.payload + b"\n" if mutation == "whitespace" else canonical(raw)
        fake = WeeklyLogisticIssueArtifact(body, digest(body))
    with pytest.raises(ValueError):
        approve(tmp_path, fake)
    assert tuple(tmp_path.iterdir()) == ()


@pytest.mark.parametrize("bad_pin", ["x" * 64, "0" * 63, "A" * 64, "", True, None])
def test_native_lowercase_external_pin_validation_before_publication(tmp_path, bad_pin):
    issue = original()
    with pytest.raises(ValueError):
        approve(tmp_path, replace(issue, sha256=bad_pin))
    assert tuple(tmp_path.iterdir()) == ()


@pytest.mark.parametrize("kind", ["mutable", "empty", "over-cap", "exact-cap-corrupt"])
def test_expected_payload_native_exact_cap_and_rehash_not_model_deserialization(tmp_path, kind):
    issue = original()
    if kind == "mutable":
        body = bytearray(issue.payload)
    elif kind == "empty":
        body = b""
    elif kind == "over-cap":
        body = b"x" * (MAX_ARTIFACT_BYTES + 1)
    else:
        body = b"x" * MAX_ARTIFACT_BYTES
    fake = WeeklyLogisticIssueArtifact(body, digest(body))
    with pytest.raises(ValueError):
        approve(tmp_path, fake)
    assert tuple(tmp_path.iterdir()) == ()


def test_raw_tape_and_anchors_cap_before_future_filter(tmp_path):
    p = original()
    many = (*RAW, *((FEATURE2,) * (8192 - len(RAW))))
    assert len(many) == 8192
    # Future only repetitions don't reach S83 and cannot alter archived prefix.
    pin = approve(tmp_path, p, rows=many)
    assert _assert_read(tmp_path, p, pin)
    with pytest.raises(ValueError):
        approve(tmp_path, p, rows=(*many, FEATURE2), rid="rows-over")
    anchors = (*PINS, *((VAL2,) * (1024 - len(PINS))))
    assert len(anchors) == 1024
    assert approve(tmp_path, p, anchors=anchors, rid="anchors-bound")
    with pytest.raises(ValueError):
        approve(tmp_path, p, anchors=(*anchors, VAL2), rid="anchor-over")
    for kwargs in ({"rows": list(RAW)}, {"anchors": list(PINS)}, {"rows": (*RAW, None)}):
        with pytest.raises(ValueError):
            approve(tmp_path, p, **kwargs)


def marker_bytes(artifact, *, owner=OWNER, rid=RID, cut=CUT):
    return canonical(
        {
            "schema": "weekly-logistic-issue-approval-v1",
            "scope": "synthetic-development",
            "mode": "RESEARCH_EOD",
            "external_order_allowed": False,
            "owner_sha256": digest(owner.encode("ascii")),
            "report_id": rid,
            "artifact_sha256": artifact.sha256,
            "artifact_bytes": len(artifact.payload),
            "issued_as_of": cut.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        }
    )


def test_exact_marker_schema_external_owner_id_time_and_artifact_pin_are_independent(tmp_path):
    issue = original()
    p = approve(tmp_path, issue)
    marker, asset = _paths(tmp_path, issue)
    assert marker.read_bytes() == marker_bytes(issue) and digest(marker_bytes(issue)) == p
    assert OWNER.encode() not in marker.read_bytes()
    p2 = approve(tmp_path, issue, owner=OTHER)
    assert p2 != p
    assert _assert_read(tmp_path, issue, p2, owner=OTHER)
    assert _assert_read(tmp_path, issue, p)
    assert (
        len(tuple(tmp_path.iterdir())) == 3
    )  # two case-sensitive bindings and one immutable content asset.
    for kw in (
        {"owner": OTHER},
        {"rid": "other-report"},
        {"cut": CUT + US},
        {"mode": "EXECUTION_PRE_CLOSE"},
    ):
        with pytest.raises(INVALID):
            read(tmp_path, issue, p, **kw)
    with pytest.raises(ValueError):
        read(tmp_path, issue, "0" * 64)
    with pytest.raises(ValueError):
        read(tmp_path, replace(issue, sha256="0" * 64), p)
    assert asset.read_bytes() == issue.payload


@pytest.mark.parametrize(
    "field,value",
    [
        ("owner", ""),
        ("owner", " "),
        ("owner", "owner with space"),
        ("owner", "x" * 256),
        ("owner", "한글"),
        ("rid", ""),
        ("rid", "../another"),
        ("rid", "UPPER"),
        ("rid", "x" * 65),
        ("rid", "with space"),
        ("rid", "a/b"),
    ],
)
def test_untrusted_owner_or_id_cannot_select_any_other_file(tmp_path, field, value):
    issue = original()
    with pytest.raises(ValueError):
        approve(tmp_path, issue, **{field: value})
    assert tuple(tmp_path.iterdir()) == ()


@pytest.mark.parametrize("case", ["absent", "file"])
def test_registry_root_must_already_be_trusted_ordinary_local_directory(tmp_path, case):
    root = tmp_path / "not-a-directory"
    if case == "file":
        root.write_bytes(b"existing")
    with pytest.raises(INVALID):
        approve(root, original())
    if case == "absent":
        assert not root.exists()
    else:
        assert root.read_bytes() == b"existing"


def test_timezone_alias_order_and_ambient_decimal_cannot_change_same_virtual_issue(tmp_path):
    from decimal import ROUND_DOWN, Inexact, Rounded, localcontext

    issue = original()
    p = approve(tmp_path, issue)
    signals = tuple(
        replace(
            r,
            event_at=r.event_at.astimezone(OFFSET),
            available_at=r.available_at.astimezone(OFFSET),
            ingested_at=r.ingested_at.astimezone(OFFSET),
        )
        for r in RAW[::-1]
    )
    pins = tuple(replace(a, cutoff=a.cutoff.astimezone(OFFSET)) for a in PINS[::-1])
    with localcontext() as hostile:
        hostile.prec = 3
        hostile.rounding = ROUND_DOWN
        hostile.traps[Inexact] = hostile.traps[Rounded] = True
        hostile.flags[Rounded] = True
        baseline = (hostile.prec, hostile.rounding, dict(hostile.flags), dict(hostile.traps))
        assert approve(tmp_path, issue, cut=CUT.astimezone(OFFSET), rows=signals, anchors=pins) == p
        assert (
            hostile.prec,
            hostile.rounding,
            dict(hostile.flags),
            dict(hostile.traps),
        ) == baseline
    assert _assert_read(tmp_path, issue, p, cut=CUT.astimezone(OFFSET))


@pytest.mark.parametrize("reverse_clocks", [False, True])
def test_forged_dst_fold_clock_outer_prefix_gate_normalizes_both_clocks_before_s83(
    tmp_path, monkeypatch, reverse_clocks
):
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    fold0 = datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    fold1 = fold0.replace(fold=1)
    early, later = fold0.astimezone(UTC), fold1.astimezone(UTC)
    assert fold0 == fold1 and later - early == timedelta(hours=1)
    a, b = (fold1, fold0) if reverse_clocks else (fold0, fold1)
    normalized = replace(
        V_FIX, revision=2, ref="dst-late", price=D(9), available_at=a, ingested_at=b
    )
    forged = replace(normalized)
    object.__setattr__(forged, "available_at", a)
    object.__setattr__(forged, "ingested_at", b)
    object.__setattr__(forged, "event_at", forged.event_at.astimezone(ny))
    plan = DevelopmentPlan(
        _t("2026-12-11", "21:00"), (BaselineWindow(FIT, _t("2026-12-04", "21:00")),)
    )
    args = {"anchors": (*ANCHORS, V), "rows": (*RAW, forged), "plan": plan}
    base = original(cut=early, **args)
    assert original(cut=later, **args) == base  # historical Friday feature never reselected.
    offered = []
    real = registry.verify_weekly_logistic_issue_artifact

    def spy(**kw):
        offered.append(kw["rows"])
        return real(**kw)

    monkeypatch.setattr(registry, "verify_weekly_logistic_issue_artifact", spy)
    p = approve(tmp_path, base, cut=fold0, **args)
    assert _assert_read(tmp_path, base, p, cut=early)
    assert tuple(r.ref for r in offered[-1]) == tuple(r.ref for r in RAW)
    next_pin = approve(tmp_path, base, cut=fold1, rid="second-fold", **args)
    assert next_pin != p
    assert offered[-1][-1] == normalized
    for stamp in ("event_at", "available_at", "ingested_at"):
        assert getattr(offered[-1][-1], stamp).tzinfo is UTC
    assert _assert_read(tmp_path, base, next_pin, rid="second-fold", cut=later)


def test_detached_read_uses_exact_retained_bytes_only_and_never_replays_or_decodes_model(
    tmp_path, monkeypatch
):
    issue = original()
    p = approve(tmp_path, issue)
    real_loads = json.loads
    observed = []

    def no_replay(*args, **kw):
        raise AssertionError("detached reader may not reach raw model or fit")

    def spy_loads(text, *args, **kw):
        observed.append(text)
        assert text not in (issue.payload, issue.payload.decode("utf-8"))
        return real_loads(text, *args, **kw)

    monkeypatch.setattr(registry, "verify_weekly_logistic_issue_artifact", no_replay)
    monkeypatch.setattr(artifact_module, "build_weekly_logistic_issue_artifact", no_replay)
    monkeypatch.setattr(json, "loads", spy_loads)
    assert read(tmp_path, issue, p) == issue
    assert len(observed) == 1  # binding marker only, never estimator payload.


@pytest.mark.parametrize(
    "kind",
    [
        "asset",
        "marker",
        "asset-missing",
        "marker-missing",
        "hardlink",
        "asset-over-cap",
        "marker-over-cap",
        "marker-rehashed",
    ],
)
def test_corrupted_or_missing_exact_approval_refuses_without_repair_or_sibling_fallback(
    tmp_path, kind
):
    issue = original()
    p = approve(tmp_path, issue)
    marker, asset = _paths(tmp_path, issue)
    # A sibling valid approval must not repair or replace the requested binding.
    sibling = approve(tmp_path, issue, rid="sibling")
    if kind == "asset":
        asset.write_bytes(b"corrupt")
    elif kind == "marker":
        marker.write_bytes(b"corrupt")
    elif kind == "asset-missing":
        asset.unlink()
    elif kind == "marker-missing":
        marker.unlink()
    elif kind == "hardlink":
        alias = tmp_path / "temporary-link-to-own-asset"
        os.link(asset, alias)
        assert (
            read(tmp_path, issue, p) == issue
        )  # prior trusted S64 publish allows ordinary hardlinks.
        alias.write_bytes(b"corrupt-through-alias")
    elif kind == "asset-over-cap":
        asset.write_bytes(b"x" * (MAX_ARTIFACT_BYTES + 1))
    elif kind == "marker-over-cap":
        marker.write_bytes(b"x" * (MAX_APPROVAL_BYTES + 1))
    else:
        forged = json.loads(marker.read_bytes())
        forged["issued_as_of"] = (CUT + US).isoformat().replace("+00:00", "Z")
        altered = canonical(forged)
        marker.write_bytes(altered)
        # Even supplying a rehashed marker must match independently supplied cutoff.
        with pytest.raises(ValueError):
            read(tmp_path, issue, digest(altered))
    with pytest.raises(INVALID):
        read(tmp_path, issue, p)
    if kind != "marker-missing":
        before = marker.read_bytes()
        with pytest.raises(INVALID):
            approve(tmp_path, issue)
        assert marker.read_bytes() == before
    if kind.startswith("marker"):
        assert read(tmp_path, issue, sibling, rid="sibling") == issue
    if kind == "asset-missing":
        assert not asset.exists()


def test_publish_marker_last_failure_retains_old_bindings_and_same_input_retry(
    tmp_path, monkeypatch
):
    base = original()
    first = approve(tmp_path, base, rid="older")
    changed = original(rows=(*TRAIN, replace(V_FIX, price=D(170))))
    marker, asset = _paths(tmp_path, changed)
    act = registry._publish

    def fault(path, data):
        if path == marker:
            raise OSError("fixture failure before marker link")
        return act(path, data)

    with monkeypatch.context() as m:
        m.setattr(registry, "_publish", fault)
        with pytest.raises(OSError):
            approve(tmp_path, changed, rows=(*TRAIN, replace(V_FIX, price=D(170))))
    assert asset.read_bytes() == changed.payload and not marker.exists()
    with pytest.raises(INVALID):
        read(tmp_path, changed, digest(marker_bytes(changed)))
    assert read(tmp_path, base, first, rid="older") == base
    next_pin = approve(tmp_path, changed, rows=(*TRAIN, replace(V_FIX, price=D(170))))
    assert next_pin == digest(marker_bytes(changed))
    assert read(tmp_path, changed, next_pin) == changed
    assert not any(p.name.startswith(".friday-approval-") for p in tmp_path.iterdir())


def test_concurrent_identical_approval_same_checksum_and_no_unbound_temp_files(tmp_path):
    issue = original()
    barrier = Barrier(4)

    def attempt():
        barrier.wait(timeout=15)
        return approve(tmp_path, issue)

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = [pool.submit(attempt) for _ in range(4)]
        pins = [f.result(timeout=30) for f in outcomes]
    assert pins == [digest(marker_bytes(issue))] * 4
    marker, asset = _paths(tmp_path, issue)
    assert set(tmp_path.iterdir()) == {marker, asset}
    assert read(tmp_path, issue, pins[0]) == issue


def test_concurrent_conflicting_owner_id_binds_one_real_issue_only(tmp_path):
    first = original()
    other_rows = (*TRAIN, replace(V_FIX, price=D(170), ref="alternative-validation"))
    second = original(rows=other_rows)
    assert first != second
    barrier = Barrier(2)

    def attempt(artifact, rows):
        barrier.wait(timeout=15)
        try:
            return approve(tmp_path, artifact, rows=rows)
        except INVALID:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(attempt, first, RAW)
        f2 = pool.submit(attempt, second, other_rows)
        results = (f1.result(timeout=30), f2.result(timeout=30))
    assert results.count(None) == 1
    winning, losing = (first, second) if results[0] is not None else (second, first)
    accepted = next(p for p in results if p)
    assert accepted == digest(marker_bytes(winning))
    assert read(tmp_path, winning, accepted) == winning
    with pytest.raises(INVALID):
        read(tmp_path, losing, digest(marker_bytes(losing)))
    # A losing publisher may leave an unbound asset, never a second binding.
    assert len(tuple(tmp_path.glob("weekly-logistic-issue-approved-*.json"))) == 1
    assert not any(p.name.startswith(".friday-approval-") for p in tmp_path.iterdir())


def test_cold_process_reads_original_approved_bytes_without_raw_tape_or_fit(tmp_path):
    issue = original(rows=(*REVERSE, replace(V_FIX, price=D(7244))))
    p = approve(tmp_path, issue, rows=(*REVERSE, replace(V_FIX, price=D(7244))))
    marker, asset = _paths(tmp_path, issue)
    times = (marker.stat().st_mtime_ns, asset.stat().st_mtime_ns)
    child = """
import json,sys
from datetime import datetime
from pathlib import Path
from autoaxe.infrastructure.weekly_logistic_issue_registry import (
    read_approved_weekly_logistic_issue_artifact,
)
root,owner,rid,pin,approval,cut=json.load(sys.stdin)
result=read_approved_weekly_logistic_issue_artifact(
    registry_root=Path(root),owner_subject_ref=owner,report_id=rid,
    trusted_sha256=pin,approval_sha256=approval,issued_as_of=datetime.fromisoformat(cut))
sys.stdout.buffer.write(result.payload)
"""
    child_run = subprocess.run(
        [sys.executable, "-B", "-c", child],
        input=json.dumps([str(tmp_path), OWNER, RID, issue.sha256, p, CUT.isoformat()]).encode(),
        capture_output=True,
        timeout=30,
    )
    assert child_run.returncode == 0
    assert child_run.stdout == issue.payload
    assert (marker.stat().st_mtime_ns, asset.stat().st_mtime_ns) == times


def test_real_large_s83_archive_above_one_mib_keeps_exact_bytes_and_native_marker_size(tmp_path):
    from datetime import date

    from test_phase4_weekly_correlation import _fix

    from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

    friday = date(2024, 1, 5)
    sessions = []
    while len(sessions) < 65:
        week = tuple(bounds(friday - timedelta(days=i), XNYS_VERSION) for i in range(4, -1, -1))
        next_monday = bounds(friday + timedelta(days=3), XNYS_VERSION)
        if all(week) and next_monday:
            sessions.append((week[-1][1], next_monday[0], next_monday[1]))
        friday += timedelta(days=7)
    anchors = tuple(WeeklyAnchor(f.date(), f) for f, _, _ in sessions)
    validation = sessions[-1][0]
    cut = validation + US
    holdout = validation + timedelta(days=14)
    plan = DevelopmentPlan(holdout, (BaselineWindow(validation, holdout),))
    rows = []
    for i, (fr, op, cl) in enumerate(sessions[:-1]):
        for slot, t, price in (
            ("fr", fr, 90 if i % 2 == 0 else 110),
            ("op", op, 100),
            ("cl", cl, 98 if i % 2 == 0 else 102),
        ):
            rows.append(_fix(t, price, f"{i}-{slot}-" + "x" * 4000))
    rows.append(_fix(validation, 91, "large-validation"))
    args = {"anchors": anchors, "plan": plan, "rows": tuple(rows)}
    result = original(cut=cut, **args)
    assert 1024 * 1024 < len(result.payload) < MAX_ARTIFACT_BYTES
    assert json.loads(result.payload)["fit"]["n_train"] == 64
    p = approve(tmp_path, result, cut=cut, **args)
    marker, asset = _paths(tmp_path, result)
    assert asset.read_bytes() == result.payload
    assert json.loads(marker.read_bytes())["artifact_bytes"] == len(result.payload)
    assert _assert_read(tmp_path, result, p, cut=cut)

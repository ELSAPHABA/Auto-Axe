"""S97: actual independently owner-approved S93/S83 three-target Friday evidence.

Only one selected historical synthetic Friday is returned. No outcome scoring,
source substitution, estimator import, live provider or order path.
"""

import json
from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from itertools import permutations
from zoneinfo import ZoneInfo

import pytest
from test_phase4_approved_weekly_logistic_evaluation import _snapshot
from test_phase4_weekly_correlation import ANCHORS, FIT, HOLD, PLAN, SERIES, US, _fix, _raw, _t
from test_phase4_weekly_logistic_comparison import CLOSE, CLOSE2, FEATURE2, OPEN, OPEN2, VAL2
from test_phase4_weekly_logistic_inputs import PINS, TRAIN, V_FIX, H, V
from test_phase4_weekly_logistic_issue import LONG_PLAN, REVERSE
from test_phase4_weekly_logistic_issue_registry import (
    CUT,
    MODE,
    OFFSET,
    OTHER,
    OWNER,
    RAW,
    _paths,
    approve,
    canonical,
    digest,
    marker_bytes,
    original,
)

from autoaxe.application import approved_weekly_logistic_friday_snapshot as snapshot
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_issue_artifact import WeeklyLogisticIssueArtifact

D, F = Decimal, Fraction
TARGETS = ("MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY")
BASIS = (SERIES, "USD", "split", "v1")
Ref = snapshot.ApprovedWeeklyLogisticIssueRef


def _archive_set(
    root,
    *,
    owner=OWNER,
    series=SERIES,
    plan=PLAN,
    anchors=PINS,
    rows=RAW,
    cut=CUT,
    anchor=V,
    prefix="s97",
    targets=TARGETS,
    overrides=None,
):
    sources = {}
    refs = []
    common = dict(series_id=series, plan=plan, anchors=anchors, rows=rows)
    for target in targets:
        opts = common | (overrides or {}).get(target, {})
        issue = original(cut=cut, target=target, **opts)
        report_id = prefix + "-" + target.lower().replace("_", "-")
        pin = approve(root, issue, owner=owner, rid=report_id, cut=cut, target=target, **opts)
        sources[target] = (issue, pin)
        refs.append(Ref(target, report_id, issue.sha256, pin))
    return sources, {
        "registry_root": root,
        "owner_subject_ref": owner,
        "issues": tuple(refs),
        "issued_as_of": cut,
        "series_id": series,
        "plan": plan,
        "anchors": anchors,
        "issue_rows": rows,
        "anchor": anchor,
    }


def _run(args, **changes):
    return snapshot.freeze_approved_weekly_logistic_friday_snapshot(**(args | changes))


def _wire_selected(artifact, selected):
    data = json.loads(artifact.payload)
    picked = [
        row
        for row in data["predictions"]
        if row["anchor"]["friday"] == selected.friday.isoformat()
        and datetime.fromisoformat(row["anchor"]["cutoff"]) == selected.cutoff
    ]
    assert len(picked) == 1
    return data, picked[0]


def _assert_actual(got, sources, args):
    assert (got.series_id, got.window, got.holdout_start, got.issued_as_of, got.anchor) == (
        args["series_id"],
        args["plan"].windows[0],
        args["plan"].holdout_start,
        args["issued_as_of"].astimezone(UTC),
        args["anchor"],
    )
    assert got.scope == "synthetic-development" and got.mode == MODE
    assert got.external_order_allowed is False
    assert tuple(lane.target for lane in got.targets) == TARGETS
    # The full common Friday fix is a selected-only internal proof. No receipt
    # IDs, external hashes, estimator, other predictions or label rows exist in
    # the projection itself (S98 must take original approved refs independently).
    assert {f.name for f in fields(got)} == {
        "series_id",
        "window",
        "holdout_start",
        "issued_as_of",
        "anchor",
        "friday_fix",
        "basis",
        "targets",
        "scope",
        "mode",
        "external_order_allowed",
    }
    known = []
    for lane in got.targets:
        assert {f.name for f in fields(lane)} == {
            "target",
            "status",
            "reason",
            "fit_reason",
            "n_train",
            "up_count",
            "feature_available",
            "logistic_probability_exact",
            "baseline_probability_exact",
        }
        data, picked = _wire_selected(sources[lane.target][0], args["anchor"])
        feat = picked["feature"]
        if feat is not None:
            known.append(feat)
        n, up = len(data["training"]), sum(r["label"]["up"] for r in data["training"])
        expected_p = (
            None
            if picked["probability_hex"] is None
            else F.from_float(float.fromhex(picked["probability_hex"]))
        )
        expected_base = F(up, n) if feat is not None and 0 < up < n else None
        expected_status = (
            "ISSUED"
            if expected_p is not None
            else "FEATURE_DROPPED"
            if picked["reason"] == "feature_unavailable"
            else "ABSTAINED"
        )
        assert (
            lane.status,
            lane.reason,
            lane.fit_reason,
            lane.n_train,
            lane.up_count,
            lane.feature_available,
            lane.logistic_probability_exact,
            lane.baseline_probability_exact,
        ) == (
            expected_status,
            picked["reason"],
            data["fit"]["reason"],
            n,
            up,
            feat is not None,
            expected_p,
            expected_base,
        )
        if lane.logistic_probability_exact is not None:
            assert (
                type(lane.logistic_probability_exact) is F
                and 0 < lane.logistic_probability_exact < 1
            )
    if known:
        assert all(f == known[0] for f in known)
        f = got.friday_fix
        assert f is not None
        expected = known[0]
        assert (
            f.series_id,
            f.ref,
            f.revision,
            f.event_at,
            f.available_at,
            f.ingested_at,
            f.price,
            f.currency,
            f.adjustment,
            f.generation,
            f.final,
        ) == (
            expected["series_id"],
            expected["ref"],
            expected["revision"],
            datetime.fromisoformat(expected["event_at"]),
            datetime.fromisoformat(expected["available_at"]),
            datetime.fromisoformat(expected["ingested_at"]),
            D(expected["price"]),
            expected["currency"],
            expected["adjustment"],
            expected["generation"],
            expected["final"],
        )
        assert got.basis == (f.series_id, f.currency, f.adjustment, f.generation)
    else:
        assert got.friday_fix is got.basis is None
    return got


def test_three_actual_approved_archives_exact_probabilities_and_full_selected_proof(
    tmp_path,
):
    sources, args = _archive_set(tmp_path)
    original_registry = _snapshot(tmp_path)
    got = _assert_actual(_run(args), sources, args)
    assert got.friday_fix == V_FIX and got.basis == BASIS
    assert all(lane.status == "ISSUED" for lane in got.targets)
    assert got.targets[0].logistic_probability_exact != got.targets[2].logistic_probability_exact
    assert len({ref.issue_sha256 for ref in args["issues"]}) == 3
    assert len({ref.approval_sha256 for ref in args["issues"]}) == 3
    assert len(tuple(tmp_path.iterdir())) == 6
    for ref_order in permutations(args["issues"]):
        assert _run(args, issues=ref_order) == got
    # Neither receipt identity nor any raw training refs/labels, later Friday
    # validation records, or estimator state is included in the output object.
    for ref in args["issues"]:
        assert ref.report_id not in repr(got)
        assert ref.issue_sha256 not in repr(got) and ref.approval_sha256 not in repr(got)
    assert TRAIN[0].ref not in repr(got)
    assert "coefficient" not in repr(got)
    with pytest.raises(FrozenInstanceError):
        got.external_order_allowed = True
    with pytest.raises(FrozenInstanceError):
        got.targets[0].status = "changed"
    assert _snapshot(tmp_path) == original_registry


def test_target_specific_single_class_fit_withheld_does_not_prevent_others_or_borrow_probability(
    tmp_path,
):
    training = _raw((90, 90, 110, 110), (100, 100, 120, 120), (80, 95, 100, 130))
    sources, args = _archive_set(tmp_path, rows=(*training, V_FIX))
    got = _assert_actual(_run(args), sources, args)
    close, gap, intra = got.targets
    assert close.status == intra.status == "ISSUED"
    assert gap.status == "ABSTAINED" and gap.reason == "fit_abstained"
    assert gap.fit_reason == "single_training_class" and gap.n_train == gap.up_count == 4
    assert gap.feature_available is False
    assert gap.logistic_probability_exact is gap.baseline_probability_exact is None
    assert got.friday_fix == V_FIX


@pytest.mark.parametrize("kind", ["missing", "all-withheld", "projection", "saturated", "minsub"])
def test_missing_and_unsupported_lane_never_reissues_or_imputes_probability(tmp_path, kind):
    raw = {
        "missing": TRAIN,
        "all-withheld": (),
        "projection": (*TRAIN, replace(V_FIX, price=D("1e400"))),
        "saturated": (*REVERSE, replace(V_FIX, price=D(100000))),
        "minsub": (*REVERSE, replace(V_FIX, price=D(7244))),
    }[kind]
    sources, args = _archive_set(tmp_path, rows=raw)
    got = _assert_actual(_run(args), sources, args)
    if kind == "missing":
        assert got.friday_fix is None
        assert all(
            t.status == "FEATURE_DROPPED" and t.reason == "feature_unavailable" for t in got.targets
        )
    elif kind == "all-withheld":
        assert got.friday_fix is got.basis is None
        assert all(
            t.status == "ABSTAINED" and t.fit_reason == "insufficient_training_rows"
            for t in got.targets
        )
    elif kind == "minsub":
        assert got.friday_fix.price == D(7244)
        assert any(t.logistic_probability_exact == F(1, 2**1074) for t in got.targets)
    else:
        assert got.friday_fix == raw[-1] and got.basis == BASIS
        expected = "unsupported_projection" if kind == "projection" else "probability_saturated"
        assert any(t.status == "ABSTAINED" and t.reason == expected for t in got.targets)
        for t in got.targets:
            if t.status == "ABSTAINED":
                assert t.feature_available and t.logistic_probability_exact is None
                assert t.baseline_probability_exact is not None


def test_different_target_specific_training_counts_and_maturity_are_not_forced_equal(tmp_path):
    # Missing last Monday close removes CLOSE/INTRA, but GAP remains mature.
    # All admitted facts on the same basis. Each target has its own denominator.
    raw = (*TRAIN[:-1], V_FIX)
    sources, args = _archive_set(tmp_path, rows=raw)
    got = _assert_actual(_run(args), sources, args)
    assert [lane.n_train for lane in got.targets] == [3, 4, 3]
    assert all(lane.status == "ISSUED" for lane in got.targets)
    assert got.friday_fix == V_FIX and got.basis == BASIS


def test_approved_later_batch_changes_and_poison_do_not_leak_unselected_fridays_or_outcomes(
    tmp_path,
):
    # Both separately approved three-target batches have the same selected first
    # Friday and common virtual issuance cut, but different second Friday.
    anchors = (*ANCHORS, V, VAL2)
    cut = VAL2.cutoff + US
    raw = (*RAW, FEATURE2, OPEN, CLOSE, replace(CLOSE, ref="conflict-monday", price=D(3)))
    one, args = _archive_set(
        tmp_path, plan=LONG_PLAN, anchors=anchors, rows=raw, cut=cut, prefix="first"
    )
    second_raw = (*RAW, replace(FEATURE2, ref="later-selected-other-row", price=D(91)))
    two, next_args = _archive_set(
        tmp_path, plan=LONG_PLAN, anchors=anchors, rows=second_raw, cut=cut, prefix="second"
    )
    assert all(one[t][0].sha256 != two[t][0].sha256 for t in TARGETS)
    before = _snapshot(tmp_path)
    base = _assert_actual(_run(args), one, args)
    later = _assert_actual(_run(next_args), two, next_args)
    assert later == base and base.friday_fix == V_FIX
    assert VAL2.friday.isoformat() not in repr(base)
    assert FEATURE2.ref not in repr(base) and "later-selected-other-row" not in repr(base)
    # Strict issue-cut filter means later known-only malformed data / future
    # duplicate anchors cannot change the exact selected proof.
    late = replace(FEATURE2, revision=3, ref="future-malformed", available_at=cut + US)
    object.__setattr__(late, "price", "invalid after cut")
    future = WeeklyAnchor(_t("2026-04-17", "20:00").date(), _t("2026-04-17", "20:00"))
    assert (
        _run(
            args,
            issue_rows=(*raw, late, OPEN2, CLOSE2),
            anchors=(*anchors, future, future),
        )
        == base
    )
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_exact_selected_anchor_and_clock_boundary_excludes_late_price_without_fallback(
    tmp_path, clock
):
    anchor = replace(V, cutoff=FIT + US)
    anchors = (*ANCHORS, anchor, H)
    # Revision2 visible exactly at the anchor, revision3 visible after anchor
    # but before the separately approved archive cut. No re-selection.
    price = replace(V_FIX, revision=2, ref="selected-revision", **{clock: FIT + US})
    future = replace(V_FIX, revision=3, ref="after-friday", price=D(9), **{clock: FIT + 2 * US})
    cut = FIT + 3 * US
    sources, args = _archive_set(
        tmp_path, anchors=anchors, rows=(*RAW, price, future), cut=cut, anchor=anchor
    )
    got = _assert_actual(_run(args), sources, args)
    assert got.friday_fix == price
    for wrong_anchor in (V, replace(anchor, cutoff=anchor.cutoff + US)):
        with pytest.raises(ValueError):
            _run(args, anchor=wrong_anchor)


@pytest.mark.parametrize(
    "kind", ["preclose", "holiday", "absent", "future-anchor", "holdout", "outside-calendar"]
)
def test_selected_friday_must_be_exact_approved_reviewed_regular_eod_anchor(tmp_path, kind):
    if kind == "preclose":
        # Withheld fit can archive this anchor without feature selection;
        # selected Friday snapshot nevertheless requires actual EOD.
        target = replace(V, cutoff=FIT - US)
        fit = FIT - timedelta(days=7)
        plan = DevelopmentPlan(HOLD, (BaselineWindow(fit, HOLD),))
        _, args = _archive_set(
            tmp_path, plan=plan, rows=(), anchors=(target,), anchor=target, cut=CUT
        )
    elif kind == "holiday":
        holiday = _t("2026-04-03", "20:00")
        target = WeeklyAnchor(holiday.date(), holiday)
        _, args = _archive_set(
            tmp_path, plan=LONG_PLAN, rows=(), anchors=(target,), anchor=target, cut=holiday + US
        )
    else:
        _, args = _archive_set(tmp_path)
        target = {
            "absent": replace(V, cutoff=V.cutoff + US),
            "future-anchor": VAL2,
            "holdout": H,
            "outside-calendar": WeeklyAnchor(date(2029, 1, 5), _t("2029-01-05", "21:00")),
        }[kind]
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError):
        _run(args, anchor=target)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "kind",
    [
        "ref",
        "revision",
        "price",
        "clock",
        "nonfinal",
        "generation",
        "currency",
        "series",
        "plan",
        "no-anchor",
    ],
)
def test_distinct_individually_approved_archive_cannot_join_wrong_shared_source(tmp_path, kind):
    # Separate receipt is perfectly legitimate for its own raw input; no
    # detached hash, matching target name, equal numeric value, or status is
    # sufficient to substitute it into a shared selected Friday proof.
    selected = replace(V, cutoff=FIT + 2 * US)
    anchors = (*ANCHORS, selected, H)
    cut = FIT + 3 * US
    changes = {}
    if kind in ("ref", "revision", "price", "clock", "nonfinal"):
        feature = {
            "ref": replace(V_FIX, ref="different-selected-ref"),
            "revision": replace(V_FIX, revision=2),
            "price": replace(V_FIX, price=D(151)),
            "clock": replace(V_FIX, ingested_at=FIT + US),
            "nonfinal": replace(V_FIX, final=False),
        }[kind]
        changes["rows"] = (*TRAIN, feature)
    elif kind in ("generation", "currency"):
        changes["rows"] = tuple(
            replace(r, **{kind: "other" if kind == "generation" else "EUR"}) for r in RAW
        )
    elif kind == "series":
        changes["series_id"] = "other-series"
        changes["rows"] = tuple(replace(r, series_id="other-series") for r in RAW)
    elif kind == "plan":
        changes["plan"] = LONG_PLAN
    else:
        changes["anchors"] = ANCHORS
    _, args = _archive_set(
        tmp_path, anchors=anchors, anchor=selected, cut=cut, overrides={"MONDAY_GAP": changes}
    )
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError):
        _run(args)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("withheld", [False, True])
def test_actual_shared_tape_target_specific_training_bases_conflict_even_without_selected_feature(
    tmp_path, withheld
):
    # First two Fridays admit CLOSE only on basis v1, last two GAP only on
    # basis v2. INTRA is absent. Missing common selected Friday means S83 can
    # independently approve every lane. S97 must still reject incompatible
    # admitted TRAIN basis, including a fit-withheld single-class GAP lane.
    features = (90, 110, 90, 91 if withheld else 110)
    raw = _raw(features, (100, 100, 100, 100), (100, 100, 100, 100))
    revised = tuple(
        replace(row, generation=("v2" if slot == 1 or i >= 2 and slot == 0 else "v1"))
        for i in range(4)
        for slot, row in enumerate(raw[3 * i : 3 * i + 3])
    )
    sources, args = _archive_set(tmp_path, rows=revised)
    close = json.loads(sources["MONDAY_CLOSE"][0].payload)
    gap = json.loads(sources["MONDAY_GAP"][0].payload)
    intra = json.loads(sources["MONDAY_INTRADAY"][0].payload)
    assert [len(w["training"]) for w in (close, gap, intra)] == [2, 2, 0]
    assert {x["feature"]["generation"] for x in close["training"]} == {"v1"}
    assert {x["feature"]["generation"] for x in gap["training"]} == {"v2"}
    assert gap["fit"]["reason"] == ("single_training_class" if withheld else None)
    assert all(x["predictions"][0]["feature"] is None for x in (close, gap, intra))
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError, match="basis"):
        _run(args)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("owner_subject_ref", OTHER),
        ("owner_subject_ref", ""),
        ("mode", "EXECUTION_PRE_CLOSE"),
        ("mode", "LIVE"),
        ("mode", None),
        ("series_id", "foreign"),
        ("plan", LONG_PLAN),
        ("issue_rows", TRAIN),
        ("anchors", ANCHORS),
        ("issued_as_of", CUT + US),
        ("issued_as_of", FIT),
        ("issued_as_of", HOLD),
        ("issued_as_of", CUT.replace(tzinfo=None)),
    ],
)
def test_wrong_owner_mode_cut_or_rebuild_context_refuses_and_never_mutates_archive(
    tmp_path, field, value
):
    _, args = _archive_set(tmp_path)
    before = _snapshot(tmp_path)
    with pytest.raises((ValueError, OSError)):
        _run(args, **{field: value})
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "kind",
    [
        "missing",
        "extra",
        "list",
        "not-ref",
        "duplicate-target",
        "duplicate-id",
        "duplicate-issue-pin",
        "duplicate-approval-pin",
        "target-swap",
        "wrong-target",
        "wrong-id",
        "wrong-pin",
        "wrong-approval",
        "bad-sha",
        "bad-id",
    ],
)
def test_exact_three_native_distinct_archive_refs_only(tmp_path, kind):
    _, args = _archive_set(tmp_path)
    a, b, c = args["issues"]
    mutations = {
        "missing": (a, b),
        "extra": (a, b, c, a),
        "list": [a, b, c],
        "not-ref": (a, b, dict(target=c.target, report_id=c.report_id)),
        "duplicate-target": (a, b, replace(c, target=a.target)),
        "duplicate-id": (a, b, replace(c, report_id=a.report_id)),
        "duplicate-issue-pin": (a, b, replace(c, issue_sha256=a.issue_sha256)),
        "duplicate-approval-pin": (a, b, replace(c, approval_sha256=a.approval_sha256)),
        "target-swap": (replace(a, target=b.target), replace(b, target=a.target), c),
        "wrong-target": (a, b, replace(c, target="NO_TARGET")),
        "wrong-id": (a, b, replace(c, report_id="unbound-ref")),
        "wrong-pin": (a, b, replace(c, issue_sha256="0" * 64)),
        "wrong-approval": (a, b, replace(c, approval_sha256="0" * 64)),
        "bad-sha": (a, b, replace(c, issue_sha256="A" * 64)),
        "bad-id": (a, b, replace(c, report_id="../path")),
    }
    before = _snapshot(tmp_path)
    with pytest.raises((ValueError, OSError)):
        _run(args, issues=mutations[kind])
    assert _snapshot(tmp_path) == before


def test_other_owner_actual_receipt_is_not_substitutable_even_same_raw_artifact_hash(tmp_path):
    _, args = _archive_set(tmp_path)
    _, other = _archive_set(tmp_path, owner=OTHER, prefix="other-owner")
    a, b, c = args["issues"]
    foreign = other["issues"][2]
    assert c.issue_sha256 == foreign.issue_sha256 and c.approval_sha256 != foreign.approval_sha256
    before = _snapshot(tmp_path)
    with pytest.raises((ValueError, OSError)):
        _run(args, issues=(a, b, foreign))
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "kind", ["missing-marker", "missing-asset", "marker", "asset", "coherent-rehash"]
)
def test_corrupt_or_forged_rehashed_retained_bytes_do_not_decode_unverified_forecast(
    tmp_path, kind
):
    sources, args = _archive_set(tmp_path)
    ref = args["issues"][-1]
    issue, _ = sources[ref.target]
    marker, asset = _paths(tmp_path, issue, rid=ref.report_id)
    if kind == "missing-marker":
        marker.unlink()
    elif kind == "missing-asset":
        asset.unlink()
    elif kind == "marker":
        marker.write_bytes(marker.read_bytes() + b"\n")
    elif kind == "asset":
        asset.write_bytes(asset.read_bytes() + b"\n")
    else:
        wire = json.loads(issue.payload)
        wire["predictions"][0]["probability_hex"] = "0x1.0p-1"
        body = canonical(wire)
        fake = WeeklyLogisticIssueArtifact(body, digest(body))
        marker, asset2 = _paths(tmp_path, fake, rid=ref.report_id)
        asset2.write_bytes(body)
        receipt = marker_bytes(fake, rid=ref.report_id)
        marker.write_bytes(receipt)
        args["issues"] = (
            *args["issues"][:-1],
            replace(ref, issue_sha256=fake.sha256, approval_sha256=digest(receipt)),
        )
    before = _snapshot(tmp_path)
    with pytest.raises((ValueError, OSError)):
        _run(args)
    assert _snapshot(tmp_path) == before


def test_raw_original_caps_before_future_filter_and_no_outcome_parameter(tmp_path):
    _, args = _archive_set(tmp_path)
    base = _run(args)
    anchors = (*PINS, *((VAL2,) * (1024 - len(PINS))))
    tape = (*RAW, *((FEATURE2,) * (8192 - len(RAW))))
    assert _run(args, anchors=anchors, issue_rows=tape) == base
    for kwargs in (
        {"anchors": (*anchors, VAL2)},
        {"issue_rows": (*tape, FEATURE2)},
        {"anchors": list(PINS)},
        {"issue_rows": list(RAW)},
        {"issue_rows": (*RAW, None)},
    ):
        with pytest.raises(ValueError):
            _run(args, **kwargs)
    with pytest.raises(TypeError):
        _run(args, outcome_rows=(OPEN, CLOSE))


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_latest_visible_nonfinal_selected_friday_is_dropped_never_reverts_to_old(tmp_path, clock):
    anchor = replace(V, cutoff=FIT + US)
    cut = FIT + 2 * US
    known = replace(V_FIX, revision=2, ref="latest-nonfinal", final=False, **{clock: anchor.cutoff})
    sources, args = _archive_set(
        tmp_path, anchor=anchor, anchors=(*ANCHORS, anchor, H), rows=(*RAW, known), cut=cut
    )
    got = _assert_actual(_run(args), sources, args)
    assert got.friday_fix is got.basis is None
    assert all(
        t.status == "FEATURE_DROPPED" and t.logistic_probability_exact is None for t in got.targets
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_forged_dst_dual_issue_clocks_normalize_absolute_instants_and_keep_selected_friday(
    tmp_path, reverse
):
    ny = ZoneInfo("America/New_York")
    a = datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    b = a.replace(fold=1)
    early, later = a.astimezone(UTC), b.astimezone(UTC)
    assert a == b and later - early == timedelta(hours=1)
    late_first, late_second = (b, a) if reverse else (a, b)
    event = _t("2026-10-30", "20:00")
    selected = WeeklyAnchor(event.date(), event)
    feature = _fix(event, 150, "oct-friday")
    normal = replace(
        feature,
        revision=2,
        ref="late-dst",
        price=D(9),
        available_at=late_first,
        ingested_at=late_second,
    )
    forged = replace(normal)
    object.__setattr__(forged, "available_at", late_first)
    object.__setattr__(forged, "ingested_at", late_second)
    object.__setattr__(forged, "event_at", event.astimezone(ny))
    end = _t("2026-12-04", "21:00")
    plan = DevelopmentPlan(_t("2026-12-11", "21:00"), (BaselineWindow(FIT, end),))
    raw = (*TRAIN, feature, forged)
    anchors = (*ANCHORS, selected)
    s1, p1 = _archive_set(
        tmp_path, plan=plan, anchor=selected, anchors=anchors, rows=raw, cut=a, prefix="first-fold"
    )
    s2, p2 = _archive_set(
        tmp_path, plan=plan, anchor=selected, anchors=anchors, rows=raw, cut=b, prefix="second-fold"
    )
    before = _snapshot(tmp_path)
    one = _assert_actual(_run(p1), s1, p1)
    two = _assert_actual(_run(p2, issue_rows=(*TRAIN, feature, normal)), s2, p2)
    assert one.issued_as_of == early and two.issued_as_of == later
    assert one.friday_fix == two.friday_fix == feature and one.targets == two.targets
    assert _run(p1, issued_as_of=early) == one
    with pytest.raises(ValueError):
        _run(p1, issued_as_of=later)
    assert _snapshot(tmp_path) == before


def test_reviewed_early_close_exact_eod_recognized_but_incomplete_feature_week_stays_dropped(
    tmp_path,
):
    event = _t("2026-11-27", "18:00")
    selected = WeeklyAnchor(event.date(), event)
    end = _t("2026-12-04", "21:00")
    plan = DevelopmentPlan(_t("2026-12-11", "21:00"), (BaselineWindow(FIT, end),))
    sources, args = _archive_set(
        tmp_path,
        plan=plan,
        anchors=(*ANCHORS, selected),
        rows=(*TRAIN, _fix(event, 150, "early-close")),
        cut=event,
        anchor=selected,
    )
    got = _assert_actual(_run(args), sources, args)
    assert got.friday_fix is got.basis is None
    assert all(t.status == "FEATURE_DROPPED" for t in got.targets)
    with pytest.raises(ValueError):
        _run(args, anchor=replace(selected, cutoff=event - US))


def test_utc_alias_permutation_and_hostile_decimal_context_leave_projection_and_registry_unchanged(
    tmp_path,
):
    _, args = _archive_set(tmp_path)
    got = _run(args)
    before = _snapshot(tmp_path)
    with localcontext() as context:
        context.prec = 3
        context.rounding = ROUND_DOWN
        context.traps[Inexact] = context.traps[Rounded] = True
        context.flags[Rounded] = True
        prior = (context.prec, context.rounding, dict(context.flags), dict(context.traps))
        assert (
            _run(
                args,
                issued_as_of=CUT.astimezone(OFFSET),
                anchors=tuple(replace(a, cutoff=a.cutoff.astimezone(OFFSET)) for a in PINS[::-1]),
                issue_rows=RAW[::-1],
                anchor=replace(V, cutoff=V.cutoff.astimezone(OFFSET)),
                issues=args["issues"][::-1],
            )
            == got
        )
        assert prior == (context.prec, context.rounding, dict(context.flags), dict(context.traps))
    assert _snapshot(tmp_path) == before


def test_actual_all_three_registry_reads_then_rebuilds_before_selecting_any_lane(
    tmp_path, monkeypatch
):
    sources, args = _archive_set(
        tmp_path, plan=LONG_PLAN, anchors=(*ANCHORS, V, VAL2), rows=(*RAW, FEATURE2)
    )
    original = _run(args)
    before = _snapshot(tmp_path)
    calls = []
    real_read = snapshot.read_approved_weekly_logistic_issue_artifact
    real_prefix = snapshot._prefix
    real_verify = snapshot.verify_weekly_logistic_issue_artifact
    real_lane = snapshot._lane

    def read(**kw):
        calls.append(("read", kw["report_id"]))
        return real_read(**kw)

    def prefix(*a, **kw):
        calls.append(("prefix", None))
        return real_prefix(*a, **kw)

    def verify(**kw):
        calls.append(("verify", kw["target"]))
        assert kw["expected_payload"] == sources[kw["target"]][0].payload
        assert kw["anchors"] == (*ANCHORS, V)
        assert kw["rows"] == RAW
        return real_verify(**kw)

    def lane(wire, **kw):
        calls.append(("lane", kw["target"]))
        return real_lane(wire, **kw)

    monkeypatch.setattr(snapshot, "read_approved_weekly_logistic_issue_artifact", read)
    monkeypatch.setattr(snapshot, "_prefix", prefix)
    monkeypatch.setattr(snapshot, "verify_weekly_logistic_issue_artifact", verify)
    monkeypatch.setattr(snapshot, "_lane", lane)
    assert _run(args, issues=args["issues"][::-1]) == original
    assert calls == [
        *(("read", ref.report_id) for ref in args["issues"]),
        ("prefix", None),
        *(("verify", target) for target in TARGETS),
        *(("lane", target) for target in TARGETS),
    ]
    assert _snapshot(tmp_path) == before


def test_bad_third_archive_cannot_read_raw_prefix_or_extract_partial_target(tmp_path, monkeypatch):
    _, args = _archive_set(tmp_path)
    before = _snapshot(tmp_path)

    def forbidden(*unused, **kw):
        pytest.fail("unverified third receipt crossed raw replay/partial extraction")

    monkeypatch.setattr(snapshot, "_prefix", forbidden)
    monkeypatch.setattr(snapshot, "verify_weekly_logistic_issue_artifact", forbidden)
    monkeypatch.setattr(snapshot, "_lane", forbidden)
    with pytest.raises(ValueError):
        _run(
            args,
            issues=(*args["issues"][:-1], replace(args["issues"][-1], approval_sha256="0" * 64)),
        )
    assert _snapshot(tmp_path) == before


def test_pin_valid_but_wrong_third_raw_rebuild_refuses_before_extracting_first_two(
    tmp_path, monkeypatch
):
    _, args = _archive_set(
        tmp_path, overrides={"MONDAY_INTRADAY": {"rows": (*TRAIN, replace(V_FIX, ref="other"))}}
    )
    before = _snapshot(tmp_path)

    def forbidden(*unused, **kw):
        pytest.fail("selected partial result before all three actual S83 rebuilt")

    monkeypatch.setattr(snapshot, "_lane", forbidden)
    with pytest.raises(ValueError, match="rebuilt logistic issue differs"):
        _run(args)
    assert _snapshot(tmp_path) == before

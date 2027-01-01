"""S99: canonical selected-Friday synthetic report and separate raw-rebuilt approval.

Detached report validation checks only disclosed semantics and retained pins;
the approval path always independently re-runs actual S98 from the raw facts.
"""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from itertools import permutations
from threading import Barrier
from zoneinfo import ZoneInfo

import pytest
from test_phase4_approved_weekly_logistic_evaluation import _forbidden_outcome, _snapshot
from test_phase4_approved_weekly_logistic_friday_reconciliation import _run as actual
from test_phase4_approved_weekly_logistic_friday_snapshot import TARGETS, _archive_set
from test_phase4_weekly_correlation import ANCHORS, FIT, HOLD, US, _raw, _t
from test_phase4_weekly_logistic_comparison import (
    CLOSE,
    CLOSE2,
    FEATURE2,
    OPEN,
    OPEN2,
    SCORE_AT,
    VAL2,
)
from test_phase4_weekly_logistic_evaluation_report import _number, _pair, _time
from test_phase4_weekly_logistic_inputs import PINS, TRAIN, V_FIX, V
from test_phase4_weekly_logistic_issue import LONG_PLAN, REVERSE
from test_phase4_weekly_logistic_issue_registry import (
    CUT,
    MODE,
    OFFSET,
    OTHER,
    OWNER,
    RAW,
    _paths,
    canonical,
    digest,
)

from autoaxe.application import (
    approved_weekly_logistic_friday_reconciliation_report as report_module,
)
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.infrastructure import weekly_logistic_friday_reconciliation_report_registry as registry

D, F = Decimal, Fraction
REPORT_ID = "friday-reconciliation"
SCHEMA = "weekly-logistic-friday-reconciliation-report-v1"
ASSET_PREFIX = "weekly-logistic-friday-reconciliation-report-"
FIELDS = (
    "schema scope mode external_order_allowed model_version owner_sha256 issues "
    "series_id window holdout_start issued_as_of score_at anchor targets"
)
TARGET_FIELDS = (
    "target status reason fit_reason n_train up_count feature_available "
    "logistic_probability_exact baseline_probability_exact outcome"
)


def _build(args, *, score_at=SCORE_AT, outcome_rows=(OPEN, CLOSE), **changes):
    return report_module.build_approved_weekly_logistic_friday_reconciliation_report(
        **(args | changes), score_at=score_at, outcome_rows=outcome_rows
    )


def _approve(
    args,
    report,
    *,
    rid=REPORT_ID,
    approved=True,
    score_at=SCORE_AT,
    outcome_rows=(OPEN, CLOSE),
    **changes,
):
    return registry.approve_weekly_logistic_friday_reconciliation_report(
        **(args | changes),
        report_id=rid,
        report_sha256=report.sha256,
        approved=approved,
        score_at=score_at,
        outcome_rows=outcome_rows,
    )


def _read(root, report, pin, *, owner=OWNER, rid=REPORT_ID):
    return registry.read_approved_weekly_logistic_friday_reconciliation_report(
        registry_root=root,
        owner_subject_ref=owner,
        report_id=rid,
        report_sha256=report.sha256,
        approval_sha256=pin,
    )


def _validate(report, *, owner=OWNER):
    return report_module.validate_weekly_logistic_friday_reconciliation_report(
        report.payload, report.sha256, owner_subject_ref=owner
    )


def _report_paths(root, report, *, owner=OWNER, rid=REPORT_ID):
    owner_hash = digest(owner.encode("ascii"))
    return (
        root / f"{ASSET_PREFIX}approved-{owner_hash}-{rid}.json",
        root / f"{ASSET_PREFIX}{report.sha256}.json",
    )


def _marker(report, *, owner=OWNER, rid=REPORT_ID):
    return canonical(
        {
            "schema": "weekly-logistic-friday-reconciliation-report-approval-v1",
            "scope": "synthetic-development",
            "mode": MODE,
            "external_order_allowed": False,
            "owner_sha256": digest(owner.encode("ascii")),
            "report_id": rid,
            "report_sha256": report.sha256,
            "report_bytes": len(report.payload),
        }
    )


def _assert_actual(report, observed, args):
    data = json.loads(report.payload)
    assert type(report.payload) is bytes and report.payload == canonical(data)
    assert report.sha256 == digest(report.payload)
    assert set(data) == set(FIELDS.split())
    snap = observed.snapshot
    refs = {r.target: r for r in args["issues"]}
    lanes = []
    for forecast, outcome in zip(snap.targets, observed.targets, strict=True):
        assert forecast.target == outcome.target
        label = outcome.label
        lanes.append(
            {
                "target": forecast.target,
                "status": forecast.status,
                "reason": forecast.reason,
                "fit_reason": forecast.fit_reason,
                "n_train": forecast.n_train,
                "up_count": forecast.up_count,
                "feature_available": forecast.feature_available,
                "logistic_probability_exact": _pair(forecast.logistic_probability_exact),
                "baseline_probability_exact": _pair(forecast.baseline_probability_exact),
                "outcome": {
                    "status": outcome.status,
                    "reason": outcome.reason,
                    "label": None
                    if label is None
                    else {
                        "return_pct": _number(label.return_pct),
                        "up": label.up,
                        "known_at": _time(label.known_at),
                    },
                },
            }
        )
    assert data == {
        "schema": SCHEMA,
        "scope": "synthetic-development",
        "mode": MODE,
        "external_order_allowed": False,
        "model_version": "weekly-logistic-l2-c1-v1",
        "owner_sha256": digest(args["owner_subject_ref"].encode("ascii")),
        "issues": [
            {
                "target": t,
                "report_id": refs[t].report_id,
                "issue_sha256": refs[t].issue_sha256,
                "approval_sha256": refs[t].approval_sha256,
            }
            for t in TARGETS
        ],
        "series_id": snap.series_id,
        "window": {
            "fit_at": _time(snap.window.fit_at),
            "validation_end": _time(snap.window.validation_end),
        },
        "holdout_start": _time(snap.holdout_start),
        "issued_as_of": _time(snap.issued_as_of),
        "score_at": _time(observed.score_at),
        "anchor": {"friday": snap.anchor.friday.isoformat(), "cutoff": _time(snap.anchor.cutoff)},
        "targets": lanes,
    }
    assert all(set(row) == set(TARGET_FIELDS.split()) for row in lanes)
    assert _validate(report, owner=args["owner_subject_ref"]) == data
    return data


@pytest.mark.parametrize(
    "cut", [CUT, OPEN.event_at - US, OPEN.event_at, CLOSE.event_at - US, CLOSE.event_at, SCORE_AT]
)
def test_actual_s98_canonical_wire_exact_three_target_independent_maturity_and_no_raw_data(
    tmp_path, cut
):
    _, args = _archive_set(tmp_path)
    before = _snapshot(tmp_path)
    report = _build(args, score_at=cut)
    data = _assert_actual(report, actual(args, score_at=cut), args)
    close, gap, intra = [t["outcome"] for t in data["targets"]]
    if cut < OPEN.event_at:
        assert gap == {
            "status": "UNRESOLVED",
            "reason": "target_unavailable_at_score",
            "label": None,
        }
    else:
        assert gap["label"] == {"return_pct": "-2e1", "up": False, "known_at": _time(OPEN.event_at)}
    if cut < CLOSE.event_at:
        assert close["status"] == intra["status"] == "UNRESOLVED"
    else:
        assert close["label"] == {
            "return_pct": "2e1",
            "up": True,
            "known_at": _time(CLOSE.event_at),
        }
        assert intra["label"] == {
            "return_pct": "5e1",
            "up": True,
            "known_at": _time(CLOSE.event_at),
        }
    for forbidden in (
        OWNER,
        V_FIX.ref,
        OPEN.ref,
        CLOSE.ref,
        TRAIN[0].ref,
        "friday_fix",
        "basis",
        "target_fixes",
        "feature_refs",
        "coefficient_hex",
        "intercept_hex",
        "training",
        "target_id",
        "predictions",
    ):
        assert forbidden.encode() not in report.payload
    assert _snapshot(tmp_path) == before  # build isn't report approval


def test_all_ref_permutations_exact_same_canonical_selected_only_report(tmp_path):
    _, args = _archive_set(tmp_path)
    expected = _build(args)
    before = _snapshot(tmp_path)
    for order in permutations(args["issues"]):
        assert (
            _build(
                args,
                issues=order,
                issue_rows=RAW[::-1],
                anchors=PINS[::-1],
                outcome_rows=(CLOSE, OPEN),
            )
            == expected
        )
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("kind", ["flat", "minus100", "negative"])
def test_exact_known_zero_negative_and_decimal34_rounded_minus100_not_unresolved(tmp_path, kind):
    _, args = _archive_set(tmp_path)
    o = replace(OPEN, price=D(150))
    c = replace(CLOSE, price=D(150 if kind == "flat" else "1e-100" if kind == "minus100" else 120))
    rows = (o, c)
    data = _assert_actual(_build(args, outcome_rows=rows), actual(args, outcome_rows=rows), args)
    expected = {"flat": "0", "minus100": "-1e2", "negative": "-2e1"}[kind]
    assert all(row["outcome"]["status"] == "KNOWN" for row in data["targets"])
    assert data["targets"][0]["outcome"]["label"]["return_pct"] == expected
    assert data["targets"][1]["outcome"]["label"]["return_pct"] == "0"
    assert data["targets"][2]["outcome"]["label"]["return_pct"] == expected
    assert all(row["outcome"]["label"]["up"] is False for row in data["targets"])


@pytest.mark.parametrize("value", ["1e-999995", "1e-1000000"])
def test_native_decimal34_extreme_actual_return_preserves_known_vs_arithmetic_unknown(
    tmp_path, value
):
    _, args = _archive_set(tmp_path, rows=(*TRAIN, replace(V_FIX, price=D(value))))
    report = _build(args)
    data = _assert_actual(report, actual(args), args)
    close, gap, intra = [row["outcome"] for row in data["targets"]]
    assert intra["label"]["return_pct"] == "5e1"
    if value == "1e-999995":
        assert close["status"] == gap["status"] == "KNOWN"
        assert D(close["label"]["return_pct"]) == D("1.8e999999")
        assert D(gap["label"]["return_pct"]) == D("1.2e999999")
    else:
        assert (
            close
            == gap
            == {"status": "UNRESOLVED", "reason": "target_unsupported_arithmetic", "label": None}
        )
    pin = _approve(args, report)
    assert _read(tmp_path, report, pin) == report


@pytest.mark.parametrize("only", ["MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"])
def test_single_issued_sibling_never_leaks_unissued_probability_or_outcome(tmp_path, only):
    raw = {
        "MONDAY_CLOSE": _raw((90, 90, 110, 110), (120, 120, 140, 140), (80, 100, 100, 120)),
        "MONDAY_GAP": _raw((90, 90, 110, 110), (80, 95, 100, 120), (150, 150, 150, 150)),
        "MONDAY_INTRADAY": _raw((90, 90, 110, 110), (120, 120, 140, 140), (100, 130, 120, 150)),
    }[only]
    _, args = _archive_set(tmp_path, rows=(*raw, V_FIX))
    data = _assert_actual(_build(args), actual(args), args)
    for row in data["targets"]:
        if row["target"] == only:
            assert row["status"] == "ISSUED" and row["outcome"]["status"] == "KNOWN"
        else:
            assert row["status"] == "ABSTAINED" and row["reason"] == "fit_abstained"
            assert row["baseline_probability_exact"] is row["logistic_probability_exact"] is None
            assert row["outcome"] == {
                "status": "NOT_EVALUATED",
                "reason": "fit_abstained",
                "label": None,
            }


@pytest.mark.parametrize("kind", ["missing", "withheld", "projection", "saturated"])
def test_no_issued_target_no_outcome_payload_even_known_feature_and_baseline(tmp_path, kind):
    raw = {
        "missing": TRAIN,
        "withheld": (),
        "projection": (*TRAIN, replace(V_FIX, price=D("1e400"))),
        "saturated": (*REVERSE, replace(V_FIX, price=D(100000))),
    }[kind]
    _, args = _archive_set(tmp_path, rows=raw)
    poison = (_forbidden_outcome(),)
    report = _build(args, outcome_rows=poison)
    data = _assert_actual(report, actual(args, outcome_rows=poison), args)
    for row in data["targets"]:
        assert row["outcome"] == {"status": "NOT_EVALUATED", "reason": row["reason"], "label": None}
        assert row["logistic_probability_exact"] is None
        if kind in ("projection", "saturated"):
            assert row["feature_available"] and row["baseline_probability_exact"] is not None
        else:
            assert not row["feature_available"] and row["baseline_probability_exact"] is None
    pin = _approve(args, report, outcome_rows=poison)
    assert _read(tmp_path, report, pin) == report


def test_native_minimum_subnormal_probability_exact_no_float_display_rounding(tmp_path):
    _, args = _archive_set(tmp_path, rows=(*REVERSE, replace(V_FIX, price=D(7244))))
    report = _build(args)
    got = _assert_actual(report, actual(args), args)
    assert any(row["logistic_probability_exact"] == _pair(F(1, 2**1074)) for row in got["targets"])
    assert all(row["outcome"]["label"] is not None for row in got["targets"])
    pin = _approve(args, report)
    assert _read(tmp_path, report, pin) == report


@pytest.mark.parametrize("slot", ["open", "close"])
@pytest.mark.parametrize("kind", ["nonfinal", "wrong-basis", "late"])
def test_latest_selected_revision_unknown_per_affected_target_no_other_slot_damage(
    tmp_path, slot, kind
):
    _, args = _archive_set(tmp_path)
    selected = OPEN if slot == "open" else CLOSE
    changes = {
        "nonfinal": {"final": False},
        "wrong-basis": {"generation": "other"},
        "late": {"ingested_at": SCORE_AT + US},
    }[kind]
    row = replace(selected, revision=2, ref="newer-target", **changes)
    rows = (OPEN, CLOSE, row)
    data = _assert_actual(_build(args, outcome_rows=rows), actual(args, outcome_rows=rows), args)
    affected = (1, 2) if slot == "open" else (0, 2)
    for i, entry in enumerate(data["targets"]):
        if i in affected and kind != "late":
            assert entry["outcome"] == {
                "status": "UNRESOLVED",
                "reason": "target_unavailable_at_score"
                if kind == "nonfinal"
                else "target_basis_mismatch",
                "label": None,
            }
        else:
            assert entry["outcome"]["status"] == "KNOWN"


def test_later_selected_monday_revision_and_distinct_approval_keeps_old_report_immutable(tmp_path):
    _, args = _archive_set(tmp_path)
    early = _build(args, score_at=CUT)
    old_pin = _approve(args, early, score_at=CUT, rid="older")
    before = _snapshot(tmp_path)
    at = CLOSE.event_at + US
    revised = replace(CLOSE, revision=2, price=D(90), ref="later-close", ingested_at=at)
    control = _build(args, score_at=CLOSE.event_at, outcome_rows=(OPEN, CLOSE, revised))
    changed = _build(args, score_at=at, outcome_rows=(OPEN, revised, CLOSE))
    x = _assert_actual(
        control, actual(args, score_at=CLOSE.event_at, outcome_rows=(OPEN, CLOSE, revised)), args
    )
    y = _assert_actual(
        changed, actual(args, score_at=at, outcome_rows=(OPEN, revised, CLOSE)), args
    )
    assert x["targets"][0]["outcome"]["label"]["up"] is True
    assert y["targets"][0]["outcome"]["label"]["up"] is False
    assert (
        x["targets"][0]["logistic_probability_exact"]
        == y["targets"][0]["logistic_probability_exact"]
    )
    assert len({early.sha256, control.sha256, changed.sha256}) == 3
    assert _read(tmp_path, early, old_pin, rid="older") == early
    with pytest.raises(ValueError):
        _approve(args, changed, score_at=at, outcome_rows=(OPEN, revised, CLOSE), rid="older")
    assert _snapshot(tmp_path) == before


def test_later_unselected_batch_changes_receipt_pins_not_selected_forecasts_or_outcomes(tmp_path):
    common = dict(plan=LONG_PLAN, anchors=(*ANCHORS, V, VAL2), cut=VAL2.cutoff + US)
    _, a = _archive_set(tmp_path, **common, rows=(*RAW, FEATURE2, OPEN, CLOSE), prefix="first")
    _, b = _archive_set(
        tmp_path,
        **common,
        rows=(*RAW, replace(FEATURE2, ref="different-unselected", price=D(91))),
        prefix="second",
    )
    cut = CLOSE2.event_at
    clean = _build(a, score_at=cut)
    poison = replace(CLOSE2, ref="bad-unselected")
    object.__setattr__(poison, "price", "never selected")
    newer = _build(b, score_at=cut, outcome_rows=(OPEN, CLOSE, OPEN2, CLOSE2, poison))
    x = _validate(clean)
    y = _validate(newer)
    assert x["issues"] != y["issues"] and clean.sha256 != newer.sha256
    assert {k: v for k, v in x.items() if k != "issues"} == {
        k: v for k, v in y.items() if k != "issues"
    }
    assert (
        FEATURE2.ref.encode() not in clean.payload and b"different-unselected" not in newer.payload
    )
    # Outcome tape is separate: issue_rows alone has Monday facts but cannot
    # materialize any label without independent outcome evidence.
    no_labels = _validate(_build(a, score_at=cut, outcome_rows=()))
    assert all(row["outcome"]["label"] is None for row in no_labels["targets"])


@pytest.mark.parametrize("late_slot", ["open", "close"])
def test_all_known_precise_monday_cross_known_at_max_not_earlier_independent_clocks(
    tmp_path, late_slot
):
    _, args = _archive_set(tmp_path)
    at = CLOSE.event_at + US
    if late_slot == "open":
        rows = (replace(OPEN, ingested_at=at), CLOSE)
    else:
        rows = (OPEN, replace(CLOSE, available_at=at))
    report = _build(args, score_at=at, outcome_rows=rows)
    data = _assert_actual(report, actual(args, score_at=at, outcome_rows=rows), args)
    stamps = [row["outcome"]["label"]["known_at"] for row in data["targets"]]
    assert datetime.fromisoformat(stamps[2]) == max(datetime.fromisoformat(s) for s in stamps[:2])
    assert stamps[2] == _time(at)


def _forged(report, mutate):
    data = json.loads(report.payload)
    mutate(data)
    body = canonical(data)
    return replace(report, payload=body, sha256=digest(body))


@pytest.mark.parametrize(
    "mutation",
    [
        "schema",
        "scope",
        "mode",
        "external",
        "model",
        "owner",
        "series",
        "unexpected-field",
        "issues-missing",
        "issue-order",
        "issue-target",
        "issue-id",
        "issue-pin",
        "issue-approval",
        "duplicate-id",
        "duplicate-pin",
        "duplicate-cross-pin",
        "issue-extra",
        "fit-after-end",
        "holdout",
        "issue-before-anchor",
        "score-before-issue",
        "score-holdout",
        "anchor-date",
        "anchor-preclose",
        "anchor-holiday",
        "time-noncanonical",
        "target-order",
        "target-duplicate",
        "target-missing",
        "target-extra",
        "fit-reason",
        "forecast-status",
        "forecast-reason",
        "feature-type",
        "feature-missing",
        "train-type",
        "train-bound",
        "up-bound",
        "base-missing",
        "base-wrong",
        "base-nonreduced",
        "base-endpoint",
        "p-shape",
        "p-nondyad",
        "p-zero",
        "p-one",
        "p-denom-zero",
        "p-type",
        "p-length",
        "p-underflow",
        "p-leading-zero",
        "outcome-status",
        "outcome-reason",
        "label-missing",
        "label-extra",
        "up-type",
        "up-sign",
        "pct-below-minus100",
        "pct-plain",
        "pct-exp-plus",
        "pct-exp-negative-zero",
        "pct-trailing-zero",
        "pct-leading-zero",
        "pct-negative-zero",
        "pct-long-coeff",
        "pct-over-emax",
        "pct-below-etiny",
        "known-before-monday",
        "known-after-score",
        "known-noncanonical",
        "intraday-known-max",
    ],
)
def test_rehashed_impossible_semantics_never_validate_or_approve(tmp_path, mutation):
    _, args = _archive_set(tmp_path)
    report = _build(args)
    before = _snapshot(tmp_path)

    def mutate(d):
        ref = d["issues"][0]
        target = d["targets"][0]
        outcome = target["outcome"]
        label = outcome["label"]
        actions = {
            "schema": (d, "schema", "other"),
            "scope": (d, "scope", "live"),
            "mode": (d, "mode", "EXECUTION_PRE_CLOSE"),
            "external": (d, "external_order_allowed", True),
            "model": (d, "model_version", "arbitrary"),
            "owner": (d, "owner_sha256", digest(OTHER.encode())),
            "series": (d, "series_id", ""),
            "unexpected-field": (d, "basis", ["private"]),
            "issues-missing": (d, "issues", d["issues"][:2]),
            "issue-order": (d, "issues", d["issues"][::-1]),
            "issue-target": (ref, "target", "MONDAY_GAP"),
            "issue-id": (ref, "report_id", "../outside"),
            "issue-pin": (ref, "issue_sha256", "X" * 64),
            "issue-approval": (ref, "approval_sha256", "0" * 63),
            "duplicate-id": (ref, "report_id", d["issues"][1]["report_id"]),
            "duplicate-pin": (ref, "issue_sha256", d["issues"][1]["issue_sha256"]),
            "duplicate-cross-pin": (ref, "issue_sha256", d["issues"][1]["approval_sha256"]),
            "issue-extra": (ref, "payload", "untrusted"),
            "fit-after-end": (d["window"], "fit_at", d["window"]["validation_end"]),
            "holdout": (d, "holdout_start", d["window"]["fit_at"]),
            "issue-before-anchor": (d, "issued_as_of", _time(FIT - US)),
            "score-before-issue": (d, "score_at", _time(FIT)),
            "score-holdout": (d, "score_at", d["holdout_start"]),
            "anchor-date": (d["anchor"], "friday", "2026-03-28"),
            "anchor-preclose": (d["anchor"], "cutoff", _time(FIT - US)),
            "anchor-holiday": (
                d,
                "anchor",
                {"friday": "2026-04-03", "cutoff": "2026-04-03T20:00:00Z"},
            ),
            "time-noncanonical": (d, "score_at", SCORE_AT.isoformat()),
            "target-order": (d, "targets", d["targets"][::-1]),
            "target-duplicate": (target, "target", "MONDAY_GAP"),
            "target-missing": (d, "targets", d["targets"][:2]),
            "target-extra": (d, "targets", [*d["targets"], target]),
            "fit-reason": (target, "fit_reason", "single_training_class"),
            "forecast-status": (target, "status", "ABSTAINED"),
            "forecast-reason": (target, "reason", "probability_saturated"),
            "feature-type": (target, "feature_available", 1),
            "feature-missing": (target, "feature_available", False),
            "train-type": (target, "n_train", True),
            "train-bound": (target, "n_train", 1025),
            "up-bound": (target, "up_count", target["n_train"] + 1),
            "base-missing": (target, "baseline_probability_exact", None),
            "base-wrong": (target, "baseline_probability_exact", ["1", "3"]),
            "base-nonreduced": (target, "baseline_probability_exact", ["2", "4"]),
            "base-endpoint": (target, "baseline_probability_exact", ["1", "1"]),
            "p-shape": (target, "logistic_probability_exact", ["1"]),
            "p-nondyad": (target, "logistic_probability_exact", ["1", "3"]),
            "p-zero": (target, "logistic_probability_exact", ["0", "1"]),
            "p-one": (target, "logistic_probability_exact", ["1", "1"]),
            "p-denom-zero": (target, "logistic_probability_exact", ["1", "0"]),
            "p-type": (target, "logistic_probability_exact", [1, "2"]),
            "p-length": (target, "logistic_probability_exact", ["1", "2" * 701]),
            "p-underflow": (target, "logistic_probability_exact", ["1", str(2**1075)]),
            "p-leading-zero": (target, "logistic_probability_exact", ["01", "2"]),
            "outcome-status": (outcome, "status", "NOT_EVALUATED"),
            "outcome-reason": (outcome, "reason", "target_unavailable_at_score"),
            "label-missing": (outcome, "label", None),
            "label-extra": (label, "refs", ["private", "private"]),
            "up-type": (label, "up", 1),
            "up-sign": (label, "up", False),
            "pct-below-minus100": (label, "return_pct", "-101e0"),
            "pct-plain": (label, "return_pct", "20"),
            "pct-exp-plus": (label, "return_pct", "2e+1"),
            "pct-exp-negative-zero": (label, "return_pct", "2e-0"),
            "pct-trailing-zero": (label, "return_pct", "20e0"),
            "pct-leading-zero": (label, "return_pct", "02e1"),
            "pct-negative-zero": (label, "return_pct", "-0"),
            "pct-long-coeff": (label, "return_pct", "1" * 35 + "e-34"),
            "pct-over-emax": (label, "return_pct", "1e1000000"),
            "pct-below-etiny": (label, "return_pct", "1e-1000033"),
            "known-before-monday": (label, "known_at", _time(OPEN.event_at)),
            "known-after-score": (label, "known_at", _time(SCORE_AT + US)),
            "known-noncanonical": (label, "known_at", CLOSE.event_at.isoformat()),
            "intraday-known-max": (
                d["targets"][2]["outcome"]["label"],
                "known_at",
                _time(CLOSE.event_at + US),
            ),
        }
        obj, key, value = actions[mutation]
        obj[key] = value

    bad = _forged(report, mutate)
    assert bad.sha256 != report.sha256
    with pytest.raises(ValueError):
        _validate(bad)
    with pytest.raises(ValueError):
        _approve(args, bad)
    assert _snapshot(tmp_path) == before


def test_unresolved_not_evaluated_transitions_validate_only_consistent_disclosed_status(tmp_path):
    _, args = _archive_set(tmp_path)
    early = _build(args, score_at=CUT)
    for mutate in (
        lambda d: d["targets"][0]["outcome"].update(status="KNOWN"),
        lambda d: d["targets"][0]["outcome"].update(reason="target_basis_mismatch"),
        lambda d: d["targets"][0]["outcome"].update(reason="target_unsupported_arithmetic"),
        lambda d: d["targets"][0]["outcome"].update(
            label={"return_pct": "0", "up": False, "known_at": _time(CUT)}
        ),
    ):
        with pytest.raises(ValueError):
            _validate(_forged(early, mutate))
    _, withheld_args = _archive_set(tmp_path, rows=(), prefix="withheld")
    withheld = _build(withheld_args)
    for mutate in (
        lambda d: d["targets"][0]["outcome"].update(status="UNRESOLVED"),
        lambda d: d["targets"][0]["outcome"].update(reason="feature_unavailable"),
        lambda d: d["targets"][0].update(feature_available=True),
        lambda d: d["targets"][0].update(baseline_probability_exact=["1", "2"]),
        lambda d: d["targets"][0].update(logistic_probability_exact=["1", "2"]),
    ):
        with pytest.raises(ValueError):
            _validate(_forged(withheld, mutate))


def test_coherent_rehashed_alternative_label_consistency_not_historical_source_truth(tmp_path):
    _, args = _archive_set(tmp_path)
    report = _build(args)
    bad = _forged(
        report, lambda d: d["targets"][0]["outcome"]["label"].update(return_pct="-1e0", up=False)
    )
    # No hidden raw quote or exact cross-return relationship is inferred by
    # detached validation; explicit approval must independently replay S98.
    assert _validate(bad)["targets"][0]["outcome"]["label"]["up"] is False
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError):
        _approve(args, bad)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "kind",
    [
        "whitespace",
        "duplicate",
        "empty",
        "mutable",
        "over-cap",
        "exact-cap-corrupt",
        "wrong-pin",
        "wrong-owner",
    ],
)
def test_native_canonical_size_checksum_and_owner_refusal(tmp_path, kind):
    _, args = _archive_set(tmp_path)
    report = _build(args)
    body, pin, owner = report.payload, report.sha256, OWNER
    if kind == "whitespace":
        body += b"\n"
    elif kind == "duplicate":
        body = b'{"schema":"bogus",' + body[1:]
    elif kind == "empty":
        body = b""
    elif kind == "mutable":
        body = bytearray(body)
    elif kind == "over-cap":
        body = b"x" * (64 * 1024 + 1)
    elif kind == "exact-cap-corrupt":
        body = b"x" * (64 * 1024)
    elif kind == "wrong-pin":
        pin = "A" * 64
    else:
        owner = OTHER
    if kind not in ("wrong-pin", "wrong-owner"):
        pin = digest(body)
    with pytest.raises(ValueError):
        report_module.validate_weekly_logistic_friday_reconciliation_report(
            body, pin, owner_subject_ref=owner
        )


@pytest.mark.parametrize("approved", [False, None, 1, "yes"])
def test_literal_approval_required_before_source_rebuild_or_filesystem(
    tmp_path, monkeypatch, approved
):
    _, args = _archive_set(tmp_path)
    report = _build(args)
    before = _snapshot(tmp_path)

    def forbidden(*unused, **kw):
        pytest.fail("without explicit approval accessed replay/root")

    monkeypatch.setattr(
        registry, "build_approved_weekly_logistic_friday_reconciliation_report", forbidden
    )
    monkeypatch.setattr(registry, "_trusted_root", forbidden)
    with pytest.raises(ValueError):
        _approve(args, report, approved=approved)
    assert _snapshot(tmp_path) == before


def test_build_is_not_approval_same_report_id_independent_namespace_no_raw_mutation(tmp_path):
    _, args = _archive_set(tmp_path)
    before = _snapshot(tmp_path)
    report = _build(args)
    rid = args["issues"][0].report_id
    marker, asset = _report_paths(tmp_path, report, rid=rid)
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, report, args["issues"][0].approval_sha256, rid=rid)
    assert not marker.exists() and not asset.exists()
    pin = _approve(args, report, rid=rid)
    assert pin == digest(_marker(report, rid=rid))
    assert marker.read_bytes() == _marker(report, rid=rid) and asset.read_bytes() == report.payload
    assert _read(tmp_path, report, pin, rid=rid) == report
    assert len(tuple(tmp_path.iterdir())) == 8
    assert all(_snapshot(tmp_path)[k] == v for k, v in before.items())
    frozen = _snapshot(tmp_path)
    assert _approve(args, report, rid=rid) == pin
    assert _snapshot(tmp_path) == frozen


def test_raw_recompute_on_every_approval_even_identical_retry_existing_marker(
    tmp_path, monkeypatch
):
    _, args = _archive_set(tmp_path)
    report = _build(args)
    first = _approve(args, report)
    before = _snapshot(tmp_path)
    calls = []
    original = registry.build_approved_weekly_logistic_friday_reconciliation_report

    def rebuild(**kw):
        calls.append(kw)
        return original(**kw)

    monkeypatch.setattr(
        registry, "build_approved_weekly_logistic_friday_reconciliation_report", rebuild
    )
    assert _approve(args, report) == first
    assert len(calls) == 1 and calls[0]["issues"] == args["issues"]
    with pytest.raises(ValueError):
        _approve(args, report, issue_rows=TRAIN)
    assert len(calls) == 2 and _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "kind",
    ["owner", "wrong-cut", "wrong-issue", "wrong-raw", "wrong-score", "wrong-mode", "report-sha"],
)
def test_real_raw_approval_refuses_wrong_original_ref_context_or_digest(tmp_path, kind):
    _, args = _archive_set(tmp_path)
    report = _build(args)
    before = _snapshot(tmp_path)
    change = {
        "owner": {"owner_subject_ref": OTHER},
        "wrong-cut": {"issued_as_of": CUT + US},
        "wrong-issue": {
            "issues": (*args["issues"][:-1], replace(args["issues"][-1], approval_sha256="0" * 64))
        },
        "wrong-raw": {"issue_rows": TRAIN},
        "wrong-score": {"score_at": HOLD},
        "wrong-mode": {"mode": "EXECUTION_PRE_CLOSE"},
        "report-sha": {},
    }[kind]
    ref = replace(report, sha256="0" * 64) if kind == "report-sha" else report
    with pytest.raises((ValueError, OSError)):
        _approve(args, ref, **change)
    assert _snapshot(tmp_path) == before


def test_separately_approved_other_owner_report_not_reusable_same_raw_payload(tmp_path):
    _, a = _archive_set(tmp_path, prefix="first")
    _, b = _archive_set(tmp_path, owner=OTHER, prefix="second")
    first = _build(a)
    second = _build(b)
    assert first.sha256 != second.sha256
    p = _approve(a, first)
    q = _approve(b, second)
    assert p != q
    assert _read(tmp_path, first, p) == first
    assert _read(tmp_path, second, q, owner=OTHER) == second
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, first, p, owner=OTHER)
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, second, q)
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, first, q)
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, first, p, rid="different")


@pytest.mark.parametrize(
    "kind",
    [
        "marker-corrupt",
        "asset-corrupt",
        "asset-missing",
        "marker-oversized",
        "asset-oversized",
        "rehashed-marker",
    ],
)
def test_corrupt_report_and_marker_never_repair_or_fallback(tmp_path, kind):
    _, args = _archive_set(tmp_path)
    report = _build(args)
    pin = _approve(args, report)
    marker, asset = _report_paths(tmp_path, report)
    if kind == "marker-corrupt":
        marker.write_bytes(marker.read_bytes() + b"\n")
    elif kind == "asset-corrupt":
        asset.write_bytes(asset.read_bytes() + b"\n")
    elif kind == "asset-missing":
        asset.unlink()
    elif kind == "marker-oversized":
        marker.write_bytes(b"x" * 4097)
    elif kind == "asset-oversized":
        asset.write_bytes(b"x" * (64 * 1024 + 1))
    else:
        data = json.loads(marker.read_bytes())
        data["external_order_allowed"] = True
        forged = canonical(data)
        marker.write_bytes(forged)
        with pytest.raises(ValueError):
            _read(tmp_path, report, digest(forged))
    before = _snapshot(tmp_path)
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, report, pin)
    with pytest.raises((ValueError, OSError)):
        _approve(args, report)
    assert _snapshot(tmp_path) == before


def test_retained_report_read_no_original_archive_but_reapproval_cannot_skip_corrupt_source(
    tmp_path,
):
    sources, args = _archive_set(tmp_path)
    report = _build(args)
    pin = _approve(args, report)
    for ref in args["issues"]:
        for path in _paths(tmp_path, sources[ref.target][0], rid=ref.report_id):
            path.unlink()
    before = _snapshot(tmp_path)
    assert _read(tmp_path, report, pin) == report
    with pytest.raises((ValueError, OSError)):
        _approve(args, report)
    with pytest.raises((ValueError, OSError)):
        _build(args)
    assert _snapshot(tmp_path) == before


def test_atomic_marker_last_failure_old_report_safe_and_idempotent_actual_retry(
    tmp_path, monkeypatch
):
    _, args = _archive_set(tmp_path)
    first = _build(args, score_at=CUT)
    first_pin = _approve(args, first, rid="older", score_at=CUT)
    second = _build(args)
    marker, asset = _report_paths(tmp_path, second)
    real = registry._publish

    def fail(path, data):
        if path == marker:
            raise OSError("fixture before marker")
        return real(path, data)

    with monkeypatch.context() as m:
        m.setattr(registry, "_publish", fail)
        with pytest.raises(OSError):
            _approve(args, second)
    assert asset.read_bytes() == second.payload and not marker.exists()
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, second, digest(_marker(second)))
    assert _read(tmp_path, first, first_pin, rid="older") == first
    pin = _approve(args, second)
    assert _read(tmp_path, second, pin) == second
    assert not any(p.name.startswith(".friday-approval-") for p in tmp_path.iterdir())


def test_four_concurrent_identical_actual_approvals_same_pin_no_staging_files(tmp_path):
    _, args = _archive_set(tmp_path)
    report = _build(args)
    before = _snapshot(tmp_path)
    barrier = Barrier(4)

    def attempt():
        barrier.wait(timeout=20)
        return _approve(args, report)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(attempt) for _ in range(4)]
        pins = [f.result(timeout=30) for f in futures]
    assert pins == [digest(_marker(report))] * 4
    assert _read(tmp_path, report, pins[0]) == report
    assert len(tuple(tmp_path.iterdir())) == 8
    assert all(_snapshot(tmp_path)[k] == v for k, v in before.items())
    assert not any(p.name.startswith(".friday-approval-") for p in tmp_path.iterdir())


def test_racing_distinct_report_same_owner_id_only_one_actual_binding(tmp_path):
    _, args = _archive_set(tmp_path)
    early = _build(args, score_at=CUT)
    mature = _build(args)
    barrier = Barrier(2)

    def attempt(report, at):
        barrier.wait(timeout=20)
        try:
            return _approve(args, report, score_at=at)
        except (ValueError, OSError):
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt, early, CUT), pool.submit(attempt, mature, SCORE_AT)]
        pins = [f.result(timeout=30) for f in futures]
    assert pins.count(None) == 1
    winner, loser = (early, mature) if pins[0] is not None else (mature, early)
    pin = next(p for p in pins if p is not None)
    assert _read(tmp_path, winner, pin) == winner
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, loser, digest(_marker(loser)))
    assert len(tuple(tmp_path.glob(f"{ASSET_PREFIX}approved-*.json"))) == 1
    assert not any(p.name.startswith(".friday-approval-") for p in tmp_path.iterdir())


def test_cold_process_only_retained_report_and_pins_no_raw_source_or_estimator(tmp_path):
    sources, args = _archive_set(tmp_path, rows=(*REVERSE, replace(V_FIX, price=D(7244))))
    report = _build(args)
    pin = _approve(args, report)
    for ref in args["issues"]:
        for path in _paths(tmp_path, sources[ref.target][0], rid=ref.report_id):
            path.unlink()
    before = _snapshot(tmp_path)
    script = """
import json,sys
from pathlib import Path
from autoaxe.infrastructure.weekly_logistic_friday_reconciliation_report_registry import (
    read_approved_weekly_logistic_friday_reconciliation_report,
)
root,owner,rid,pin,approval=json.load(sys.stdin)
result=read_approved_weekly_logistic_friday_reconciliation_report(
    registry_root=Path(root),owner_subject_ref=owner,report_id=rid,
    report_sha256=pin,approval_sha256=approval)
sys.stdout.buffer.write(result.payload)
"""
    child = subprocess.run(
        [sys.executable, "-B", "-c", script],
        input=json.dumps([str(tmp_path), OWNER, REPORT_ID, report.sha256, pin]).encode(),
        capture_output=True,
        timeout=30,
    )
    assert (
        child.returncode == 0 and child.stdout == report.payload and _snapshot(tmp_path) == before
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_dst_forged_monday_clock_absolute_utc_and_cross_known_at_exact(tmp_path, reverse):
    ny = ZoneInfo("America/New_York")
    local0 = datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    local1 = local0.replace(fold=1)
    early, later = local0.astimezone(UTC), local1.astimezone(UTC)
    assert local0 == local1 and later - early == timedelta(hours=1)
    av, ing = (local1, local0) if reverse else (local0, local1)
    corrected = replace(
        OPEN, revision=2, price=D(160), ref="dst-open", available_at=av, ingested_at=ing
    )
    forged = replace(corrected)
    object.__setattr__(forged, "available_at", av)
    object.__setattr__(forged, "ingested_at", ing)
    object.__setattr__(forged, "event_at", corrected.event_at.astimezone(ny))
    end = _t("2026-12-04", "21:00")
    plan = DevelopmentPlan(_t("2026-12-11", "21:00"), (BaselineWindow(FIT, end),))
    _, args = _archive_set(tmp_path, plan=plan, anchors=(*ANCHORS, V))
    one = _build(args, score_at=local0, outcome_rows=(forged, CLOSE, OPEN))
    two = _build(args, score_at=local1, outcome_rows=(CLOSE, OPEN, forged))
    x = _validate(one)
    y = _validate(two)
    assert x["score_at"] == _time(early) and y["score_at"] == _time(later)
    assert x["targets"][1]["outcome"]["label"]["up"] is False
    assert y["targets"][1]["outcome"]["label"]["up"] is True
    assert (
        y["targets"][1]["outcome"]["label"]["known_at"]
        == y["targets"][2]["outcome"]["label"]["known_at"]
        == _time(later)
    )
    assert _build(args, score_at=later, outcome_rows=(OPEN, CLOSE, corrected)) == two


def test_hostile_decimal_context_and_utc_alias_leave_result_exact_and_registry_unchanged(tmp_path):
    _, args = _archive_set(tmp_path)
    report = _build(args)
    before = _snapshot(tmp_path)
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.rounding = ROUND_DOWN
        ctx.traps[Inexact] = ctx.traps[Rounded] = True
        ctx.flags[Rounded] = True
        old = (ctx.prec, ctx.rounding, dict(ctx.flags), dict(ctx.traps))
        assert (
            _build(
                args,
                issued_as_of=CUT.astimezone(OFFSET),
                score_at=SCORE_AT.astimezone(OFFSET),
                issue_rows=RAW[::-1],
                anchors=PINS[::-1],
                issues=args["issues"][::-1],
                outcome_rows=(CLOSE, OPEN),
            )
            == report
        )
        assert _validate(report) == json.loads(report.payload)
        assert old == (ctx.prec, ctx.rounding, dict(ctx.flags), dict(ctx.traps))
    assert _snapshot(tmp_path) == before


@pytest.fixture(scope="module")
def shared_slot_report(tmp_path_factory):
    root = tmp_path_factory.mktemp("s99-shared-slot-report")
    _, args = _archive_set(root)
    return _build(args)


_STATES = ("known", "arithmetic", "missing", "mismatch", "unissued")


def _wire_state(row, state):
    if state == "known":
        return
    if state == "unissued":
        # A structurally plausible withheld fit is neutral: it must never
        # provide evidence about a Monday slot needed by an issued sibling.
        row.update(
            status="ABSTAINED",
            reason="fit_abstained",
            fit_reason="single_training_class",
            n_train=4,
            up_count=0,
            feature_available=False,
            logistic_probability_exact=None,
            baseline_probability_exact=None,
            outcome={"status": "NOT_EVALUATED", "reason": "fit_abstained", "label": None},
        )
        return
    row["outcome"] = {
        "status": "UNRESOLVED",
        "reason": {
            "arithmetic": "target_unsupported_arithmetic",
            "missing": "target_unavailable_at_score",
            "mismatch": "target_basis_mismatch",
        }[state],
        "label": None,
    }


@pytest.mark.parametrize("close_state", _STATES)
@pytest.mark.parametrize("gap_state", _STATES)
@pytest.mark.parametrize("intra_state", _STATES)
def test_exhaustive_shared_open_close_slot_state_feasibility(
    shared_slot_report, close_state, gap_state, intra_state
):
    # Independent existence-of-pair oracle over hidden raw Monday evidence.
    # Missing dominates wrong basis; label arithmetic does not make the
    # exact event/price slot missing. Unissued target leaves slot unspecified.
    possibilities = {
        "known": ("good",),
        "arithmetic": ("good",),
        "missing": ("missing",),
        "mismatch": ("wrong_basis",),
        "unissued": ("good", "missing", "wrong_basis"),
    }
    inferred = set()
    for op in possibilities[gap_state]:
        for cl in possibilities[close_state]:
            if "missing" in (op, cl):
                inferred.add("missing")
            elif "wrong_basis" in (op, cl):
                inferred.add("wrong_basis")
            else:
                inferred.add("good")
    permitted = intra_state == "unissued" or bool(inferred.intersection(possibilities[intra_state]))

    def mutate(data):
        for row, state in zip(data["targets"], (close_state, gap_state, intra_state), strict=True):
            _wire_state(row, state)

    forged = _forged(shared_slot_report, mutate)
    if permitted:
        assert _validate(forged) == json.loads(forged.payload)
    else:
        with pytest.raises(ValueError):
            _validate(forged)


@pytest.mark.parametrize("known_endpoint", ["MONDAY_CLOSE", "MONDAY_GAP"])
def test_partial_known_cross_target_clock_lower_bound_without_assuming_hidden_other_slot(
    tmp_path, known_endpoint
):
    if known_endpoint == "MONDAY_CLOSE":
        train = _raw((90, 90, 110, 110), (120, 120, 140, 140), (80, 130, 100, 150))
        rows = (OPEN, replace(CLOSE, available_at=CLOSE.event_at + US))
        position = 0
        withheld = 1
    else:
        train = _raw((90, 90, 110, 110), (80, 100, 100, 120), (95, 95, 115, 115))
        rows = (replace(OPEN, ingested_at=CLOSE.event_at + US), CLOSE)
        position = 1
        withheld = 0
    _, args = _archive_set(tmp_path, rows=(*train, V_FIX))
    at = CLOSE.event_at + 2 * US
    report = _build(args, score_at=at, outcome_rows=rows)
    raw = _assert_actual(report, actual(args, score_at=at, outcome_rows=rows), args)
    assert raw["targets"][position]["outcome"]["status"] == "KNOWN"
    assert raw["targets"][withheld]["outcome"]["status"] == "NOT_EVALUATED"
    assert raw["targets"][2]["outcome"]["status"] == "KNOWN"
    assert raw["targets"][position]["outcome"]["label"]["known_at"] == _time(CLOSE.event_at + US)
    assert raw["targets"][2]["outcome"]["label"]["known_at"] == _time(CLOSE.event_at + US)

    def at_clock(data, stamp):
        data["targets"][2]["outcome"]["label"]["known_at"] = _time(stamp)

    too_early = _forged(report, lambda data: at_clock(data, CLOSE.event_at))
    with pytest.raises(ValueError):
        _validate(too_early)
    # The unissued endpoint's maturity could legitimately be later than the
    # sole known endpoint, so no false equality constraint with only one known.
    plausible = _forged(report, lambda data: at_clock(data, at))
    assert _validate(plausible)["targets"][2]["outcome"]["label"]["known_at"] == _time(at)
    with pytest.raises(ValueError):
        _approve(args, plausible, score_at=at, outcome_rows=rows)

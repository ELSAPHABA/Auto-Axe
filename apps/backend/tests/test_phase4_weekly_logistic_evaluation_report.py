"""S95: canonical report from actual S94, separately explicitly approved.

Detached report consistency is not historical raw source authenticity.
"""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC
from decimal import ROUND_DOWN, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from threading import Barrier

import pytest
from test_phase4_approved_weekly_logistic_evaluation import _archive, _run, _snapshot
from test_phase4_weekly_correlation import ANCHORS, FIT, HOLD, US, _fix, _pairs, _t
from test_phase4_weekly_logistic_comparison import (
    CLOSE,
    CLOSE2,
    FEATURE2,
    OPEN,
    OPEN2,
    SCORE_AT,
    VAL2,
    _oracle_metrics,
)
from test_phase4_weekly_logistic_inputs import PINS, TRAIN, V_FIX, V
from test_phase4_weekly_logistic_issue import INDEPENDENT, LONG_PLAN, REVERSE
from test_phase4_weekly_logistic_issue_registry import (
    CUT,
    MODE,
    OFFSET,
    OTHER,
    OWNER,
    RAW,
    RID,
    _paths,
    canonical,
    digest,
)

from autoaxe.application import approved_weekly_logistic_evaluation_report as report_module
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.infrastructure import weekly_logistic_evaluation_report_registry as registry

D, F = Decimal, Fraction
REPORT_ID = "evaluation-01"
COUNTS = (
    "validation_count",
    "not_yet_issued_count",
    "feature_dropped_count",
    "baseline_abstained_count",
    "logistic_abstained_count",
    "paired_count",
    "unresolved_count",
    "scored_count",
)
FIELDS = (
    "schema scope mode external_order_allowed model_version owner_sha256 "
    "issue_report_id issue_sha256 issue_approval_sha256 series_id target window "
    "holdout_start issued_as_of score_at n_train up_count fit_reason baseline_reason "
    "baseline_probability_exact counts baseline logistic rows"
)
ROW_FIELDS = "friday cutoff status reason baseline_probability_exact logistic_probability_exact up"
METRIC_FIELDS = "brier_exact accuracy_exact brier accuracy log_loss"


def _time(value):
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _pair(value):
    return None if value is None else [str(value.numerator), str(value.denominator)]


def _number(value):
    if value is None:
        return None
    if value == 0:
        return "0"
    sign, digits, exponent = value.as_tuple()
    coefficient = "".join(map(str, digits))
    trimmed = coefficient.rstrip("0")
    return ("-" if sign else "") + trimmed + "e" + str(exponent + len(coefficient) - len(trimmed))


def _metric_wire(metric):
    return {
        "brier_exact": _pair(metric.brier_exact),
        "accuracy_exact": _pair(metric.accuracy_exact),
        "brier": _number(metric.brier),
        "accuracy": _number(metric.accuracy),
        "log_loss": _number(metric.log_loss),
    }


def _metric_oracle(samples):
    brier, accuracy, brier_display, accuracy_display, log = _oracle_metrics(samples)
    return {
        "brier_exact": _pair(brier),
        "accuracy_exact": _pair(accuracy),
        "brier": _number(brier_display),
        "accuracy": _number(accuracy_display),
        "log_loss": _number(log),
    }


def _args(root, **archive_changes):
    issue, pin, source = _archive(root, **archive_changes)
    args = source.copy()
    args["issue_report_id"] = args.pop("report_id")
    args["issue_sha256"] = args.pop("trusted_sha256")
    args["issue_approval_sha256"] = args.pop("approval_sha256")
    return issue, pin, source, args


def _build(args, **changes):
    return report_module.build_approved_weekly_logistic_evaluation_report(**(args | changes))


def _approve(args, report, *, rid=REPORT_ID, approved=True, **changes):
    return registry.approve_weekly_logistic_evaluation_report(
        report_id=rid, report_sha256=report.sha256, approved=approved, **(args | changes)
    )


def _read(root, report, pin, *, owner=OWNER, rid=REPORT_ID):
    return registry.read_approved_weekly_logistic_evaluation_report(
        registry_root=root,
        owner_subject_ref=owner,
        report_id=rid,
        report_sha256=report.sha256,
        approval_sha256=pin,
    )


def _report_paths(root, report, *, owner=OWNER, rid=REPORT_ID):
    owner_hash = digest(owner.encode("ascii"))
    return (
        root / f"weekly-logistic-evaluation-report-approved-{owner_hash}-{rid}.json",
        root / f"weekly-logistic-evaluation-report-{report.sha256}.json",
    )


def _marker(report, *, owner=OWNER, rid=REPORT_ID):
    return canonical(
        {
            "schema": "weekly-logistic-evaluation-report-approval-v1",
            "scope": "synthetic-development",
            "mode": MODE,
            "external_order_allowed": False,
            "owner_sha256": digest(owner.encode("ascii")),
            "report_id": rid,
            "report_sha256": report.sha256,
            "report_bytes": len(report.payload),
        }
    )


def _validate(report, *, owner=OWNER):
    return report_module.validate_weekly_logistic_evaluation_report(
        report.payload, report.sha256, owner_subject_ref=owner
    )


def _assert_actual(report, actual, args):
    """Independent wire equality to actual S94 and high precision metric oracle."""
    assert type(report.payload) is bytes and report.sha256 == digest(report.payload)
    decoded = json.loads(report.payload)
    assert report.payload == canonical(decoded)
    assert set(decoded) == set(FIELDS.split())
    score = actual.score
    assert decoded == {
        "schema": "weekly-logistic-evaluation-report-v1",
        "scope": "synthetic-development",
        "mode": MODE,
        "external_order_allowed": False,
        "model_version": score.fit.model_version,
        "owner_sha256": digest(args["owner_subject_ref"].encode("ascii")),
        "issue_report_id": args["issue_report_id"],
        "issue_sha256": actual.issue_sha256,
        "issue_approval_sha256": actual.approval_sha256,
        "series_id": score.series_id,
        "target": score.target,
        "window": {
            "fit_at": _time(score.window.fit_at),
            "validation_end": _time(score.window.validation_end),
        },
        "holdout_start": _time(score.holdout_start),
        "issued_as_of": _time(actual.issued_as_of),
        "score_at": _time(score.score_at),
        "n_train": score.n_train,
        "up_count": score.up_count,
        "fit_reason": score.fit.reason,
        "baseline_reason": score.baseline_reason,
        "baseline_probability_exact": _pair(score.baseline_probability_exact),
        "counts": {k: getattr(score, k) for k in COUNTS},
        "baseline": _metric_wire(score.baseline),
        "logistic": _metric_wire(score.logistic),
        "rows": [
            {
                "friday": row.anchor.friday.isoformat(),
                "cutoff": _time(row.anchor.cutoff),
                "status": row.status,
                "reason": row.reason,
                "baseline_probability_exact": _pair(row.baseline_probability_exact)
                if row.status in ("UNRESOLVED", "SCORED")
                else None,
                "logistic_probability_exact": _pair(row.logistic_probability_exact)
                if row.status in ("UNRESOLVED", "SCORED")
                else None,
                "up": row.label.up if row.status == "SCORED" else None,
            }
            for row in score.rows
        ],
    }
    rows = [row for row in score.rows if row.status == "SCORED"]
    for model in ("baseline", "logistic"):
        assert decoded[model] == _metric_oracle(
            [(getattr(row, model + "_probability_exact"), row.label.up) for row in rows]
        )
    assert _validate(report, owner=args["owner_subject_ref"]) == decoded
    return decoded


@pytest.mark.parametrize("target", ["MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"])
def test_actual_s94_report_exact_pins_compact_fields_and_no_raw_model_data(tmp_path, target):
    issue, issue_pin, source, args = _args(tmp_path, target=target)
    before = _snapshot(tmp_path)
    report = _build(args)
    data = _assert_actual(report, _run(source), args)
    assert data["issue_sha256"] == issue.sha256
    assert data["issue_approval_sha256"] == issue_pin
    assert data["counts"]["scored_count"] == 1
    assert set(data["rows"][0]) == set(ROW_FIELDS.split())
    assert set(data["logistic"]) == set(METRIC_FIELDS.split())
    for forbidden in (
        V_FIX.ref,
        OPEN.ref,
        CLOSE.ref,
        TRAIN[0].ref,
        OWNER,
        "intercept_hex",
        "coefficient_hex",
        "price",
        "training",
        "target_fixes",
        "preprocessing",
        "return_pct",
        "feature_ref",
    ):
        assert forbidden.encode() not in report.payload
    assert _build(args) == report
    assert _snapshot(tmp_path) == before


def test_two_approved_rows_exact_matched_metrics_unequal_probabilities(tmp_path):
    _, _, source, args = _args(
        tmp_path,
        plan=LONG_PLAN,
        anchors=(*ANCHORS, V, VAL2),
        issue_rows=(*RAW, FEATURE2),
        cut=VAL2.cutoff,
    )
    changes = dict(score_at=CLOSE2.event_at, outcome_rows=(OPEN, CLOSE, OPEN2, CLOSE2))
    report = _build(args, **changes)
    data = _assert_actual(report, _run(source, **changes), args)
    assert data["counts"]["paired_count"] == data["counts"]["scored_count"] == 2
    assert (
        data["rows"][0]["logistic_probability_exact"]
        != data["rows"][1]["logistic_probability_exact"]
    )
    assert [row["up"] for row in data["rows"]] == [True, False]
    assert (
        _build(
            args,
            **(
                changes
                | {
                    "outcome_rows": changes["outcome_rows"][::-1],
                    "issue_rows": args["issue_rows"][::-1],
                    "anchors": args["anchors"][::-1],
                }
            ),
        )
        == report
    )


def test_no_later_friday_issue_or_new_denominator_after_issue_cut(tmp_path):
    _, _, source, args = _args(
        tmp_path, plan=LONG_PLAN, anchors=(*ANCHORS, V, VAL2), issue_rows=(*RAW, FEATURE2)
    )
    changes = dict(score_at=CLOSE2.event_at, outcome_rows=(OPEN, CLOSE, OPEN2, CLOSE2))
    report = _build(args, **changes)
    wire = _assert_actual(report, _run(source, **changes), args)
    assert wire["counts"]["validation_count"] == 1
    assert wire["counts"]["not_yet_issued_count"] == 0
    assert VAL2.friday.isoformat().encode() not in report.payload
    assert (
        _build(
            args,
            **(
                changes
                | {
                    "issue_rows": (
                        *args["issue_rows"],
                        replace(FEATURE2, ref="future", price=D(999)),
                    ),
                    "outcome_rows": (
                        *changes["outcome_rows"],
                        replace(CLOSE2, ref="future-conflict"),
                    ),
                }
            ),
        )
        == report
    )


@pytest.mark.parametrize("up", [False, True])
def test_minsub_exact_brier_and_logloss_preserved_and_no_decimal128_limit(tmp_path, up):
    raw = (*REVERSE, replace(V_FIX, price=D(7244)))
    _, _, source, args = _args(tmp_path, issue_rows=raw)
    close = replace(CLOSE, price=D(121 if up else 120))
    report = _build(args, outcome_rows=(OPEN, close))
    data = _assert_actual(report, _run(source, outcome_rows=(OPEN, close)), args)
    prob = F(1, 2**1074)
    assert data["rows"][0]["logistic_probability_exact"] == _pair(prob)
    assert data["logistic"]["brier_exact"] == _pair((prob - int(up)) ** 2)
    assert D(data["logistic"]["log_loss"]) > 0
    if not up:
        assert D(data["logistic"]["brier"]).adjusted() == -647
        assert D(data["logistic"]["log_loss"]).adjusted() == -324
    pin = _approve(args, report, outcome_rows=(OPEN, close))
    assert _read(tmp_path, report, pin) == report


@pytest.mark.parametrize("up", [False, True])
def test_exact_half_strict_nonup_accuracy_and_known_flat(tmp_path, up):
    _, _, source, args = _args(tmp_path, issue_rows=(*INDEPENDENT, V_FIX))
    outcomes = (OPEN, replace(CLOSE, price=D(121 if up else 120)))
    data = _assert_actual(
        _build(args, outcome_rows=outcomes), _run(source, outcome_rows=outcomes), args
    )
    assert data["rows"][0]["up"] is up
    assert (
        data["baseline"]["accuracy_exact"]
        == data["logistic"]["accuracy_exact"]
        == _pair(F(int(not up)))
    )


@pytest.mark.parametrize(
    "kind",
    [
        "empty",
        "no-train",
        "single-class",
        "constant",
        "missing",
        "projection",
        "saturation",
        "unresolved",
    ],
)
def test_empty_unresolved_withheld_and_feature_dropped_have_null_metrics_never_fake_zero(
    tmp_path, kind
):
    anchors = ANCHORS if kind == "empty" else PINS
    raw = {
        "empty": TRAIN,
        "no-train": (),
        "single-class": (*_pairs((90, 90, 110, 110), (1, 1, 1, 1)), V_FIX),
        "constant": (*_pairs((100, 100, 100, 100), (0, 1, 0, 1)), V_FIX),
        "missing": TRAIN,
        "projection": (*TRAIN, replace(V_FIX, price=D("1e400"))),
        "saturation": (*REVERSE, replace(V_FIX, price=D(100000))),
        "unresolved": RAW,
    }[kind]
    _, _, source, args = _args(tmp_path, anchors=anchors, issue_rows=raw)
    report = _build(args, outcome_rows=())
    data = _assert_actual(report, _run(source, outcome_rows=()), args)
    assert data["counts"]["scored_count"] == 0
    assert all(v is None for model in ("baseline", "logistic") for v in data[model].values())
    if kind == "empty":
        assert data["rows"] == []
    else:
        row = data["rows"][0]
        assert row["up"] is None
        assert (
            row["reason"]
            == {
                "no-train": "fit_abstained",
                "single-class": "fit_abstained",
                "constant": "fit_abstained",
                "missing": "feature_unavailable",
                "projection": "unsupported_projection",
                "saturation": "probability_saturated",
                "unresolved": "target_unavailable_at_score",
            }[kind]
        )
        if kind == "unresolved":
            assert row["status"] == "UNRESOLVED"
            assert row["baseline_probability_exact"] and row["logistic_probability_exact"]
        else:
            assert row["baseline_probability_exact"] is row["logistic_probability_exact"] is None
    pin = _approve(args, report, outcome_rows=())
    assert _read(tmp_path, report, pin) == report


def test_mixed_archived_status_partitions_and_only_scored_support_contributes(tmp_path):
    dates = ("2026-03-27", "2026-04-03", "2026-04-10", "2026-04-17", "2026-04-24")
    anchors = tuple(WeeklyAnchor(_t(day, "20:00").date(), _t(day, "20:00")) for day in dates)
    prices = tuple(
        _fix(a.cutoff, v, f"varied-{i}")
        for i, (a, v) in enumerate(zip(anchors, (150, 160, "1e400", 80, 100), strict=True))
    )
    _, _, source, args = _args(
        tmp_path,
        plan=LONG_PLAN,
        anchors=(*ANCHORS, *anchors),
        issue_rows=(*TRAIN, *prices),
        cut=anchors[3].cutoff,
    )
    changes = dict(score_at=_t("2026-04-20", "20:00"))
    data = _assert_actual(_build(args, **changes), _run(source, **changes), args)
    assert [row["status"] for row in data["rows"]] == [
        "SCORED",
        "FEATURE_DROPPED",
        "ABSTAINED",
        "UNRESOLVED",
    ]
    assert tuple(data["counts"][k] for k in COUNTS) == (4, 0, 1, 0, 1, 2, 1, 1)


def test_report_score_at_issue_allowed_later_revision_changes_outcome_report_but_old_remains(
    tmp_path,
):
    _, _, source, args = _args(tmp_path)
    early = _build(args, score_at=CUT)
    a = _assert_actual(early, _run(source, score_at=CUT), args)
    assert a["rows"][0]["status"] == "UNRESOLVED"
    first = _approve(args, early, score_at=CUT, rid="early-report")
    mature = _build(args, score_at=CLOSE.event_at)
    m = _assert_actual(mature, _run(source, score_at=CLOSE.event_at), args)
    latest = replace(
        CLOSE, revision=2, price=D(90), ingested_at=CLOSE.event_at + US, ref="new-outcome"
    )
    changed = _build(args, score_at=CLOSE.event_at + US, outcome_rows=(OPEN, CLOSE, latest))
    c = _assert_actual(
        changed,
        _run(source, score_at=CLOSE.event_at + US, outcome_rows=(OPEN, CLOSE, latest)),
        args,
    )
    assert len({early.sha256, mature.sha256, changed.sha256}) == 3
    assert m["rows"][0]["up"] and not c["rows"][0]["up"]
    assert (
        a["rows"][0]["logistic_probability_exact"]
        == m["rows"][0]["logistic_probability_exact"]
        == c["rows"][0]["logistic_probability_exact"]
    )
    assert _read(tmp_path, early, first, rid="early-report") == early
    with pytest.raises(ValueError):
        _approve(
            args,
            changed,
            score_at=CLOSE.event_at + US,
            outcome_rows=(OPEN, CLOSE, latest),
            rid="early-report",
        )
    assert _read(tmp_path, early, first, rid="early-report") == early


@pytest.mark.parametrize("score_at", [CUT - US, FIT, HOLD, HOLD + US, CUT.replace(tzinfo=None)])
def test_unapproved_historical_score_cut_never_rounds_or_crosses_holdout(tmp_path, score_at):
    _, _, _, args = _args(tmp_path)
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError):
        _build(args, score_at=score_at)
    assert _snapshot(tmp_path) == before


def test_same_exact_s93_issue_id_in_separate_report_namespace_and_explicit_pin(tmp_path):
    issue, issue_pin, _, args = _args(tmp_path)
    before = _snapshot(tmp_path)
    report = _build(args)
    marker, asset = _report_paths(tmp_path, report, rid=RID)
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, report, issue_pin, rid=RID)
    assert _snapshot(tmp_path) == before and not marker.exists() and not asset.exists()
    approval = _approve(args, report, rid=RID)
    assert approval == digest(_marker(report, rid=RID))
    assert marker.read_bytes() == _marker(report, rid=RID)
    assert asset.read_bytes() == report.payload
    assert _read(tmp_path, report, approval, rid=RID) == report
    assert all(_snapshot(tmp_path)[k] == v for k, v in before.items())
    assert len(set(tmp_path.iterdir())) == 4
    frozen = _snapshot(tmp_path)
    assert _approve(args, report, rid=RID) == approval
    assert _snapshot(tmp_path) == frozen
    assert _paths(tmp_path, issue)[0].read_bytes() == before[_paths(tmp_path, issue)[0].name][0]


@pytest.mark.parametrize("approved", [False, None, 1, "yes"])
def test_explicit_report_approval_identity_true_before_recompute_or_filesystem(
    tmp_path, monkeypatch, approved
):
    _, _, _, args = _args(tmp_path)
    report = _build(args)
    before = _snapshot(tmp_path)

    def forbidden(*unused, **kw):
        pytest.fail("unapproved reporting touched raw replay or filesystem")

    monkeypatch.setattr(registry, "build_approved_weekly_logistic_evaluation_report", forbidden)
    monkeypatch.setattr(registry, "_trusted_root", forbidden)
    with pytest.raises(ValueError):
        _approve(args, report, approved=approved)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "change",
    [
        {"issue_sha256": "0" * 64},
        {"issue_approval_sha256": "0" * 64},
        {"issue_report_id": "different-issue"},
        {"owner_subject_ref": OTHER},
        {"issued_as_of": CUT + US},
        {"mode": "EXECUTION_PRE_CLOSE"},
        {"target": "MONDAY_GAP"},
        {"issue_rows": TRAIN},
    ],
)
def test_actual_replay_refuses_wrong_issue_binding_no_report_write(tmp_path, change):
    _, _, _, args = _args(tmp_path)
    report = _build(args)
    before = _snapshot(tmp_path)
    with pytest.raises((ValueError, OSError)):
        _approve(args, report, **change)
    assert _snapshot(tmp_path) == before


def _forged(report, mutate):
    data = json.loads(report.payload)
    mutate(data)
    payload = canonical(data)
    return replace(report, payload=payload, sha256=digest(payload))


@pytest.mark.parametrize(
    "mutation",
    [
        "scope",
        "mode",
        "external-flag",
        "schema",
        "unknown-field",
        "owner",
        "target",
        "model",
        "series",
        "issue-id",
        "issue-pin",
        "issue-approval",
        "score-before-issue",
        "holdout",
        "noncanonical-time",
        "bad-window",
        "row-date",
        "row-cutoff",
        "row-status",
        "row-reason",
        "row-up-type",
        "row-no-label",
        "row-unpaired-p",
        "row-logistic-p-zero",
        "row-logistic-p-one",
        "row-logistic-p-nondyad",
        "row-logistic-p-unrepresentable",
        "bad-frac-shape",
        "frac-noncanonical",
        "frac-denom-zero",
        "frac-leading-zero",
        "bad-count",
        "bool-count",
        "false-future-count",
        "train-count",
        "up-count",
        "fit-reason",
        "baseline-reason",
        "prevalence",
        "metric-exact",
        "metric-display",
        "metric-decimal-spelling",
        "metric-logloss",
        "metric-null",
    ],
)
def test_rehashed_structural_or_arithmetic_tamper_rejected_detached_and_real_approval(
    tmp_path, mutation
):
    _, _, _, args = _args(tmp_path)
    report = _build(args)
    before = _snapshot(tmp_path)

    def mutate(data):
        row = data["rows"][0]
        actions = {
            "scope": (data, "scope", "production"),
            "mode": (data, "mode", "EXECUTION_PRE_CLOSE"),
            "external-flag": (data, "external_order_allowed", True),
            "schema": (data, "schema", "v2"),
            "unknown-field": (data, "raw_feature", "private-id"),
            "owner": (data, "owner_sha256", digest(OTHER.encode())),
            "target": (data, "target", "INVALID"),
            "model": (data, "model_version", "different"),
            "series": (data, "series_id", ""),
            "issue-id": (data, "issue_report_id", "../untrusted"),
            "issue-pin": (data, "issue_sha256", "X" * 64),
            "issue-approval": (data, "issue_approval_sha256", "0" * 63),
            "score-before-issue": (data, "score_at", _time(FIT)),
            "holdout": (data, "score_at", _time(HOLD)),
            "noncanonical-time": (data, "score_at", SCORE_AT.isoformat()),
            "bad-window": (data["window"], "fit_at", data["window"]["validation_end"]),
            "row-date": (row, "friday", "2026-03-28"),
            "row-cutoff": (row, "cutoff", _time(VAL2.cutoff)),
            "row-status": (row, "status", "NOT_YET_ISSUED"),
            "row-reason": (row, "reason", "target_unavailable_at_score"),
            "row-up-type": (row, "up", 1),
            "row-no-label": (row, "up", None),
            "row-unpaired-p": (row, "baseline_probability_exact", None),
            "row-logistic-p-zero": (row, "logistic_probability_exact", ["0", "1"]),
            "row-logistic-p-one": (row, "logistic_probability_exact", ["1", "1"]),
            "row-logistic-p-nondyad": (row, "logistic_probability_exact", ["1", "3"]),
            "row-logistic-p-unrepresentable": (
                row,
                "logistic_probability_exact",
                ["1", str(2**1075)],
            ),
            "bad-frac-shape": (row, "logistic_probability_exact", ["1"]),
            "frac-noncanonical": (row, "baseline_probability_exact", ["2", "4"]),
            "frac-denom-zero": (row, "logistic_probability_exact", ["1", "0"]),
            "frac-leading-zero": (row, "baseline_probability_exact", ["01", "2"]),
            "bad-count": (data["counts"], "paired_count", 2),
            "bool-count": (data["counts"], "scored_count", True),
            "false-future-count": (data["counts"], "not_yet_issued_count", 1),
            "train-count": (data, "n_train", 0),
            "up-count": (data, "up_count", data["n_train"] + 1),
            "fit-reason": (data, "fit_reason", "single_training_class"),
            "baseline-reason": (data, "baseline_reason", "single_training_class"),
            "prevalence": (data, "baseline_probability_exact", ["1", "4"]),
            "metric-exact": (data["logistic"], "brier_exact", ["0", "1"]),
            "metric-display": (data["logistic"], "brier", "0"),
            "metric-decimal-spelling": (data["baseline"], "brier", "0.25"),
            "metric-logloss": (data["logistic"], "log_loss", "0"),
            "metric-null": (data["logistic"], "accuracy_exact", None),
        }
        obj, key, value = actions[mutation]
        obj[key] = value

    fake = _forged(report, mutate)
    assert fake.sha256 != report.sha256
    with pytest.raises(ValueError):
        _validate(fake)
    with pytest.raises(ValueError):
        _approve(args, fake)
    assert _snapshot(tmp_path) == before


def test_coherent_rehashed_fabrication_cannot_replace_true_raw_s94_result(tmp_path):
    _, _, _, args = _args(tmp_path)
    report = _build(args)

    def flip(data):
        row = data["rows"][0]
        row["up"] = not row["up"]
        for model in ("baseline", "logistic"):
            n, d = row[model + "_probability_exact"]
            data[model] = _metric_oracle([(F(int(n), int(d)), row["up"])])

    fake = _forged(report, flip)
    assert fake.sha256 != report.sha256
    # Detached verifier checks arithmetic, not original historical provenance.
    assert _validate(fake)["rows"][0]["up"] != _validate(report)["rows"][0]["up"]
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError):
        _approve(args, fake)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "kind", ["whitespace", "duplicate", "empty", "mutable", "over-cap", "bad-pin", "wrong-owner"]
)
def test_exact_native_canonical_payload_and_pin_refusals(tmp_path, kind):
    _, _, _, args = _args(tmp_path)
    report = _build(args)
    body = report.payload
    owner = OWNER
    pin = report.sha256
    if kind == "whitespace":
        body += b"\n"
    elif kind == "duplicate":
        body = b'{"schema":"bogus",' + body[1:]
    elif kind == "empty":
        body = b""
    elif kind == "mutable":
        body = bytearray(body)
    elif kind == "over-cap":
        body = b"x" * (4 * 1024 * 1024 + 1)
    elif kind == "bad-pin":
        pin = "A" * 64
    else:
        owner = OTHER
    if kind not in ("bad-pin", "wrong-owner"):
        pin = digest(body)
    with pytest.raises(ValueError):
        report_module.validate_weekly_logistic_evaluation_report(body, pin, owner_subject_ref=owner)


def test_distinct_approval_wrong_owner_id_report_pin_and_issue_pin_rejected(tmp_path):
    _, issue_pin, _, args = _args(tmp_path)
    report = _build(args)
    pin = _approve(args, report)
    before = _snapshot(tmp_path)
    for wrong in ({"owner": OTHER}, {"rid": "different-report"}):
        with pytest.raises((ValueError, OSError)):
            _read(tmp_path, report, pin, **wrong)
    for wrong_pin in (issue_pin, "0" * 64, "A" * 64):
        with pytest.raises((ValueError, OSError)):
            _read(tmp_path, report, wrong_pin)
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, replace(report, sha256="0" * 64), pin)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "kind",
    [
        "marker-corrupt",
        "asset-corrupt",
        "asset-missing",
        "marker-over-cap",
        "asset-over-cap",
        "marker-rehashed",
    ],
)
def test_corrupt_retained_report_or_marker_never_repairs_on_read_or_explicit_retry(tmp_path, kind):
    _, _, _, args = _args(tmp_path)
    report = _build(args)
    pin = _approve(args, report)
    marker, asset = _report_paths(tmp_path, report)
    if kind == "marker-corrupt":
        marker.write_bytes(marker.read_bytes() + b"\n")
    elif kind == "asset-corrupt":
        asset.write_bytes(asset.read_bytes() + b"\n")
    elif kind == "asset-missing":
        asset.unlink()
    elif kind == "marker-over-cap":
        marker.write_bytes(b"x" * 4097)
    elif kind == "asset-over-cap":
        asset.write_bytes(b"x" * (4 * 1024 * 1024 + 1))
    else:
        altered = json.loads(marker.read_bytes())
        altered["owner_sha256"] = digest(OTHER.encode())
        forged = canonical(altered)
        marker.write_bytes(forged)
        with pytest.raises(ValueError):
            _read(tmp_path, report, digest(forged))
    before = _snapshot(tmp_path)
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, report, pin)
    with pytest.raises((ValueError, OSError)):
        _approve(args, report)
    assert _snapshot(tmp_path) == before


def test_prior_report_detached_read_without_original_archive_but_retry_requires_source(
    tmp_path,
):
    issue, _, _, args = _args(tmp_path)
    report = _build(args)
    pin = _approve(args, report)
    for path in _paths(tmp_path, issue):
        path.unlink()
    before = _snapshot(tmp_path)
    assert _read(tmp_path, report, pin) == report
    with pytest.raises((ValueError, OSError)):
        _approve(args, report)
    with pytest.raises((ValueError, OSError)):
        _build(args)
    assert _snapshot(tmp_path) == before


def test_same_report_retry_and_marker_last_fault_keep_prior_binding(tmp_path, monkeypatch):
    _, _, _, args = _args(tmp_path)
    first = _build(args, score_at=CUT)
    first_pin = _approve(args, first, score_at=CUT, rid="old-report")
    second = _build(args)
    marker, asset = _report_paths(tmp_path, second)
    real = registry._publish

    def fault(path, data):
        if path == marker:
            raise OSError("fixture interrupted before report marker")
        return real(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(registry, "_publish", fault)
        with pytest.raises(OSError):
            _approve(args, second)
    assert asset.read_bytes() == second.payload and not marker.exists()
    assert _read(tmp_path, first, first_pin, rid="old-report") == first
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, second, digest(_marker(second)))
    p = _approve(args, second)
    assert _read(tmp_path, second, p) == second
    assert no_temp_files(tmp_path)


def no_temp_files(root):
    return not any(path.name.startswith(".friday-approval-") for path in root.iterdir())


def test_four_identical_actual_publishers_same_report_marker_immutable(tmp_path):
    _, _, _, args = _args(tmp_path)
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
    assert all(_snapshot(tmp_path)[k] == v for k, v in before.items())
    assert len(tuple(tmp_path.iterdir())) == 4 and no_temp_files(tmp_path)
    assert _read(tmp_path, report, pins[0]) == report


def test_concurrent_incompatible_approval_same_owner_id_only_one_real_report(tmp_path):
    _, _, _, args = _args(tmp_path)
    first = _build(args, score_at=CUT)
    second = _build(args)
    barrier = Barrier(2)

    def attempt(report, score_at):
        barrier.wait(timeout=20)
        try:
            return _approve(args, report, score_at=score_at)
        except (ValueError, OSError):
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = [pool.submit(attempt, first, CUT), pool.submit(attempt, second, SCORE_AT)]
        pins = [f.result(timeout=30) for f in outcomes]
    assert pins.count(None) == 1
    winning, losing = (first, second) if pins[0] is not None else (second, first)
    pin = next(p for p in pins if p is not None)
    assert _read(tmp_path, winning, pin) == winning
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, losing, digest(_marker(losing)))
    assert len(tuple(tmp_path.glob("weekly-logistic-evaluation-report-approved-*.json"))) == 1
    assert no_temp_files(tmp_path)


def test_cold_process_read_with_no_issue_files_or_raw_fitter(tmp_path):
    issue, _, _, args = _args(tmp_path, issue_rows=(*REVERSE, replace(V_FIX, price=D(7244))))
    report = _build(args)
    pin = _approve(args, report)
    for path in _paths(tmp_path, issue):
        path.unlink()
    before = _snapshot(tmp_path)
    script = """
import json,sys
from pathlib import Path
from autoaxe.infrastructure.weekly_logistic_evaluation_report_registry import (
    read_approved_weekly_logistic_evaluation_report,
)
root,owner,rid,pin,approval=json.load(sys.stdin)
report=read_approved_weekly_logistic_evaluation_report(
    registry_root=Path(root),owner_subject_ref=owner,report_id=rid,
    report_sha256=pin,approval_sha256=approval)
sys.stdout.buffer.write(report.payload)
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script],
        input=json.dumps([str(tmp_path), OWNER, REPORT_ID, report.sha256, pin]).encode(),
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0 and result.stdout == report.payload
    assert _snapshot(tmp_path) == before


def test_reorder_time_alias_and_hostile_context_exact_canonical_identity(tmp_path):
    _, _, _, args = _args(tmp_path)
    report = _build(args)
    before = _snapshot(tmp_path)
    changes = {
        "issued_as_of": CUT.astimezone(OFFSET),
        "score_at": SCORE_AT.astimezone(OFFSET),
        "issue_rows": RAW[::-1],
        "anchors": tuple(replace(a, cutoff=a.cutoff.astimezone(OFFSET)) for a in PINS[::-1]),
        "outcome_rows": (CLOSE, OPEN),
    }
    with localcontext() as context:
        context.prec = 3
        context.rounding = ROUND_DOWN
        context.traps[Inexact] = context.traps[Rounded] = True
        context.flags[Rounded] = True
        state = (context.prec, context.rounding, dict(context.flags), dict(context.traps))
        assert _build(args, **changes) == report
        assert _validate(report) == json.loads(report.payload)
        assert (context.prec, context.rounding, dict(context.flags), dict(context.traps)) == state
    assert _snapshot(tmp_path) == before

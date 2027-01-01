"""S94: read-only scores of the actually approved, rebuilt S83 historical issue.

The local approval authenticates no market source or model quality. Evaluation
uses a separately knowable synthetic Monday tape and the immutable issue cut.
"""

import json
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from zoneinfo import ZoneInfo

import pytest
from test_phase4_weekly_correlation import ANCHORS, FIT, HOLD, PLAN, SERIES, US, _fix, _pairs, _t
from test_phase4_weekly_logistic_comparison import (
    CLOSE,
    CLOSE2,
    FEATURE2,
    OPEN,
    OPEN2,
    SCORE_AT,
    VAL2,
    _check_metrics,
    _counts,
)
from test_phase4_weekly_logistic_inputs import PINS, TRAIN, V_FIX, H, V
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
    approve,
    canonical,
    digest,
    marker_bytes,
    original,
)

from autoaxe.application import approved_weekly_logistic_evaluation as evaluation
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.weekly_logistic_comparison import score_development_logistic_comparison
from autoaxe.domain.weekly_logistic_issue_artifact import WeeklyLogisticIssueArtifact
from autoaxe.domain.weekly_research import PriceFix

D, F = Decimal, Fraction


def _archive(root, *, target="MONDAY_INTRADAY", plan=PLAN, anchors=PINS, issue_rows=RAW, cut=CUT):
    args = dict(target=target, plan=plan, anchors=anchors, rows=issue_rows)
    artifact = original(cut=cut, **args)
    pin = approve(root, artifact, cut=cut, **args)
    return (
        artifact,
        pin,
        {
            "registry_root": root,
            "owner_subject_ref": OWNER,
            "report_id": RID,
            "trusted_sha256": artifact.sha256,
            "approval_sha256": pin,
            "issued_as_of": cut,
            "score_at": min(SCORE_AT, plan.holdout_start - US),
            "series_id": SERIES,
            "target": target,
            "plan": plan,
            "anchors": anchors,
            "issue_rows": issue_rows,
            "outcome_rows": (OPEN, CLOSE),
        },
    )


def _run(args, **changes):
    return evaluation.evaluate_approved_weekly_logistic_issue(**(args | changes))


def _oracle(args, **changes):
    """Independent literal issue-cut mask followed by actual unchanged S80."""
    a = args | changes
    cut = a["issued_as_of"].astimezone(UTC)
    return score_development_logistic_comparison(
        series_id=a["series_id"],
        target=a["target"],
        plan=a["plan"],
        anchors=tuple(x for x in a["anchors"] if x.cutoff.astimezone(UTC) <= cut),
        issue_rows=tuple(
            r
            for r in a["issue_rows"]
            if r.series_id == a["series_id"]
            and r.available_at.astimezone(UTC) <= cut
            and r.ingested_at.astimezone(UTC) <= cut
        ),
        outcome_rows=a["outcome_rows"],
        score_at=a["score_at"],
    )


def _snapshot(root):
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.iterdir()}


def _assert_envelope(report, issue, pin, cut):
    assert (report.issue_sha256, report.approval_sha256, report.issued_as_of) == (
        issue.sha256,
        pin,
        cut.astimezone(UTC),
    )
    assert report.scope == "synthetic-development"
    assert report.mode == MODE
    assert report.external_order_allowed is False
    assert report.score.not_yet_issued_count == 0
    wire = json.loads(issue.payload)
    score = report.score
    assert score.validation_count == wire["n_validation"] == len(score.rows)
    assert score.fit.n_train == wire["fit"]["n_train"]
    for p, row in zip(wire["predictions"], score.rows, strict=True):
        assert row.anchor.cutoff == datetime.fromisoformat(p["anchor"]["cutoff"])
        assert row.feature_ref == (None if p["feature"] is None else p["feature"]["ref"])
        expected = (
            None
            if p["probability_hex"] is None
            else F.from_float(float.fromhex(p["probability_hex"]))
        )
        assert row.logistic_probability_exact == expected
    return score


def _assert_unscored(score):
    assert score.scored_count == 0
    _check_metrics(score.baseline, [])
    _check_metrics(score.logistic, [])


@pytest.mark.parametrize(
    "target,ret,refs",
    [
        ("MONDAY_GAP", "-20", (V_FIX.ref, OPEN.ref)),
        ("MONDAY_CLOSE", "20", (V_FIX.ref, CLOSE.ref)),
        ("MONDAY_INTRADAY", "50", (OPEN.ref, CLOSE.ref)),
    ],
)
def test_actual_s93_s83_then_s80_exact_approved_identity_targets_and_metrics(
    tmp_path, target, ret, refs
):
    issue, pin, args = _archive(tmp_path, target=target)
    before = _snapshot(tmp_path)
    result = _run(args)
    score = _assert_envelope(result, issue, pin, CUT)
    assert score == _oracle(args)
    assert score.target == target and score.score_at == SCORE_AT
    assert _counts(score) == (1, 0, 0, 0, 0, 1, 0, 1)
    row = score.rows[0]
    assert row.status == "SCORED" and row.feature == V_FIX
    assert row.label.refs == refs and row.label.return_pct == D(ret)
    assert row.label.up is (D(ret) > 0)
    _check_metrics(score.baseline, [(row.baseline_probability_exact, row.label.up)])
    _check_metrics(score.logistic, [(row.logistic_probability_exact, row.label.up)])
    with pytest.raises(FrozenInstanceError):
        result.external_order_allowed = True
    assert _run(args) == result
    assert _snapshot(tmp_path) == before


def test_score_equal_issue_cut_allowed_and_later_maturity_never_reissues(tmp_path):
    issue, pin, args = _archive(tmp_path)
    before = _snapshot(tmp_path)
    start = _run(args, score_at=CUT)
    mid = _run(args, score_at=OPEN.event_at)
    finish = _run(args, score_at=CLOSE.event_at)
    a, b, c = (_assert_envelope(r, issue, pin, CUT) for r in (start, mid, finish))
    for s in (a, b):
        assert s.rows[0].status == "UNRESOLVED"
        assert s.rows[0].reason == "target_unavailable_at_score" and s.rows[0].label is None
        _assert_unscored(s)
    assert c.rows[0].status == "SCORED"
    assert a.fit == b.fit == c.fit
    assert (
        a.rows[0].logistic_probability_exact
        == b.rows[0].logistic_probability_exact
        == c.rows[0].logistic_probability_exact
    )
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("at", [CUT - US, FIT, HOLD, HOLD + US, CUT.replace(tzinfo=None), None])
def test_score_cut_never_precedes_approval_or_reaches_holdout(tmp_path, at):
    _, _, args = _archive(tmp_path)
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError):
        _run(args, score_at=at)
    assert _snapshot(tmp_path) == before


def test_late_second_friday_outcomes_and_mutated_issuance_cannot_enlarge_archived_denominator(
    tmp_path,
):
    anchors = (*ANCHORS, V, VAL2, H)
    # Later score cut follows second Friday and its Monday target. Only first
    # Friday was approved; neither NOT_YET_ISSUED nor later forecast may enter.
    raw = (*TRAIN, V_FIX, FEATURE2)
    issue, pin, args = _archive(tmp_path, plan=LONG_PLAN, anchors=anchors, issue_rows=raw)
    before = _snapshot(tmp_path)
    high = CLOSE2.event_at
    result = _run(args, score_at=high, outcome_rows=(OPEN, CLOSE, OPEN2, CLOSE2))
    score = _assert_envelope(result, issue, pin, CUT)
    assert score == _oracle(args, score_at=high, outcome_rows=(OPEN, CLOSE, OPEN2, CLOSE2))
    assert _counts(score) == (1, 0, 0, 0, 0, 1, 0, 1)
    late = replace(V_FIX, revision=2, price=D(1), ref="late-issuance", available_at=CUT + US)
    future = replace(FEATURE2, price=D(10), ref="future-conflict", generation="other")
    bad_anchor = replace(VAL2, cutoff=VAL2.cutoff + US)
    poison = replace(future, revision=99)
    object.__setattr__(poison, "price", "no valid Decimal")
    assert (
        _run(
            args,
            score_at=high,
            anchors=(*anchors, bad_anchor, VAL2),
            issue_rows=(*raw, late, future, poison, OPEN, CLOSE),
            outcome_rows=(OPEN, CLOSE, OPEN2, CLOSE2, replace(CLOSE2, ref="unused-conflict")),
        )
        == result
    )
    assert _snapshot(tmp_path) == before


def test_approval_of_two_fridays_and_exact_row_weighted_shared_metrics(tmp_path):
    raw = (*TRAIN, V_FIX, FEATURE2)
    issue, pin, args = _archive(
        tmp_path, plan=LONG_PLAN, anchors=(*ANCHORS, V, VAL2), issue_rows=raw, cut=VAL2.cutoff
    )
    outcomes = (OPEN, OPEN2, CLOSE, CLOSE2)
    got = _run(args, score_at=CLOSE2.event_at, outcome_rows=outcomes)
    score = _assert_envelope(got, issue, pin, VAL2.cutoff)
    assert score == _oracle(args, score_at=CLOSE2.event_at, outcome_rows=outcomes)
    assert _counts(score) == (2, 0, 0, 0, 0, 2, 0, 2)
    assert [r.label.up for r in score.rows] == [True, False]
    for field, metric in [
        ("baseline_probability_exact", score.baseline),
        ("logistic_probability_exact", score.logistic),
    ]:
        _check_metrics(metric, [(getattr(r, field), r.label.up) for r in score.rows])
    assert (
        _run(
            args,
            score_at=CLOSE2.event_at,
            outcome_rows=outcomes[::-1],
            issue_rows=raw[::-1],
            anchors=args["anchors"][::-1],
        )
        == got
    )


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
@pytest.mark.parametrize(
    "target,used,other",
    [
        ("MONDAY_GAP", OPEN, ()),
        ("MONDAY_CLOSE", CLOSE, ()),
        ("MONDAY_INTRADAY", CLOSE, (OPEN,)),
    ],
)
def test_independent_monday_clock_visibility_inclusive_and_known_at_exact(
    tmp_path, clock, target, used, other
):
    issue, pin, args = _archive(tmp_path, target=target)
    late = replace(used, **{clock: used.event_at + US})
    early = _run(args, score_at=used.event_at, outcome_rows=(*other, late)).score
    exact = _run(args, score_at=used.event_at + US, outcome_rows=(*other, late))
    after = _assert_envelope(exact, issue, pin, CUT)
    assert early.rows[0].status == "UNRESOLVED" and early.rows[0].label is None
    _assert_unscored(early)
    assert after.rows[0].status == "SCORED"
    assert after.rows[0].label.known_at == used.event_at + US
    assert early.rows[0].logistic_probability_exact == after.rows[0].logistic_probability_exact


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_late_correction_changes_only_outcome_not_frozen_probability_or_training(tmp_path, clock):
    issue, pin, args = _archive(tmp_path)
    at = CLOSE.event_at + 2 * US
    changed = replace(CLOSE, revision=3, ref="revised-target", price=D(90), **{clock: at})
    a = _run(args, score_at=at - US, outcome_rows=(CLOSE, changed, OPEN))
    b = _run(args, score_at=at, outcome_rows=(changed, OPEN, CLOSE))
    x, y = (_assert_envelope(r, issue, pin, CUT) for r in (a, b))
    assert x.rows[0].label.up and not y.rows[0].label.up
    assert x.rows[0].label.refs == (OPEN.ref, CLOSE.ref)
    assert y.rows[0].label.refs == (OPEN.ref, changed.ref)
    assert y.rows[0].label.known_at == at
    assert x.fit == y.fit
    assert x.rows[0].feature == y.rows[0].feature == V_FIX
    assert x.rows[0].logistic_probability_exact == y.rows[0].logistic_probability_exact
    assert x.logistic.brier_exact != y.logistic.brier_exact


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("final", False, "target_unavailable_at_score"),
        ("currency", "EUR", "target_basis_mismatch"),
        ("adjustment", "raw", "target_basis_mismatch"),
        ("generation", "other", "target_basis_mismatch"),
    ],
)
@pytest.mark.parametrize(
    "target,slot",
    [
        ("MONDAY_GAP", 0),
        ("MONDAY_CLOSE", 1),
        ("MONDAY_INTRADAY", 0),
        ("MONDAY_INTRADAY", 1),
    ],
)
def test_matching_latest_nonfinal_or_wrong_basis_is_unresolved_never_old_fallback(
    tmp_path, field, value, reason, target, slot
):
    _, _, args = _archive(tmp_path, target=target)
    old = (OPEN, CLOSE)
    bad = replace(old[slot], revision=2, ref="latest-ineligible", **{field: value})
    score = _run(args, outcome_rows=(*old, bad)).score
    assert score.paired_count == score.unresolved_count == 1
    assert score.rows[0].status == "UNRESOLVED" and score.rows[0].reason == reason
    assert score.rows[0].label is None and score.rows[0].logistic_probability_exact is not None
    _assert_unscored(score)
    assert _run(args, outcome_rows=(*old, replace(bad, ingested_at=SCORE_AT + US))) == _run(args)


@pytest.mark.parametrize(
    "target,used,irrelevant", [("MONDAY_GAP", OPEN, CLOSE), ("MONDAY_CLOSE", CLOSE, OPEN)]
)
def test_ignored_target_slot_foreign_and_friday_payload_never_read(
    tmp_path, target, used, irrelevant
):
    _, _, args = _archive(tmp_path, target=target)
    expected = _run(args, outcome_rows=(used,))
    bad = replace(irrelevant)
    bad2 = replace(V_FIX)
    bad3 = replace(used, series_id="foreign-price")
    for row in (bad, bad2, bad3):
        object.__setattr__(row, "available_at", "invalid unrelated clock")
        object.__setattr__(row, "price", "invalid unrelated price")
    assert _run(args, outcome_rows=(bad, bad2, used, bad3, used)) == expected


def test_visible_conflicting_target_rejected_future_conflict_and_neighbor_slot_inert(tmp_path):
    _, _, args = _archive(tmp_path)
    before = _snapshot(tmp_path)
    conflict = replace(CLOSE, price=D(5), ref="conflicting-target")
    late = replace(conflict, available_at=CLOSE.event_at + US)
    assert _run(args, score_at=CLOSE.event_at, outcome_rows=(CLOSE, late, OPEN)) == _run(
        args, score_at=CLOSE.event_at, outcome_rows=(CLOSE, OPEN, CLOSE)
    )
    with pytest.raises(ValueError, match="conflict"):
        _run(args, score_at=CLOSE.event_at + US, outcome_rows=(CLOSE, late, OPEN))
    score = _run(args, outcome_rows=(OPEN, _fix(CLOSE.event_at + US, 180, "near-close"))).score
    assert score.rows[0].reason == "target_unavailable_at_score"
    _assert_unscored(score)
    assert _snapshot(tmp_path) == before


class _ForbiddenOutcome(PriceFix):
    def __getattribute__(self, name):
        if name == "__class__":
            return super().__getattribute__(name)
        raise AssertionError(f"unpaired or unverified outcome read: {name}")


def _forbidden_outcome():
    return object.__new__(_ForbiddenOutcome)


@pytest.mark.parametrize("kind", ["empty", "fit", "missing", "saturated", "projection"])
def test_empty_and_abstained_archived_rows_never_consume_unpaired_outcome_payload(tmp_path, kind):
    anchors = ANCHORS if kind == "empty" else PINS
    raw = {
        "empty": TRAIN,
        "fit": (*_pairs((90, 90, 110, 110), (1, 1, 1, 1)), V_FIX),
        "missing": TRAIN,
        "saturated": (*REVERSE, replace(V_FIX, price=D(100000))),
        "projection": (*TRAIN, replace(V_FIX, price=D("1e400"))),
    }[kind]
    issue, pin, args = _archive(tmp_path, anchors=anchors, issue_rows=raw)
    report = _run(args, outcome_rows=(_forbidden_outcome(),))
    score = _assert_envelope(report, issue, pin, CUT)
    assert score.paired_count == 0 and score.validation_count == int(kind != "empty")
    _assert_unscored(score)
    if kind != "empty":
        assert score.rows[0].label is None and score.rows[0].logistic_probability_exact is None
        assert (
            score.rows[0].reason
            == {
                "fit": "fit_abstained",
                "missing": "feature_unavailable",
                "saturated": "probability_saturated",
                "projection": "unsupported_projection",
            }[kind]
        )


@pytest.mark.parametrize("up", [False, True])
def test_native_minimum_subnormal_exact_nonzero_tail_and_unclipped_matched_loss(tmp_path, up):
    raw = (*REVERSE, replace(V_FIX, price=D(7244)))
    artifact, pin, args = _archive(tmp_path, issue_rows=raw)
    close = replace(CLOSE, price=D(121 if up else 120))
    score = _assert_envelope(_run(args, outcome_rows=(OPEN, close)), artifact, pin, CUT)
    row = score.rows[0]
    p = F(1, 2**1074)
    assert row.logistic_probability_exact == p and row.label.up is up
    _check_metrics(score.logistic, [(p, up)])
    assert score.logistic.log_loss > 0
    assert score.logistic.brier_exact > 0
    if not up:
        assert score.logistic.brier.adjusted() == -647
        assert score.logistic.log_loss.adjusted() == -324


@pytest.mark.parametrize("up", [False, True])
def test_exact_half_tie_is_nonup_and_known_flat_is_scored(tmp_path, up):
    _, _, args = _archive(tmp_path, issue_rows=(*INDEPENDENT, V_FIX))
    row = _run(args, outcome_rows=(OPEN, replace(CLOSE, price=D(121 if up else 120)))).score
    assert row.rows[0].label.up is up
    assert (
        row.rows[0].logistic_probability_exact == row.rows[0].baseline_probability_exact == F(1, 2)
    )
    assert row.logistic.accuracy_exact == row.baseline.accuracy_exact == F(int(not up))
    if not up:
        assert row.rows[0].label.return_pct == 0


@pytest.mark.parametrize("target", ["MONDAY_CLOSE", "MONDAY_GAP"])
def test_target_arithmetic_unrepresentable_is_unresolved_no_sign_only_label(tmp_path, target):
    _, _, args = _archive(
        tmp_path, target=target, issue_rows=(*TRAIN, replace(V_FIX, price=D("1e-1000000")))
    )
    score = _run(args).score
    assert score.paired_count == score.unresolved_count == 1
    assert score.rows[0].reason == "target_unsupported_arithmetic" and score.rows[0].label is None
    _assert_unscored(score)


@pytest.mark.parametrize(
    "mutation",
    [
        {"owner_subject_ref": OTHER},
        {"report_id": "other-report"},
        {"trusted_sha256": "0" * 64},
        {"approval_sha256": "0" * 64},
        {"issued_as_of": CUT + US},
        {"mode": "EXECUTION_PRE_CLOSE"},
        {"target": "MONDAY_CLOSE"},
        {"series_id": "other-series"},
        {"plan": LONG_PLAN},
        {"issue_rows": TRAIN},
        {"anchors": ANCHORS},
        {"issue_rows": (replace(TRAIN[0], ref="same-price-different-lineage"), *RAW[1:])},
    ],
)
def test_wrong_binding_or_rebuilt_source_refusal_before_outcome_payload_and_no_mutation(
    tmp_path, mutation
):
    _, _, args = _archive(tmp_path)
    before = _snapshot(tmp_path)
    with pytest.raises((ValueError, OSError)):
        _run(args, outcome_rows=(_forbidden_outcome(),), **mutation)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "kind", ["marker", "asset", "missing-marker", "missing-asset", "coherent-rehash"]
)
def test_corrupted_or_rehashed_archive_never_scores_or_repairs_even_with_new_pins(tmp_path, kind):
    issue, _, args = _archive(tmp_path)
    marker, asset = _paths(tmp_path, issue)
    if kind == "marker":
        marker.write_bytes(marker.read_bytes() + b"\n")
    elif kind == "asset":
        asset.write_bytes(asset.read_bytes() + b"\n")
    elif kind == "missing-marker":
        marker.unlink()
    elif kind == "missing-asset":
        asset.unlink()
    else:
        # Detached S93 identity verification may succeed for a coherently
        # repinned forged asset. Actual S83 evidence replay still must refuse.
        data = json.loads(issue.payload)
        data["predictions"][0]["probability_hex"] = "0x1.0p-1"
        forged = canonical(data)
        fake = WeeklyLogisticIssueArtifact(forged, digest(forged))
        forged_marker, forged_asset = _paths(tmp_path, fake)
        forged_asset.write_bytes(forged)
        receipt = marker_bytes(fake)
        forged_marker.write_bytes(receipt)
        args |= {"trusted_sha256": fake.sha256, "approval_sha256": digest(receipt)}
    before = _snapshot(tmp_path)
    with pytest.raises((ValueError, OSError)):
        _run(args, outcome_rows=(_forbidden_outcome(),))
    assert _snapshot(tmp_path) == before


def test_raw_caps_include_future_and_unused_before_filter(tmp_path):
    _, _, args = _archive(tmp_path)
    baseline = _run(args)
    rows = (*RAW, *((FEATURE2,) * (8192 - len(RAW))))
    anchors = (*PINS, *((VAL2,) * (1024 - len(PINS))))
    ignored = replace(FEATURE2, series_id="foreign")
    outcomes = (OPEN, CLOSE, *((ignored,) * 8190))
    assert _run(args, issue_rows=rows, anchors=anchors, outcome_rows=outcomes) == baseline
    for changes in (
        {"issue_rows": (*rows, FEATURE2)},
        {"anchors": (*anchors, VAL2)},
        {"outcome_rows": (*outcomes, ignored)},
        {"outcome_rows": list(outcomes)},
        {"outcome_rows": (None,)},
        {"issue_rows": list(RAW)},
        {"anchors": list(PINS)},
    ):
        with pytest.raises(ValueError):
            _run(args, **changes)


@pytest.mark.parametrize("reverse_clocks", [False, True])
def test_dst_forged_outcome_clocks_respect_actual_both_utc_instants_not_equal_wall_times(
    tmp_path, reverse_clocks
):
    ny = ZoneInfo("America/New_York")
    fold0 = datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    fold1 = fold0.replace(fold=1)
    early, later = fold0.astimezone(UTC), fold1.astimezone(UTC)
    assert fold0 == fold1 and later - early == timedelta(hours=1)
    a, b = (fold1, fold0) if reverse_clocks else (fold0, fold1)
    revised = replace(
        CLOSE, revision=2, price=D(90), ref="dst-revision", available_at=a, ingested_at=b
    )
    forged = replace(revised)
    object.__setattr__(forged, "available_at", a)
    object.__setattr__(forged, "ingested_at", b)
    object.__setattr__(forged, "event_at", revised.event_at.astimezone(ny))
    plan = DevelopmentPlan(
        _t("2026-12-11", "21:00"), (BaselineWindow(FIT, _t("2026-12-04", "21:00")),)
    )
    issue, pin, args = _archive(tmp_path, plan=plan, anchors=(*ANCHORS, V))
    first = _run(args, score_at=fold0, outcome_rows=(OPEN, forged, CLOSE))
    second = _run(args, score_at=fold1, outcome_rows=(CLOSE, OPEN, forged))
    x, y = (_assert_envelope(r, issue, pin, CUT) for r in (first, second))
    assert x.rows[0].label.refs[-1] == CLOSE.ref and y.rows[0].label.refs[-1] == revised.ref
    assert y.rows[0].label.known_at == later and y.rows[0].label.known_at.tzinfo is UTC
    assert x.rows[0].label.up and not y.rows[0].label.up
    assert x.rows[0].logistic_probability_exact == y.rows[0].logistic_probability_exact
    assert second == _run(args, score_at=later, outcome_rows=(OPEN, CLOSE, revised))
    assert first == _run(args, score_at=early, outcome_rows=(CLOSE, OPEN, revised))


def test_permutation_utc_aliases_and_hostile_decimal_context_do_not_mutate_registry_or_result(
    tmp_path,
):
    _, _, args = _archive(tmp_path)
    expected = _run(args)
    before = _snapshot(tmp_path)
    with localcontext() as hostile:
        hostile.prec = 3
        hostile.rounding = ROUND_DOWN
        hostile.traps[Inexact] = hostile.traps[Rounded] = True
        hostile.flags[Rounded] = True
        context = (hostile.prec, hostile.rounding, dict(hostile.flags), dict(hostile.traps))
        result = _run(
            args,
            issued_as_of=CUT.astimezone(OFFSET),
            score_at=SCORE_AT.astimezone(OFFSET),
            anchors=tuple(replace(a, cutoff=a.cutoff.astimezone(OFFSET)) for a in PINS[::-1]),
            issue_rows=RAW[::-1],
            outcome_rows=(CLOSE, OPEN),
        )
        assert result == expected
        assert (hostile.prec, hostile.rounding, dict(hostile.flags), dict(hostile.traps)) == context
    assert _snapshot(tmp_path) == before


def test_actual_registry_then_s83_rebuild_then_outcomes_then_actual_s80_share_one_frozen_prefix(
    tmp_path, monkeypatch
):
    issue, _, args = _archive(
        tmp_path,
        plan=LONG_PLAN,
        anchors=(*ANCHORS, V, VAL2),
        issue_rows=(*RAW, FEATURE2),
    )
    before = _snapshot(tmp_path)
    calls = []
    real_read = evaluation.read_approved_weekly_logistic_issue_artifact
    real_verify = evaluation.verify_weekly_logistic_issue_artifact
    real_outcomes = evaluation._outcomes
    real_score = evaluation.score_development_logistic_comparison

    def read(**kw):
        calls.append("registry")
        return real_read(**kw)

    def verify(**kw):
        calls.append("S83")
        assert kw["expected_payload"] == issue.payload
        assert kw["trusted_sha256"] == issue.sha256
        assert kw["anchors"] == (*ANCHORS, V)
        assert kw["rows"] == RAW
        return real_verify(**kw)

    def outcomes(rows, series_id, slots, cut):
        calls.append("outcomes")
        assert slots == frozenset((OPEN.event_at, CLOSE.event_at))
        assert rows == (OPEN, CLOSE, OPEN2, CLOSE2)
        return real_outcomes(rows, series_id, slots, cut)

    def score(**kw):
        calls.append("S80")
        assert kw["anchors"] == (*ANCHORS, V)
        assert kw["issue_rows"] == RAW
        assert kw["outcome_rows"] == (OPEN, CLOSE)
        return real_score(**kw)

    monkeypatch.setattr(evaluation, "read_approved_weekly_logistic_issue_artifact", read)
    monkeypatch.setattr(evaluation, "verify_weekly_logistic_issue_artifact", verify)
    monkeypatch.setattr(evaluation, "_outcomes", outcomes)
    monkeypatch.setattr(evaluation, "score_development_logistic_comparison", score)
    assert _run(
        args, score_at=CLOSE2.event_at, outcome_rows=(OPEN, CLOSE, OPEN2, CLOSE2)
    ).score == _oracle(args, score_at=CLOSE2.event_at, outcome_rows=(OPEN, CLOSE, OPEN2, CLOSE2))
    assert calls == ["registry", "S83", "outcomes", "S80"]
    assert _snapshot(tmp_path) == before


def test_real_source_mismatch_is_detected_before_even_outcome_tape_shape_admission(
    tmp_path, monkeypatch
):
    _, _, args = _archive(tmp_path)
    before = _snapshot(tmp_path)

    def forbidden(*unused, **kw):
        pytest.fail("invalid original issuance crossed into outcome admission/scoring")

    monkeypatch.setattr(evaluation, "_outcomes", forbidden)
    monkeypatch.setattr(evaluation, "score_development_logistic_comparison", forbidden)
    with pytest.raises(ValueError, match="rebuilt logistic issue differs"):
        _run(args, issue_rows=TRAIN, outcome_rows=object())
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "mutation",
    [
        "fit",
        "prevalence",
        "feature",
        "probability",
        "baseline",
        "row-support",
        "row-anchor",
        "feature_dropped_count",
        "baseline_abstained_count",
        "logistic_abstained_count",
        "paired_count",
        "unresolved_count",
        "scored_count",
    ],
)
def test_s80_results_must_retain_exact_approved_fit_forecast_and_support(
    tmp_path, monkeypatch, mutation
):
    _, _, args = _archive(tmp_path)
    before = _snapshot(tmp_path)
    original_score = evaluation.score_development_logistic_comparison

    def mismatch(**kw):
        actual = original_score(**kw)
        row = actual.rows[0]
        if mutation.endswith("_count"):
            return replace(actual, **{mutation: getattr(actual, mutation) + 1})
        if mutation == "fit":
            return replace(actual, fit=replace(actual.fit, coefficient=actual.fit.coefficient + 1))
        if mutation == "prevalence":
            return replace(actual, up_count=actual.up_count + 1)
        if mutation == "feature":
            row = replace(row, feature=replace(row.feature, ref="different-frozen-identity"))
        elif mutation == "probability":
            row = replace(row, logistic_probability_exact=F(1, 3))
        elif mutation == "baseline":
            row = replace(row, baseline_probability_exact=F(1, 3))
        elif mutation == "row-support":
            row = replace(row, status="NOT_YET_ISSUED", label=None)
        else:
            row = replace(row, anchor=replace(row.anchor, cutoff=row.anchor.cutoff + US))
        return replace(actual, rows=(row,))

    monkeypatch.setattr(evaluation, "score_development_logistic_comparison", mismatch)
    with pytest.raises(ValueError):
        _run(args)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_future_target_event_skips_its_invalid_knowledge_clock_but_current_invalid_refuses(
    tmp_path, clock
):
    _, _, args = _archive(tmp_path)
    before = _snapshot(tmp_path)
    forged = replace(CLOSE)
    object.__setattr__(forged, clock, "malformed clock")
    assert _run(args, score_at=OPEN.event_at, outcome_rows=(OPEN, forged)) == _run(
        args, score_at=OPEN.event_at, outcome_rows=(OPEN,)
    )
    with pytest.raises(ValueError):
        _run(args, score_at=CLOSE.event_at, outcome_rows=(OPEN, forged))
    object.__setattr__(forged, clock, CLOSE.event_at - US)
    with pytest.raises(ValueError):
        _run(args, score_at=CLOSE.event_at, outcome_rows=(OPEN, forged))
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("price", [D(-1), D(0), D("NaN"), D("Infinity"), 10, "100"])
def test_forged_visible_native_price_is_refused_without_fallback_but_future_offslot_are_inert(
    tmp_path, price
):
    _, _, args = _archive(tmp_path)
    before = _snapshot(tmp_path)
    control = _run(args)
    forged = replace(CLOSE, revision=2, ref="malformed-latest")
    object.__setattr__(forged, "price", price)
    with pytest.raises(ValueError):
        _run(args, outcome_rows=(OPEN, CLOSE, forged))
    # A malformed native revision cannot gain a score by removing the valid
    # previous revision either. No fallback to a prior final price.
    with pytest.raises(ValueError):
        _run(args, outcome_rows=(OPEN, forged))

    # Exactly the same malformed payload is not pertinent until both clocks
    # are known. A neighboring, non-target event is never an outcome slot.
    late = replace(CLOSE, revision=3, ref="malformed-future", ingested_at=SCORE_AT + US)
    offslot = replace(_fix(CLOSE.event_at + US, 180, "malformed-offslot"), revision=3)
    for row in (late, offslot):
        object.__setattr__(row, "price", price)
    assert _run(args, outcome_rows=(OPEN, CLOSE, late, offslot)) == control
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("revision", 0),
        ("revision", -1),
        ("revision", True),
        ("revision", D(2)),
        ("revision", "2"),
        ("final", 1),
        ("final", "false"),
        ("final", None),
        ("ref", ""),
        ("ref", " "),
        ("ref", "\ud800"),
        ("currency", ""),
        ("adjustment", " "),
        ("generation", None),
    ],
)
def test_relevant_visible_malformed_revision_metadata_refuses_even_if_newer_valid(
    tmp_path, field, value
):
    _, _, args = _archive(tmp_path)
    control = _run(args)
    before = _snapshot(tmp_path)
    valid_newer = replace(CLOSE, revision=3, ref="valid-newer")
    forged = replace(CLOSE, revision=2, ref="malformed-older")
    object.__setattr__(forged, field, value)
    with pytest.raises(ValueError):
        _run(args, outcome_rows=(OPEN, CLOSE, forged, valid_newer))

    late = replace(CLOSE, revision=2, ref="late-metadata", ingested_at=SCORE_AT + US)
    object.__setattr__(late, field, value)
    assert _run(args, outcome_rows=(OPEN, CLOSE, late)) == control
    assert _snapshot(tmp_path) == before


def test_malformed_visible_older_nonfinal_price_refused_instead_of_discarded(tmp_path):
    _, _, args = _archive(tmp_path)
    malformed = replace(CLOSE, final=False)
    object.__setattr__(malformed, "price", D(0))
    latest = replace(CLOSE, revision=3, ref="latest-final")
    with pytest.raises(ValueError):
        _run(args, outcome_rows=(OPEN, malformed, latest))

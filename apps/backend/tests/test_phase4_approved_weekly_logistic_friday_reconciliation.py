"""S98: selected-only synthetic Monday outcomes of actually approved S97 Friday evidence.

Actual original receipts are reverified; outcome data never reissues a model
or populates a target that withheld its historical forecast.
"""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from itertools import permutations
from zoneinfo import ZoneInfo

import pytest
from test_phase4_approved_weekly_logistic_evaluation import _forbidden_outcome, _snapshot
from test_phase4_approved_weekly_logistic_friday_snapshot import (
    TARGETS,
    _archive_set,
)
from test_phase4_approved_weekly_logistic_friday_snapshot import (
    _run as freeze,
)
from test_phase4_weekly_correlation import ANCHORS, FIT, HOLD, US, _fix, _raw, _t
from test_phase4_weekly_logistic_comparison import (
    CLOSE,
    CLOSE2,
    FEATURE2,
    OPEN,
    OPEN2,
    SCORE_AT,
    VAL2,
)
from test_phase4_weekly_logistic_inputs import PINS, TRAIN, V_FIX, V
from test_phase4_weekly_logistic_issue import LONG_PLAN, REVERSE
from test_phase4_weekly_logistic_issue_registry import CUT, OFFSET, OTHER, RAW, _paths

from autoaxe.application import approved_weekly_logistic_friday_reconciliation as reconcile
from autoaxe.application.approved_weekly_logistic_evaluation import (
    evaluate_approved_weekly_logistic_issue,
)
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_holdout import DevelopmentPlan

D, F = Decimal, Fraction


def _run(args, *, score_at=SCORE_AT, outcome_rows=(OPEN, CLOSE), **changes):
    return reconcile.reconcile_approved_weekly_logistic_friday_snapshot(
        **(args | changes), score_at=score_at, outcome_rows=outcome_rows
    )


def _assert_snapshot(got, args, cut):
    assert got.snapshot == freeze(args)
    assert got.score_at == cut.astimezone(UTC)
    assert got.snapshot.external_order_allowed is False
    assert {f.name for f in fields(got)} == {"snapshot", "score_at", "targets"}
    assert tuple(row.target for row in got.targets) == TARGETS
    for row in got.targets:
        assert {f.name for f in fields(row)} == {"target", "status", "reason", "label"}
        if row.status != "KNOWN":
            assert row.label is None and row.reason is not None
        else:
            assert row.label.target_id == row.target and row.reason is None
    return got.targets


def _known(row, pct, refs, at):
    assert row.status == "KNOWN" and row.reason is None
    assert row.label.return_pct == D(pct) and row.label.up is (D(pct) > 0)
    assert row.label.refs == refs and row.label.known_at == at


def _missing(row, reason="target_unavailable_at_score"):
    assert row.status == "UNRESOLVED" and row.reason == reason and row.label is None


def _not_evaluated(row, forecast):
    assert row.status == "NOT_EVALUATED" and row.reason == forecast.reason and row.label is None
    assert forecast.logistic_probability_exact is None


def _s94_oracle(args, score_at, outcome_rows, target):
    # Independently execute existing actual single-target S94 score from all
    # original approvals and select exactly S97 anchor; no S98 helper.
    ref = next(r for r in args["issues"] if r.target == target)
    report = evaluate_approved_weekly_logistic_issue(
        registry_root=args["registry_root"],
        owner_subject_ref=args["owner_subject_ref"],
        report_id=ref.report_id,
        trusted_sha256=ref.issue_sha256,
        approval_sha256=ref.approval_sha256,
        issued_as_of=args["issued_as_of"],
        score_at=score_at,
        series_id=args["series_id"],
        target=target,
        plan=args["plan"],
        anchors=args["anchors"],
        issue_rows=args["issue_rows"],
        outcome_rows=outcome_rows,
    )
    return next(row for row in report.score.rows if row.anchor == args["anchor"])


def test_actual_three_monday_targets_separate_clocks_exact_pct_and_s94_parity(tmp_path):
    _, args = _archive_set(tmp_path)
    before = _snapshot(tmp_path)
    expected_snap = freeze(args)
    assert all(lane.status == "ISSUED" for lane in expected_snap.targets)
    for cut in (
        CUT,
        OPEN.event_at - US,
        OPEN.event_at,
        CLOSE.event_at - US,
        CLOSE.event_at,
        SCORE_AT,
    ):
        got = _run(args, score_at=cut)
        close, gap, intra = _assert_snapshot(got, args, cut)
        if cut < OPEN.event_at:
            _missing(gap)
        else:
            _known(gap, "-20", (V_FIX.ref, OPEN.ref), OPEN.event_at)
        if cut < CLOSE.event_at:
            _missing(close)
            _missing(intra)
        else:
            _known(close, "20", (V_FIX.ref, CLOSE.ref), CLOSE.event_at)
            _known(intra, "50", (OPEN.ref, CLOSE.ref), CLOSE.event_at)
        for lane in got.targets:
            actual = _s94_oracle(args, cut, (OPEN, CLOSE), lane.target)
            assert lane.reason == actual.reason and lane.label == actual.label
            assert lane.status == ("KNOWN" if actual.status == "SCORED" else "UNRESOLVED")
        assert got.snapshot == expected_snap
    assert _snapshot(tmp_path) == before


def test_known_flat_and_negative_are_not_unknown_or_manufactured_zero(tmp_path):
    _, args = _archive_set(tmp_path)
    flat_open = replace(OPEN, price=V_FIX.price)
    flat_close = replace(CLOSE, price=V_FIX.price)
    close, gap, intra = _run(args, outcome_rows=(flat_open, flat_close)).targets
    for lane, refs, at in (
        (close, (V_FIX.ref, flat_close.ref), flat_close.event_at),
        (gap, (V_FIX.ref, flat_open.ref), flat_open.event_at),
        (intra, (flat_open.ref, flat_close.ref), flat_close.event_at),
    ):
        _known(lane, "0", refs, at)
    later = _run(args, outcome_rows=(flat_open, replace(flat_close, price=D(120))))
    _known(later.targets[0], "-20", (V_FIX.ref, flat_close.ref), flat_close.event_at)
    _known(later.targets[1], "0", (V_FIX.ref, flat_open.ref), flat_open.event_at)
    _known(later.targets[2], "-20", (flat_open.ref, flat_close.ref), flat_close.event_at)
    missing = _run(args, outcome_rows=(flat_open,)).targets
    _missing(missing[0])
    _known(missing[1], "0", (V_FIX.ref, flat_open.ref), flat_open.event_at)
    _missing(missing[2])


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
@pytest.mark.parametrize("slot", ["open", "close"])
def test_each_knowledge_clock_inclusive_exact_at_target_slot_and_independent_other_target(
    tmp_path, clock, slot
):
    _, args = _archive_set(tmp_path)
    if slot == "open":
        changed = replace(OPEN, **{clock: OPEN.event_at + US})
        raw = (changed, CLOSE)
    else:
        changed = replace(CLOSE, **{clock: CLOSE.event_at + US})
        raw = (OPEN, changed)
    at = changed.event_at + US
    prior = _run(args, score_at=at - US, outcome_rows=raw)
    known = _run(args, score_at=at, outcome_rows=raw)
    assert prior.snapshot == known.snapshot
    before, after = prior.targets, known.targets
    if slot == "open":
        for row in before:
            _missing(row)
        _known(after[1], "-20", (V_FIX.ref, changed.ref), at)
        _missing(after[0])
        _missing(after[2])
    else:
        _missing(before[0])
        _missing(before[2])
        _known(before[1], "-20", (V_FIX.ref, OPEN.ref), OPEN.event_at)
        assert after[1] == before[1]
        _known(after[0], "20", (V_FIX.ref, changed.ref), at)
        _known(after[2], "50", (OPEN.ref, changed.ref), at)


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
@pytest.mark.parametrize("slot", ["open", "close"])
def test_later_revision_changes_only_dependent_target_labels_not_frozen_forecasts(
    tmp_path, clock, slot
):
    _, args = _archive_set(tmp_path)
    at = CLOSE.event_at + 2 * US
    original = OPEN if slot == "open" else CLOSE
    changed = replace(
        original,
        revision=2,
        price=D(200 if slot == "open" else 90),
        ref="latest-" + slot,
        **{clock: at},
    )
    tape = (OPEN, CLOSE, changed)
    before = _run(args, score_at=at - US, outcome_rows=tape)
    after = _run(args, score_at=at, outcome_rows=tape[::-1])
    assert before.snapshot == after.snapshot
    assert all(r.status == "KNOWN" for r in after.targets)
    if slot == "open":
        assert before.targets[0] == after.targets[0]
        assert after.targets[1].label.refs[-1] == changed.ref and after.targets[1].label.up
        _known(after.targets[2], "-10", (changed.ref, CLOSE.ref), at)
    else:
        assert before.targets[1] == after.targets[1]
        _known(after.targets[0], "-40", (V_FIX.ref, changed.ref), at)
        _known(after.targets[2], "-25", (OPEN.ref, changed.ref), at)


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("final", False, "target_unavailable_at_score"),
        ("currency", "EUR", "target_basis_mismatch"),
        ("adjustment", "raw", "target_basis_mismatch"),
        ("generation", "other", "target_basis_mismatch"),
    ],
)
@pytest.mark.parametrize("slot", ["open", "close"])
def test_latest_ineligible_revision_never_resurrects_older_final_and_other_slot_remains_known(
    tmp_path, field, value, reason, slot
):
    _, args = _archive_set(tmp_path)
    original = OPEN if slot == "open" else CLOSE
    bad = replace(original, revision=2, ref="latest-invalid", **{field: value})
    control = _run(args)
    got = _run(args, outcome_rows=(OPEN, CLOSE, bad))
    assert got.snapshot == control.snapshot
    affected = (1, 2) if slot == "open" else (0, 2)
    for i, row in enumerate(got.targets):
        if i in affected:
            _missing(row, reason)
        else:
            assert row == control.targets[i]
    assert (
        _run(args, outcome_rows=(OPEN, CLOSE, replace(bad, ingested_at=SCORE_AT + US))) == control
    )


def test_matching_monday_pair_wrong_frozen_basis_blocks_all_no_cross_source_substitution(tmp_path):
    _, args = _archive_set(tmp_path)
    rows = (replace(OPEN, generation="other"), replace(CLOSE, generation="other"))
    result = _run(args, outcome_rows=rows)
    for lane in result.targets:
        _missing(lane, "target_basis_mismatch")
    assert result.snapshot.friday_fix == V_FIX


def test_unrepresentable_gap_close_returns_unknown_but_independent_intraday_known(tmp_path):
    _, args = _archive_set(tmp_path, rows=(*TRAIN, replace(V_FIX, price=D("1e-1000000"))))
    issued = freeze(args)
    assert all(t.status == "ISSUED" for t in issued.targets)
    result = _run(args)
    _missing(result.targets[0], "target_unsupported_arithmetic")
    _missing(result.targets[1], "target_unsupported_arithmetic")
    _known(result.targets[2], "50", (OPEN.ref, CLOSE.ref), CLOSE.event_at)
    assert result.snapshot == issued


@pytest.mark.parametrize("only", ["MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"])
def test_target_withheld_never_evaluated_even_if_sibling_relevant_monday_slot_known(tmp_path, only):
    # Choose target-specific labels; one fitted model, two single-class fits.
    raw = {
        "MONDAY_CLOSE": _raw((90, 90, 110, 110), (120, 120, 140, 140), (80, 100, 100, 120)),
        "MONDAY_GAP": _raw((90, 90, 110, 110), (80, 95, 100, 120), (150, 150, 150, 150)),
        "MONDAY_INTRADAY": _raw((90, 90, 110, 110), (120, 120, 140, 140), (100, 130, 120, 150)),
    }[only]
    _, args = _archive_set(tmp_path, rows=(*raw, V_FIX))
    frozen = freeze(args)
    assert {x.target: x.status for x in frozen.targets} == {
        target: "ISSUED" if target == only else "ABSTAINED" for target in TARGETS
    }
    got = _run(args)
    for row, forecast in zip(got.targets, frozen.targets, strict=True):
        if forecast.target == only:
            assert row.status == "KNOWN"
        else:
            _not_evaluated(row, forecast)
            assert row.reason == "fit_abstained"
    # Exclusively unissued slot must not even read hostile knowledge/price data.
    if only != "MONDAY_INTRADAY":
        excluded = replace(OPEN if only == "MONDAY_CLOSE" else CLOSE)
        admitted = CLOSE if only == "MONDAY_CLOSE" else OPEN
        object.__setattr__(excluded, "available_at", "never read")
        object.__setattr__(excluded, "price", "never read")
        assert _run(args, outcome_rows=(excluded, admitted)) == got


def test_local_saturation_never_gets_label_or_borrowed_sibling_forecast(tmp_path):
    raw = _raw((90, 90, 110, 110), (100, 100, 100, 100), (80, 100, 100, 120))
    feature = replace(V_FIX, price=D(100000))
    _, args = _archive_set(tmp_path, rows=(*raw, feature))
    frozen = freeze(args)
    assert frozen.targets[0].status == "ISSUED"
    assert frozen.targets[1].reason == "probability_saturated"
    result = _run(args)
    assert result.snapshot == frozen
    assert result.targets[0].status == "KNOWN"
    for row, forecast in zip(result.targets, frozen.targets, strict=True):
        if forecast.status != "ISSUED":
            _not_evaluated(row, forecast)
            assert forecast.feature_available and forecast.baseline_probability_exact is not None


@pytest.mark.parametrize("kind", ["missing", "withheld", "projection", "saturated"])
def test_no_issued_targets_means_no_outcome_payload_read_even_with_known_friday(tmp_path, kind):
    raw = {
        "missing": TRAIN,
        "withheld": (),
        "projection": (*TRAIN, replace(V_FIX, price=D("1e400"))),
        "saturated": (*REVERSE, replace(V_FIX, price=D(100000))),
    }[kind]
    _, args = _archive_set(tmp_path, rows=raw)
    frozen = freeze(args)
    assert all(t.status != "ISSUED" for t in frozen.targets)
    before = _snapshot(tmp_path)
    got = _run(args, outcome_rows=(_forbidden_outcome(),))
    assert got.snapshot == frozen
    for row, forecast in zip(got.targets, frozen.targets, strict=True):
        _not_evaluated(row, forecast)
    # Native tuple shape/cap still required, without payload inspection.
    for bad in ([OPEN], (None,), (_forbidden_outcome(),) * 8193):
        with pytest.raises(ValueError):
            _run(args, outcome_rows=bad)
    assert _snapshot(tmp_path) == before


def test_minimum_binary64_probability_remains_frozen_through_selected_only_known_outcomes(tmp_path):
    _, args = _archive_set(tmp_path, rows=(*REVERSE, replace(V_FIX, price=D(7244))))
    frozen = freeze(args)
    assert any(t.logistic_probability_exact == F(1, 2**1074) for t in frozen.targets)
    got = _run(args)
    assert got.snapshot == frozen
    assert all(row.status == "KNOWN" for row in got.targets)
    assert not hasattr(got, "metrics")


def test_later_batch_selected_only_outcomes_and_issue_tape_monday_never_substitute(tmp_path):
    anchors = (*ANCHORS, V, VAL2)
    cut = VAL2.cutoff + US
    raw = (*RAW, FEATURE2, OPEN, CLOSE)
    _, args = _archive_set(tmp_path, plan=LONG_PLAN, anchors=anchors, rows=raw, cut=cut)
    before = _snapshot(tmp_path)
    at = CLOSE2.event_at
    no_outcomes = _run(args, score_at=at, outcome_rows=())
    assert all(r.status == "UNRESOLVED" for r in no_outcomes.targets)
    selected = _run(args, score_at=at)
    _assert_snapshot(selected, args, at)
    # The other archived Friday has its own Monday; must never be reconciled
    # by the selected-only interface. Even conflicting later target data inert.
    later_bad = replace(CLOSE2, price=D(777), ref="other-friday-conflict")
    object.__setattr__(later_bad, "available_at", "offslot not read")
    raw_noise = (
        *raw,
        OPEN2,
        CLOSE2,
        replace(FEATURE2, revision=2, ref="late-future", available_at=cut + US),
    )
    assert (
        _run(
            args,
            score_at=at,
            outcome_rows=(OPEN, CLOSE, OPEN2, CLOSE2, later_bad),
            issue_rows=raw_noise,
        )
        == selected
    )
    assert selected.snapshot.anchor == V
    for row in selected.targets:
        assert row.label is not None
        assert OPEN2.ref not in row.label.refs and CLOSE2.ref not in row.label.refs
    for ref in args["issues"]:
        assert ref.report_id not in repr(selected)
        assert ref.issue_sha256 not in repr(selected)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("at", [CUT - US, FIT, HOLD, HOLD + US, CUT.replace(tzinfo=None), None])
def test_score_cut_must_reach_archived_issuance_and_precede_final_holdout(
    tmp_path, monkeypatch, at
):
    _, args = _archive_set(tmp_path)
    before = _snapshot(tmp_path)

    def forbidden(*unused, **kw):
        pytest.fail("outcome access before score cut verified")

    monkeypatch.setattr(reconcile, "_outcomes", forbidden)
    with pytest.raises(ValueError):
        _run(args, score_at=at, outcome_rows=object())
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "kind",
    [
        "other-owner",
        "wrong-pin",
        "wrong-approval",
        "missing-lane",
        "raw-mismatch",
        "anchor-mismatch",
        "wrong-cut",
        "wrong-mode",
        "corrupt-asset",
        "corrupt-marker",
    ],
)
def test_all_original_receipts_reverified_before_even_outcome_shape_or_partial_result(
    tmp_path, monkeypatch, kind
):
    sources, args = _archive_set(tmp_path)
    ref = args["issues"][-1]
    if kind == "other-owner":
        args["owner_subject_ref"] = OTHER
    elif kind == "wrong-pin":
        args["issues"] = (*args["issues"][:-1], replace(ref, issue_sha256="0" * 64))
    elif kind == "wrong-approval":
        args["issues"] = (*args["issues"][:-1], replace(ref, approval_sha256="0" * 64))
    elif kind == "missing-lane":
        args["issues"] = args["issues"][:-1]
    elif kind == "raw-mismatch":
        args["issue_rows"] = (*TRAIN, replace(V_FIX, ref="changed-origin"))
    elif kind == "anchor-mismatch":
        args["anchor"] = replace(V, cutoff=V.cutoff + US)
    elif kind == "wrong-cut":
        args["issued_as_of"] = CUT + US
    elif kind == "wrong-mode":
        args["mode"] = "EXECUTION_PRE_CLOSE"
    else:
        marker, asset = _paths(tmp_path, sources[ref.target][0], rid=ref.report_id)
        path = asset if kind == "corrupt-asset" else marker
        path.write_bytes(path.read_bytes() + b"\n")
    before = _snapshot(tmp_path)

    def forbidden(*unused, **kw):
        pytest.fail("unverified S97 reached outcome tape or selected truth")

    monkeypatch.setattr(reconcile, "_outcomes", forbidden)
    monkeypatch.setattr(reconcile, "_truth", forbidden)
    with pytest.raises((ValueError, OSError)):
        _run(args, outcome_rows=object())
    assert _snapshot(tmp_path) == before


def test_actual_s97_once_then_hardened_s94_union_then_actual_truth_once_per_issued(
    tmp_path, monkeypatch
):
    # Only CLOSE is issued; neither GAP nor INTRA contributes its OPEN slot.
    source = _raw((90, 90, 110, 110), (120, 120, 140, 140), (80, 100, 100, 120))
    _, args = _archive_set(tmp_path, rows=(*source, V_FIX))
    exact = freeze(args)
    calls = []
    real_freeze = reconcile.freeze_approved_weekly_logistic_friday_snapshot
    real_outcomes = reconcile._outcomes
    real_truth = reconcile._truth

    def frozen(**kw):
        calls.append("S97")
        value = real_freeze(**kw)
        assert value == exact
        return value

    def outcomes(rows, series, slots, cut):
        calls.append("S94")
        assert slots == frozenset((CLOSE.event_at,))
        return real_outcomes(rows, series, slots, cut)

    def truth(friday, target, events, index, cut):
        calls.append(target)
        assert friday == V_FIX and events == (CLOSE.event_at,)
        assert set(index) == {CLOSE.event_at}
        return real_truth(friday, target, events, index, cut)

    monkeypatch.setattr(reconcile, "freeze_approved_weekly_logistic_friday_snapshot", frozen)
    monkeypatch.setattr(reconcile, "_outcomes", outcomes)
    monkeypatch.setattr(reconcile, "_truth", truth)
    got = _run(args)
    assert got.snapshot == exact and calls == ["S97", "S94", "MONDAY_CLOSE"]
    assert got.targets[0].status == "KNOWN"
    for i in (1, 2):
        _not_evaluated(got.targets[i], exact.targets[i])


def test_no_caller_snapshot_or_arbitrary_model_state_allowed(tmp_path):
    _, args = _archive_set(tmp_path)
    got = _run(args)
    with pytest.raises(TypeError):
        _run(args, snapshot=got.snapshot)
    with pytest.raises(TypeError):
        _run(args, score=got)
    with pytest.raises(FrozenInstanceError):
        got.score_at = CUT
    with pytest.raises(FrozenInstanceError):
        got.targets[0].label = None


@pytest.mark.parametrize("slot", ["open", "close"])
def test_visible_conflicting_revision_refused_duplicate_identical_safe_future_conflict_inert(
    tmp_path, slot
):
    _, args = _archive_set(tmp_path)
    original = OPEN if slot == "open" else CLOSE
    conflict = replace(original, price=D(2), ref="conflicting-visible")
    control = _run(args)
    with pytest.raises(ValueError, match="conflict"):
        _run(args, outcome_rows=(OPEN, CLOSE, conflict))
    assert _run(args, outcome_rows=(OPEN, CLOSE, original)) == control
    late = replace(conflict, available_at=SCORE_AT + US)
    assert _run(args, outcome_rows=(OPEN, CLOSE, late)) == control


@pytest.mark.parametrize("price", [D(-1), D(0), D("NaN"), D("Infinity"), 10, "100"])
@pytest.mark.parametrize("slot", ["open", "close"])
def test_native_forged_relevant_visible_malformed_price_refuses_even_with_older_valid_no_fallback(
    tmp_path, price, slot
):
    _, args = _archive_set(tmp_path)
    selected = OPEN if slot == "open" else CLOSE
    bad = replace(selected, revision=2, ref="malformed-latest")
    object.__setattr__(bad, "price", price)
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError):
        _run(args, outcome_rows=(OPEN, CLOSE, bad))
    # Exactly the same invalid payload after cut or on an adjacent offslot is
    # irrelevant: never read it merely for another target.
    future = replace(selected, revision=2, ref="future-malformed", ingested_at=SCORE_AT + US)
    offslot = _fix(selected.event_at + US, 100, "offslot-malformed")
    for row in (future, offslot):
        object.__setattr__(row, "price", price)
    assert _run(args, outcome_rows=(OPEN, CLOSE, future, offslot)) == _run(args)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("revision", 0),
        ("revision", True),
        ("revision", "2"),
        ("final", 0),
        ("final", "false"),
        ("ref", ""),
        ("ref", "\ud800"),
        ("currency", " "),
        ("adjustment", ""),
        ("generation", None),
    ],
)
def test_relevant_visible_even_older_nonfinal_malformed_metadata_refused_before_selection(
    tmp_path, field, value
):
    _, args = _archive_set(tmp_path)
    old = replace(CLOSE, final=False)
    object.__setattr__(old, field, value)
    newest = replace(CLOSE, revision=3, ref="valid-newer")
    with pytest.raises(ValueError):
        _run(args, outcome_rows=(OPEN, old, newest))
    late = replace(CLOSE, revision=2, ingested_at=SCORE_AT + US)
    object.__setattr__(late, field, value)
    assert _run(args, outcome_rows=(OPEN, CLOSE, late)) == _run(args)


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_future_exact_event_itself_skips_malformed_clock_current_and_pre_event_visible_refuse(
    tmp_path, clock
):
    _, args = _archive_set(tmp_path)
    forged = replace(CLOSE)
    object.__setattr__(forged, clock, "bad-clock")
    assert _run(args, score_at=OPEN.event_at, outcome_rows=(OPEN, forged)) == _run(
        args, score_at=OPEN.event_at, outcome_rows=(OPEN,)
    )
    with pytest.raises(ValueError):
        _run(args, score_at=CLOSE.event_at, outcome_rows=(OPEN, forged))
    object.__setattr__(forged, clock, CLOSE.event_at - US)
    with pytest.raises(ValueError):
        _run(args, score_at=CLOSE.event_at, outcome_rows=(OPEN, forged))


def test_foreign_nearby_or_friday_price_no_substitution_even_when_exact_slot_missing(tmp_path):
    _, args = _archive_set(tmp_path)
    foreign = replace(CLOSE, series_id="foreign")
    offslot = _fix(CLOSE.event_at - US, 180, "before-close")
    friday = replace(V_FIX)
    for row in (foreign, offslot, friday):
        object.__setattr__(row, "ingested_at", "unrelated clock")
        object.__setattr__(row, "price", "unrelated value")
    known = _run(args, outcome_rows=(OPEN, foreign, offslot, friday))
    _missing(known.targets[0])
    _missing(known.targets[2])
    _known(known.targets[1], "-20", (V_FIX.ref, OPEN.ref), OPEN.event_at)


@pytest.mark.parametrize("reverse", [False, True])
def test_forged_dst_fold_clocks_are_distinct_absolute_instants_and_known_at_utc(tmp_path, reverse):
    ny = ZoneInfo("America/New_York")
    a = datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    b = a.replace(fold=1)
    early, later = a.astimezone(UTC), b.astimezone(UTC)
    assert a == b and later - early == timedelta(hours=1)
    av, ing = (b, a) if reverse else (a, b)
    changed = replace(
        CLOSE, revision=2, price=D(90), ref="dst-corrected-close", available_at=av, ingested_at=ing
    )
    forged = replace(changed)
    object.__setattr__(forged, "event_at", CLOSE.event_at.astimezone(ny))
    object.__setattr__(forged, "available_at", av)
    object.__setattr__(forged, "ingested_at", ing)
    end = _t("2026-12-04", "21:00")
    plan = DevelopmentPlan(_t("2026-12-11", "21:00"), (BaselineWindow(FIT, end),))
    _, args = _archive_set(tmp_path, plan=plan, anchors=(*ANCHORS, V))
    first = _run(args, score_at=a, outcome_rows=(OPEN, forged, CLOSE))
    last = _run(args, score_at=b, outcome_rows=(forged, CLOSE, OPEN))
    assert first.score_at == early and last.score_at == later
    assert first.snapshot == last.snapshot
    _known(first.targets[0], "20", (V_FIX.ref, CLOSE.ref), CLOSE.event_at)
    _known(last.targets[0], "-40", (V_FIX.ref, changed.ref), later)
    _known(last.targets[2], "-25", (OPEN.ref, changed.ref), later)
    assert last.targets[0].label.known_at.tzinfo is UTC
    assert first.targets[1] == last.targets[1]
    assert _run(args, score_at=later, outcome_rows=(CLOSE, OPEN, changed)) == last
    assert _run(args, score_at=early, outcome_rows=(changed, OPEN, CLOSE)) == first


def test_raw_outcome_bound_before_visibility_and_no_extra_input_future_anchors(tmp_path):
    _, args = _archive_set(tmp_path)
    expected = _run(args)
    ignored = replace(FEATURE2, series_id="foreign")
    outcomes = (OPEN, CLOSE, *((ignored,) * 8190))
    assert _run(args, outcome_rows=outcomes) == expected
    for bad in ((*outcomes, ignored), list(outcomes), (OPEN, None)):
        with pytest.raises(ValueError):
            _run(args, outcome_rows=bad)
    future_tape = (*RAW, *((FEATURE2,) * (8192 - len(RAW))))
    future_anchors = (*PINS, *((VAL2,) * (1024 - len(PINS))))
    assert _run(args, issue_rows=future_tape, anchors=future_anchors) == expected
    with pytest.raises(ValueError):
        _run(args, issue_rows=(*future_tape, FEATURE2))


def test_input_perm_alias_hostile_decimal_context_and_registry_immutability(tmp_path):
    _, args = _archive_set(tmp_path)
    expected = _run(args)
    before = _snapshot(tmp_path)
    for order in permutations(args["issues"]):
        assert _run(args, issues=order, outcome_rows=(CLOSE, OPEN)) == expected
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.rounding = ROUND_DOWN
        ctx.traps[Inexact] = ctx.traps[Rounded] = True
        ctx.flags[Rounded] = True
        original = (ctx.prec, ctx.rounding, dict(ctx.flags), dict(ctx.traps))
        assert (
            _run(
                args,
                score_at=SCORE_AT.astimezone(OFFSET),
                issued_as_of=CUT.astimezone(OFFSET),
                issue_rows=RAW[::-1],
                anchors=PINS[::-1],
                outcome_rows=(CLOSE, OPEN),
            )
            == expected
        )
        assert (ctx.prec, ctx.rounding, dict(ctx.flags), dict(ctx.traps)) == original
    assert _snapshot(tmp_path) == before

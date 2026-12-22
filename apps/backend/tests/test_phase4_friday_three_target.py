"""A single synthetic Friday's three frozen forecasts, then independent Monday receipts."""

import json
from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from itertools import permutations

import pytest
from test_phase4_weekly_correlation import US
from test_phase4_weekly_daily_model_compare import (
    ANCHORS,
    C1,
    C2,
    FEATURE_TAPE,
    O1,
    O2,
    PLAN,
    RAW,
    VAL1,
    VAL2,
    _issue,
)
from test_phase4_weekly_research import SERIES

from autoaxe.domain.weekly_daily_issue_artifact import (
    freeze_weekly_daily_issue,
    score_weekly_daily_issue_artifact,
)
from autoaxe.domain.weekly_daily_pooled_score import PinnedWeeklyDailyIssue
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_friday_snapshot import (
    freeze_friday_research_snapshot,
    reconcile_friday_research_snapshot,
)
from autoaxe.domain.weekly_research import PriceFix

D = Decimal
F = Fraction
TARGETS = ("MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY")
ORIGIN = RAW[37]
assert ORIGIN.price == 36
MON_OPEN = replace(O1, price=D(27), ref="current-monday-open")
MON_CLOSE = replace(C1, price=D(54), ref="current-monday-close")
WINDOW = replace(PLAN.windows[0], fit_at=VAL1.cutoff - timedelta(days=1))
DEVELOPMENT = replace(PLAN, windows=(WINDOW,))
BASIS = (SERIES, "USD", "split", "v1")
# Use genuinely different training labels. For the current query the three nearest
# training observations are weeks 1, 3, 0 (zero-based). No validation outcome is in this tape.
_MULT = (D("0.5"), D(1), D(3), D("1.5"))
TRAIN_CLOSES = {
    RAW[8 * i + 7].ref: replace(RAW[8 * i + 7], price=RAW[8 * i + 5].price * factor)
    for i, factor in enumerate(_MULT)
}
SOURCE = tuple(TRAIN_CLOSES.get(row.ref, row) for row in FEATURE_TAPE)
VOTES = ((F(1, 2), F(1, 3)), (F(1, 2), F(2, 3)), (F(1, 4), F(0)))


def _pin(target, *, rows=SOURCE, anchors=ANCHORS, plan=DEVELOPMENT):
    native = _issue(target=target, rows=rows, anchors=anchors, plan=plan)
    stage = freeze_weekly_daily_issue(issue=native)
    return PinnedWeeklyDailyIssue(stage.payload, stage.sha256)


@pytest.fixture(scope="module")
def pins():
    return tuple(_pin(target) for target in TARGETS)


def _remap(pinned, edit):
    obj = json.loads(pinned.payload)
    edit(obj)
    raw = json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()
    return PinnedWeeklyDailyIssue(raw, sha256(raw).hexdigest())


def _freeze(pins, anchor=VAL1):
    return freeze_friday_research_snapshot(issues=pins, anchor=anchor)


def _reconcile(pins, digest, cut, rows=(), anchor=VAL1):
    return reconcile_friday_research_snapshot(
        issues=pins, anchor=anchor, expected_snapshot_sha256=digest, score_at=cut, rows=rows
    )


def _utc(t):
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _canonical(data):
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _genuine_wire():
    # This is a specified wire value, not derived by a second call to the code under test.
    stamp = "2024-04-19T20:00:00Z"
    fix = dict(
        series_id=SERIES,
        ref="row-002-src-5",
        revision=1,
        price="36",
        currency="USD",
        adjustment="split",
        generation="v1",
        final=True,
        event_at=stamp,
        available_at=stamp,
        ingested_at=stamp,
    )
    return dict(
        schema="friday-research-snapshot-v1",
        scope="synthetic-development",
        mode="RESEARCH_EOD",
        external_order_allowed=False,
        calendar_version="xnys_regular_2024_2028_reviewed_20261129",
        policy_version="friday-anchor-independent-monday-labels-v1",
        scaler_version="weekly-daily-population-scaler-v1",
        knn_version="weekly-daily-knn-k3-v1",
        k=3,
        series_id=SERIES,
        fit_at="2024-04-18T20:00:00Z",
        validation_end="2024-05-10T20:00:00Z",
        holdout_start="2024-05-24T20:00:00Z",
        friday="2024-04-19",
        cutoff=stamp,
        basis=list(BASIS),
        feature_refs=[f"row-002-src-{i}" for i in range(6)],
        friday_fix=fix,
        targets=[
            dict(
                target=target,
                status="ISSUED",
                reason=None,
                train_count=4,
                up_count=up,
                baseline_probability_exact=f"{base.numerator}/{base.denominator}",
                knn_probability_exact=f"{q.numerator}/{q.denominator}",
            )
            for target, up, (base, q) in zip(TARGETS, (2, 2, 1), VOTES, strict=True)
        ],
    )


def _trace(result):
    assert type(result.targets) is tuple and tuple(row.target for row in result.targets) == TARGETS
    return tuple(
        (
            r.status,
            r.reason,
            None
            if r.label is None
            else (r.label.return_pct, r.label.up, r.label.refs, r.label.known_at),
        )
        for r in result.targets
    )


MISSING = ("UNRESOLVED", "target_unavailable_at_score", None)
MISMATCH = ("UNRESOLVED", "target_basis_mismatch", None)
DROPPED = ("NOT_EVALUATED", "incomplete_features", None)


def _known(value, first, last, when):
    return ("KNOWN", None, (D(value), D(value) > 0, (first, last), when))


def _expected(o=MON_OPEN, c=MON_CLOSE):
    # Current prices 36 -> 27 -> 54. Intraday is per Monday open, not Friday.
    ot = max(o.available_at, o.ingested_at)
    ct = max(c.available_at, c.ingested_at)
    return (
        _known("50", ORIGIN.ref, c.ref, ct),
        _known("-25", ORIGIN.ref, o.ref, ot),
        _known("100", o.ref, c.ref, max(ot, ct)),
    )


def test_real_three_s60_pins_make_one_canonical_current_friday_snapshot(pins):
    snapshot = _freeze(pins)
    assert len(set(p.trusted_sha256 for p in pins)) == 3
    golden = _canonical(_genuine_wire())
    assert type(snapshot.payload) is bytes and snapshot.payload == golden
    assert snapshot.sha256 == sha256(golden).hexdigest()
    assert not snapshot.payload.endswith(b"\n")
    assert (
        _freeze(
            tuple(_pin(t, rows=tuple(reversed(SOURCE)), anchors=ANCHORS[::-1]) for t in TARGETS)
        )
        == snapshot
    )
    assert all(_freeze(perm) == snapshot for perm in permutations(pins))
    # No training neighbor lineage, unusable order signal, whole-batch pin or another week.
    for token in (
        O1.ref,
        C1.ref,
        O2.ref,
        C2.ref,
        RAW[0].ref,
        RAW[45].ref,
        VAL2.friday.isoformat(),
        *(p.trusted_sha256 for p in pins),
    ):
        assert token.encode() not in snapshot.payload
    with pytest.raises(FrozenInstanceError):
        snapshot.sha256 = "changed"


def test_reconciliation_carries_only_selected_forecast_identity_and_three_independent_labels(pins):
    snapshot = _freeze(pins)
    cut = MON_CLOSE.event_at
    expected = _expected()
    for permutation in permutations(pins):
        result = _reconcile(permutation, snapshot.sha256, cut, (MON_OPEN, MON_CLOSE))
        assert (result.snapshot_sha256, result.score_at) == (snapshot.sha256, cut)
        assert _trace(result) == expected
        assert tuple(r.label.target_id for r in result.targets) == TARGETS
        assert {f.name for f in fields(result)} == {"snapshot_sha256", "score_at", "targets"}
        assert all(
            {f.name for f in fields(row)} == {"target", "status", "reason", "label"}
            for row in result.targets
        )
    with pytest.raises(FrozenInstanceError):
        result.targets = ()
    assert (
        _reconcile(
            pins,
            snapshot.sha256,
            cut.astimezone(timezone(timedelta(hours=9))),
            (MON_CLOSE, MON_OPEN, MON_OPEN),
        )
        == result
    )


@pytest.mark.parametrize("which", ["available_at", "ingested_at"])
@pytest.mark.parametrize("slot", ["open", "close"])
def test_late_open_or_close_changes_only_dependent_targets_at_its_last_receipt(pins, which, slot):
    h = _freeze(pins).sha256
    cut = MON_CLOSE.event_at + timedelta(minutes=13)
    o, c = MON_OPEN, MON_CLOSE
    if slot == "open":
        o = replace(o, **{which: cut})
    else:
        c = replace(c, **{which: cut})
    full = _expected(o, c)
    early = (full[0], MISSING, MISSING) if slot == "open" else (MISSING, full[1], MISSING)
    assert _trace(_reconcile(pins, h, cut - US, (c, o))) == early
    assert _trace(_reconcile(pins, h, cut, (c, o))) == full
    assert _trace(_reconcile(pins, h, cut + US, (o, c))) == full
    # A Friday view is unchanged, even when all future outcomes are in a later tape.
    assert _trace(_reconcile(pins, h, VAL1.cutoff + US, (c, o))) == (MISSING,) * 3
    assert _freeze(pins).sha256 == h


def test_market_open_and_close_each_become_visible_exactly_at_their_reviewed_time(pins):
    h = _freeze(pins).sha256
    full = _expected()
    tape = (MON_CLOSE, MON_OPEN)
    assert _trace(_reconcile(pins, h, MON_OPEN.event_at - US, tape)) == (MISSING,) * 3
    assert _trace(_reconcile(pins, h, MON_OPEN.event_at, tape)) == (MISSING, full[1], MISSING)
    assert _trace(_reconcile(pins, h, MON_CLOSE.event_at - US, tape)) == (MISSING, full[1], MISSING)
    assert _trace(_reconcile(pins, h, MON_CLOSE.event_at, tape)) == full
    assert _trace(_reconcile(pins, h, MON_CLOSE.event_at, (MON_CLOSE,))) == (
        full[0],
        MISSING,
        MISSING,
    )


@pytest.mark.parametrize("slot", ["open", "close"])
def test_latest_provisional_withholds_no_old_final_fallback_and_later_final_corrects(pins, slot):
    h = _freeze(pins).sha256
    old = MON_OPEN if slot == "open" else MON_CLOSE
    blocked = MON_CLOSE.event_at + timedelta(minutes=1)
    promoted = blocked + timedelta(minutes=2)
    provisional = replace(old, revision=2, ref="provisional", available_at=blocked, final=False)
    corrected = replace(
        old, revision=3, ref="final-correction", ingested_at=promoted, price=ORIGIN.price
    )
    tape = (corrected, MON_CLOSE, provisional, MON_OPEN)
    first = _expected()
    assert _trace(_reconcile(pins, h, blocked - US, tape)) == first
    absent = (first[0], MISSING, MISSING) if slot == "open" else (MISSING, first[1], MISSING)
    assert _trace(_reconcile(pins, h, blocked, tape)) == absent
    assert _trace(_reconcile(pins, h, promoted - US, tape)) == absent
    if slot == "open":
        expected = (
            first[0],
            _known("0", ORIGIN.ref, corrected.ref, promoted),
            _known("50", corrected.ref, MON_CLOSE.ref, promoted),
        )
    else:
        expected = (
            _known("0", ORIGIN.ref, corrected.ref, promoted),
            first[1],
            _known("33.33333333333333333333333333333333", MON_OPEN.ref, corrected.ref, promoted),
        )
    assert _trace(_reconcile(pins, h, promoted, tape)) == expected
    with pytest.raises(ValueError):
        _reconcile(pins, h, promoted, (*tape, replace(corrected, ref="conflicting-selected")))
    # Bad current data cannot alter the pre-existing Friday commitment.
    assert _freeze(pins).sha256 == h


@pytest.mark.parametrize("slot", ["open", "close"])
@pytest.mark.parametrize(
    "field,value",
    [("currency", "EUR"), ("adjustment", "raw"), ("generation", "v2"), ("series_id", "other")],
)
def test_scores_do_not_mix_sources_or_adjustments_and_missing_precedes_mismatch(
    pins, slot, field, value
):
    h = _freeze(pins).sha256
    cut = MON_CLOSE.event_at
    o, c = MON_OPEN, MON_CLOSE
    bad = replace(o if slot == "open" else c, **{field: value})
    before = _expected()
    withheld = MISSING if field == "series_id" else MISMATCH
    if slot == "open":
        expected = before[0], withheld, withheld
        tape = bad, c
    else:
        expected = withheld, before[1], withheld
        tape = o, bad
    assert _trace(_reconcile(pins, h, cut, tape)) == expected
    assert _trace(_reconcile(pins, h, cut, (bad,)))[2] == MISSING


class _UnreadableTape(list):
    def _unreadable(self, *args):
        raise AssertionError("outcome tape was opened outside its disclosed cutoff")

    __len__ = __getitem__ = __iter__ = _unreadable


def test_at_exact_friday_or_any_time_before_monday_open_do_not_consume_an_outcome_tape(pins):
    h = _freeze(pins).sha256
    for cut in (VAL1.cutoff, VAL1.cutoff + US, MON_OPEN.event_at - US):
        result = _reconcile(pins, h, cut, _UnreadableTape())
        assert _trace(result) == (MISSING,) * 3
        assert result.score_at == cut
    for cut in (
        VAL1.cutoff - US,
        DEVELOPMENT.holdout_start,
        DEVELOPMENT.holdout_start + US,
        MON_CLOSE.event_at.replace(tzinfo=None),
    ):
        with pytest.raises(ValueError):
            _reconcile(pins, h, cut, _UnreadableTape())


def test_current_only_other_friday_future_batch_pins_and_outcomes_never_enter_result(pins):
    h = _freeze(pins).sha256
    just_current = tuple(_pin(t, anchors=ANCHORS[:-1]) for t in TARGETS)
    # Change second validation Friday (after the selected date): 2 full batches
    # have a different size and KNN status without changing the selected Friday.
    no_future_wed = tuple(row for row in SOURCE if row.ref != RAW[43].ref)
    drop_later = tuple(_pin(t, rows=no_future_wed) for t in TARGETS)
    variants = (just_current, drop_later, (just_current[0], drop_later[1], pins[2]))
    for group in variants:
        assert any(a.trusted_sha256 != b.trusted_sha256 for a, b in zip(group, pins, strict=True))
        assert _freeze(group) == _freeze(pins)
    # Score AFTER both Mondays. It is still wrong to evaluate the extra anchor.
    # Poison other validation truth, training truth and selected Friday's raw revision.
    extra = (
        O2,
        replace(O2, ref="other-monday-open-conflict"),
        C2,
        replace(C2, ref="other-monday-close-conflict"),
        ORIGIN,
        replace(ORIGIN, price=D(999), ref="never-relook-up-friday"),
        RAW[6],
        replace(RAW[6], ref="no-refit"),
    )
    cut = DEVELOPMENT.holdout_start - US
    base = _reconcile(pins, h, cut, (MON_CLOSE, MON_OPEN))
    assert _trace(base) == _expected()
    for group in (*variants, pins):
        assert _reconcile(group, h, cut, (*extra, MON_OPEN, MON_CLOSE)) == base
    # In the reverse direction, selecting VAL2 must ignore conflicting *earlier* receipts as well.
    later = _freeze(pins, VAL2)
    late = _reconcile(pins, later.sha256, cut, (O2, C2), VAL2)
    assert (
        _reconcile(
            pins,
            later.sha256,
            cut,
            (MON_OPEN, replace(MON_OPEN, ref="earlier-conflict"), O2, C2),
            VAL2,
        )
        == late
    )
    assert later.sha256 != h and tuple(r.label.up for r in late.targets) == (False, False, False)


def test_consistent_receipt_change_on_current_source_rebinds_pin_even_if_odds_unchanged(pins):
    partial = tuple(
        replace(x, ref="amended-current-friday", revision=2) if x.ref == ORIGIN.ref else x
        for x in SOURCE
    )
    changed = tuple(_pin(t, rows=partial) for t in TARGETS)
    before, after = _freeze(pins), _freeze(changed)
    a, b = map(json.loads, (before.payload, after.payload))
    assert before.sha256 != after.sha256 and a["targets"] == b["targets"]
    with pytest.raises(ValueError):
        _reconcile(changed, before.sha256, MON_CLOSE.event_at, _UnreadableTape())
    rows = _trace(_reconcile(changed, after.sha256, MON_CLOSE.event_at, (MON_OPEN, MON_CLOSE)))
    assert [item[2][2] for item in rows] == [
        ("amended-current-friday", MON_CLOSE.ref),
        ("amended-current-friday", MON_OPEN.ref),
        (MON_OPEN.ref, MON_CLOSE.ref),
    ]


def test_target_specific_mature_history_abstention_does_not_withhold_independent_outcome():
    # Remove one historical open and two different historical closes. All
    # targets still have the SAME current evidence, not the same training n.
    gone = {RAW[6].ref, RAW[15].ref, RAW[23].ref}
    reduced = tuple(r for r in SOURCE if r.ref not in gone)
    pins = tuple(_pin(t, rows=reduced) for t in TARGETS)
    frozen = _freeze(pins)
    data = json.loads(frozen.payload)
    checks = [
        (
            t["target"],
            t["status"],
            t["reason"],
            t["train_count"],
            t["up_count"],
            t["baseline_probability_exact"],
            t["knn_probability_exact"],
        )
        for t in data["targets"]
    ]
    assert checks == [
        ("MONDAY_CLOSE", "ABSTAINED", "insufficient_training_rows", 2, 1, "1/2", None),
        ("MONDAY_GAP", "ISSUED", None, 3, 2, "2/3", "2/3"),
        ("MONDAY_INTRADAY", "ABSTAINED", "insufficient_training_rows", 1, 0, "0/1", None),
    ]
    assert (
        _trace(_reconcile(pins, frozen.sha256, MON_CLOSE.event_at, (MON_OPEN, MON_CLOSE)))
        == _expected()
    )


def test_empty_training_means_no_forecast_not_zero_and_friday_still_admits_truth():
    pins = tuple(_pin(t, anchors=(VAL1, VAL2)) for t in TARGETS)
    stage = _freeze(pins)
    obj = json.loads(stage.payload)
    assert obj["basis"] == list(BASIS) and obj["friday_fix"]["ref"] == ORIGIN.ref
    for r in obj["targets"]:
        assert (
            r["status"],
            r["reason"],
            r["train_count"],
            r["up_count"],
            r["baseline_probability_exact"],
            r["knn_probability_exact"],
        ) == ("ABSTAINED", "no_training_rows", 0, 0, None, None)
    assert (
        _trace(_reconcile(pins, stage.sha256, MON_CLOSE.event_at, (MON_OPEN, MON_CLOSE)))
        == _expected()
    )


def test_feature_drop_discloses_no_evidence_and_never_opens_an_outcome_tape():
    tape = tuple(q for q in SOURCE if q.ref != RAW[35].ref)
    pins = tuple(_pin(t, rows=tape) for t in TARGETS)
    s = _freeze(pins)
    wire = json.loads(s.payload)
    assert (wire["basis"], wire["feature_refs"], wire["friday_fix"]) == (None, [], None)
    assert [
        (x["status"], x["reason"], x["baseline_probability_exact"], x["knn_probability_exact"])
        for x in wire["targets"]
    ] == [("FEATURE_DROPPED", "incomplete_features", None, None)] * 3
    assert [(x["train_count"], x["up_count"]) for x in wire["targets"]] == [(4, 2), (4, 2), (4, 1)]
    for cut in (VAL1.cutoff, MON_OPEN.event_at, MON_CLOSE.event_at, DEVELOPMENT.holdout_start - US):
        assert _trace(_reconcile(pins, s.sha256, cut, _UnreadableTape())) == (DROPPED,) * 3


def test_all_dropped_future_only_basis_from_zero_training_never_changes_today():
    missing_wed = tuple(q for q in SOURCE if q.ref != RAW[35].ref)
    # Selecting only the dropped Friday has no known basis; adding an eligible later
    # Friday may establish S60's fold-wide basis. It is not this week's evidence.
    blank = tuple(_pin(t, rows=missing_wed, anchors=(VAL1,)) for t in TARGETS)
    changed = tuple(
        replace(q, currency="EUR") if q.ref.startswith("row-001-src-") else q for q in missing_wed
    )
    counted = tuple(
        _pin(t, rows=(changed if i == 2 else missing_wed), anchors=(VAL1, VAL2))
        for i, t in enumerate(TARGETS)
    )
    assert [json.loads(p.payload)["basis"] for p in blank] == [None] * 3
    assert [json.loads(p.payload)["basis"][1] for p in counted] == ["USD", "USD", "EUR"]
    assert _freeze(blank) == _freeze(counted)
    assert _freeze((blank[0], counted[1], counted[2])) == _freeze(blank)
    assert json.loads(_freeze(counted).payload)["basis"] is None


def test_all_dropped_reject_different_training_backed_currency():
    missing_wed = tuple(q for q in SOURCE if q.ref != RAW[35].ref)
    euros = tuple(replace(q, currency="EUR") for q in missing_wed)
    pins = tuple(_pin(t, rows=euros if i == 0 else missing_wed) for i, t in enumerate(TARGETS))
    assert [json.loads(p.payload)["basis"][1] for p in pins] == ["EUR", "USD", "USD"]
    with pytest.raises(ValueError):
        _freeze(pins)


def _isolated_s60(p, cut=DEVELOPMENT.holdout_start - US):
    return score_weekly_daily_issue_artifact(
        payload=p.payload, trusted_sha256=p.trusted_sha256, score_at=cut, rows=()
    )


def _break_one(data, kind):
    r = data["rows"][0]
    if kind == "series":
        data["series_id"] = data["basis"][0] = "other-source"
        for item in data["rows"]:
            item["friday_fix"]["series_id"] = "other-source"
    elif kind == "basis-currency":
        data["basis"][1] = "EUR"
        for item in data["rows"]:
            item["friday_fix"]["currency"] = "EUR"
    elif kind == "fit":
        data["fit_at"] = _utc(WINDOW.fit_at - US)
    elif kind == "validation-end":
        data["validation_end"] = _utc(WINDOW.validation_end + US)
    elif kind == "holdout":
        data["holdout_start"] = _utc(DEVELOPMENT.holdout_start + US)
    elif kind == "absent":
        data["rows"].pop(0)
    elif kind == "different-cutoff":
        r["cutoff"] = _utc(VAL1.cutoff + US)
    elif kind == "drop-vs-complete":
        r.update(
            status="FEATURE_DROPPED",
            reason="incomplete_features",
            feature_refs=[],
            friday_fix=None,
            neighbors=[],
        )
    elif kind == "origin-price":
        r["friday_fix"]["price"] = "37"
    elif kind == "origin-revision":
        r["friday_fix"]["revision"] = 2
    elif kind == "origin-ref":
        r["feature_refs"][-1] = r["friday_fix"]["ref"] = "replaced-origin"
    elif kind == "ordered-refs":
        r["feature_refs"][0], r["feature_refs"][1] = r["feature_refs"][1], r["feature_refs"][0]
    else:
        raise AssertionError(kind)


@pytest.mark.parametrize(
    "kind",
    [
        "series",
        "basis-currency",
        "fit",
        "validation-end",
        "holdout",
        "absent",
        "different-cutoff",
        "drop-vs-complete",
        "origin-price",
        "origin-revision",
        "origin-ref",
        "ordered-refs",
    ],
)
def test_three_individually_replayable_s60_receipts_must_still_agree_on_the_current_cut(pins, kind):
    p = _remap(pins[0], lambda data: _break_one(data, kind))
    assert _isolated_s60(p).target == "MONDAY_CLOSE"
    bad = (p, *pins[1:])
    with pytest.raises(ValueError):
        _freeze(bad)
    with pytest.raises(ValueError):
        _reconcile(bad, _freeze(pins).sha256, MON_CLOSE.event_at, _UnreadableTape())


def test_equal_friday_ref_price_revision_but_different_receipt_clocks_is_not_same_source(pins):
    # Both receipts fall inside a later predeclared NY Friday cutoff. It is important
    # that matching only the ref, price or version does not declare equal provenance.
    later = replace(VAL1, cutoff=VAL1.cutoff + timedelta(minutes=5))
    anchors = (*ANCHORS[:4], later, VAL2)
    for clock in ("available_at", "ingested_at"):
        alt = tuple(
            replace(r, **{clock: r.event_at + US}) if r.ref == ORIGIN.ref else r for r in SOURCE
        )
        receipts = tuple(
            _pin(t, rows=alt if i == 2 else SOURCE, anchors=anchors) for i, t in enumerate(TARGETS)
        )
        assert all(_isolated_s60(p).rows[0].anchor == later for p in receipts)
        with pytest.raises(ValueError):
            _freeze(receipts, later)


@pytest.mark.parametrize(
    "which",
    [
        "missing",
        "duplicate-even-with-new-pin",
        "four",
        "wrong-native",
        "noncanonical",
        "tampered",
        "bad-pin",
        "wrong-scope",
        "unknown-target",
    ],
)
def test_exact_three_distinct_target_types_and_independently_pinned_bytes_required(pins, which):
    a, b, c = pins
    if which == "missing":
        invalid = (a, b)
    elif which == "duplicate-even-with-new-pin":
        # Two different *valid* GAP batches never substitute for an absent INTRADAY.
        other = _pin("MONDAY_GAP", anchors=ANCHORS[:-1])
        assert other.trusted_sha256 != b.trusted_sha256
        invalid = (a, b, other)
    elif which == "four":
        invalid = (*pins, b)
    elif which == "wrong-native":
        invalid = (a, b, dict(payload=c.payload, trusted_sha256=c.trusted_sha256))
    elif which == "noncanonical":
        q = c.payload + b"\n"
        invalid = (a, b, PinnedWeeklyDailyIssue(q, sha256(q).hexdigest()))
    elif which == "tampered":
        invalid = (a, b, replace(c, payload=c.payload + b" "))
    elif which == "bad-pin":
        invalid = (a, b, replace(c, trusted_sha256=c.trusted_sha256.upper()))
    else:
        field = "target" if which == "unknown-target" else "scope"
        invalid = (a, b, _remap(c, lambda d: d.update({field: "unexpected"})))
    with pytest.raises(ValueError):
        _freeze(invalid)


def test_individual_pin_and_projected_pin_serve_different_scopes(pins):
    snap = _freeze(pins)
    for wrong in (
        "0" * 64,
        snap.sha256.upper(),
        snap.sha256[:-1],
        snap.sha256.encode(),
        *(p.trusted_sha256 for p in pins),
    ):
        with pytest.raises(ValueError):
            _reconcile(pins, wrong, MON_CLOSE.event_at, _UnreadableTape())


def test_fit_at_the_friday_cut_is_valid_but_preclose_or_market_holiday_is_not():
    coincident = tuple(_pin(t, plan=PLAN) for t in TARGETS)
    s = _freeze(coincident)
    assert json.loads(s.payload)["fit_at"] == _utc(VAL1.cutoff)
    assert (
        _trace(_reconcile(coincident, s.sha256, VAL1.cutoff, _UnreadableTape())) == (MISSING,) * 3
    )
    # S60 accepts a date-only FEATURE_DROPPED row, whether its RTH close was usable
    # or not. That alone is not proof a Friday after-close snapshot can be published.
    for day, at in (
        (VAL1.friday, VAL1.cutoff - US),
        (date(2024, 3, 29), datetime(2024, 3, 29, 20, tzinfo=UTC)),
        (date(2029, 1, 5), datetime(2029, 1, 5, 21, tzinfo=UTC)),
    ):
        anchor = WeeklyAnchor(day, at)
        window = replace(
            WINDOW, fit_at=at - timedelta(days=1), validation_end=at + timedelta(days=7)
        )
        dev = replace(DEVELOPMENT, holdout_start=at + timedelta(days=14), windows=(window,))
        p = tuple(_pin(t, rows=(), anchors=(anchor,), plan=dev) for t in TARGETS)
        for item in p:
            assert _isolated_s60(item, at + timedelta(days=2)).rows[0].status == "FEATURE_DROPPED"
        with pytest.raises(ValueError):
            _freeze(p, anchor)


class _WatchedClose(PriceFix):
    def __getattribute__(self, key):
        if key in (
            "price",
            "revision",
            "ref",
            "available_at",
            "ingested_at",
            "final",
            "adjustment",
            "currency",
            "generation",
        ) and object.__getattribute__(self, "__dict__").get("_armed"):
            raise AssertionError(f"not-yet-due Monday close payload read: {key}")
        return super().__getattribute__(key)


class _Once(list):
    def __iter__(self):
        self.reads += 1
        if self.reads > 1:
            raise AssertionError("the mutable score tape was read more than once")
        return super().__iter__()


def test_due_open_consumes_tape_once_and_does_not_open_future_close_payload(pins):
    close = _WatchedClose(**{f.name: getattr(MON_CLOSE, f.name) for f in fields(MON_CLOSE)})
    object.__setattr__(close, "_armed", True)
    rows = _Once((close, MON_OPEN))
    rows.reads = 0
    got = _reconcile(pins, _freeze(pins).sha256, MON_OPEN.event_at, rows)
    assert _trace(got) == (MISSING, _expected()[1], MISSING)
    assert rows.reads == 1


def test_outcome_bound_is_inclusive_only_when_the_selected_anchor_has_due_slots(pins):
    h = _freeze(pins).sha256
    tape = (MON_OPEN,) * 8192
    assert _trace(_reconcile(pins, h, MON_OPEN.event_at, tape)) == (
        MISSING,
        _expected()[1],
        MISSING,
    )
    for bad in ((*tape, MON_OPEN), [None], object()):
        with pytest.raises(ValueError):
            _reconcile(pins, h, MON_OPEN.event_at, bad)
    # Out-of-scope tape even beyond the limit is not accessed prematurely.
    assert _trace(_reconcile(pins, h, VAL1.cutoff, (*tape, MON_OPEN))) == (MISSING,) * 3


def test_replay_never_reenters_raw_feature_scaler_neighbor_or_issuance_paths(pins, monkeypatch):
    # The three pins were produced through real S59/S60 above. From this point on
    # a fresh scorer only has receipts plus this Monday's two price facts.
    import sys
    from types import FunctionType

    blocked = {
        "issue_weekly_daily_comparison",
        "freeze_weekly_daily_issue",
        "predict_weekly_daily_knn",
        "prepare_weekly_daily_scaling",
        "build_weekly_daily_feature_fold",
        "build_weekly_daily_returns",
        "build_weekly_cumulative_return",
    }
    seen = set()

    def reject(*args, **kwargs):
        raise AssertionError("re-entered training or raw feature reconstruction")

    # Catch both definition-site calls and existing from-import aliases.
    for mod_name, mod in tuple(sys.modules.items()):
        if not mod_name.startswith("autoaxe.domain.") or mod is None:
            continue
        for name, fn in tuple(vars(mod).items()):
            if isinstance(fn, FunctionType) and fn.__name__ in blocked:
                seen.add(fn.__name__)
                monkeypatch.setattr(mod, name, reject)
    assert seen == blocked
    stage = _freeze(pins)
    assert (
        _trace(_reconcile(pins, stage.sha256, MON_CLOSE.event_at, (MON_OPEN, MON_CLOSE)))
        == _expected()
    )


def test_actual_short_friday_ends_at_1800z_even_when_the_holiday_week_vector_is_dropped():
    end = datetime(2026, 11, 27, 18, tzinfo=UTC)
    w = replace(WINDOW, fit_at=end - timedelta(days=1), validation_end=end + timedelta(days=7))
    plan = replace(DEVELOPMENT, holdout_start=end + timedelta(days=14), windows=(w,))
    for cutoff in (end - US, end, end + US):
        a = WeeklyAnchor(end.date(), cutoff)
        receipts = tuple(_pin(t, anchors=(a,), rows=(), plan=plan) for t in TARGETS)
        if cutoff < end:
            with pytest.raises(ValueError):
                _freeze(receipts, a)
        else:
            s = _freeze(receipts, a)
            assert json.loads(s.payload)["cutoff"] == _utc(cutoff)
            assert (
                _trace(_reconcile(receipts, s.sha256, cutoff, _UnreadableTape(), a))
                == (DROPPED,) * 3
            )

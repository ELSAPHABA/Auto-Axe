"""Synthetic pooled matched scores over distinct, independently pinned daily issues."""

import json
from collections.abc import Sequence
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import ROUND_UP, Decimal, Inexact, localcontext
from fractions import Fraction

import pytest
from test_phase4_weekly_correlation import US
from test_phase4_weekly_daily_issue_artifact import GOLDEN, _replay, _utc
from test_phase4_weekly_daily_knn import _price_path, _tape
from test_phase4_weekly_daily_model_compare import _counts, _metrics, _score
from test_phase4_weekly_dataset import _json, _sha
from test_phase4_weekly_research import SERIES

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_daily_comparison import issue_weekly_daily_comparison
from autoaxe.domain.weekly_daily_issue_artifact import freeze_weekly_daily_issue
from autoaxe.domain.weekly_daily_pooled_score import (
    PinnedWeeklyDailyIssue,
    score_pooled_weekly_daily_issues,
)
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

D = Decimal
F = Fraction
XY = ((0, 0), (0, 1), (20, 0), (40, 1), (8, 3), (0, 0), (20, 0), (40, 1), (8, 3))
RAW, AA, _ = _tape(
    [_price_path((x, y, 0, 0, 0)) for x, y in XY],
    4,
    (False, True, False, True, False, False, False, True, False),
)
# The first validation window ends exactly when the second window fits.
WA = BaselineWindow(AA[4].cutoff, AA[5].cutoff)
WB = BaselineWindow(AA[5].cutoff, AA[8].cutoff)
HOLD = AA[8].cutoff + timedelta(days=28)
CUT = HOLD - US
EVIDENCE = tuple(q for i, q in enumerate(RAW) if i // 8 < 4 or i % 8 < 6)
A = AA[:5]
B = (*AA[:3], *AA[5:8])
OUTCOMES = tuple(RAW[8 * j + 6] for j in range(4, 8))


def _issue(anchors, window, *, rows=EVIDENCE, series=SERIES, target="MONDAY_GAP", hold=HOLD):
    return issue_weekly_daily_comparison(
        series_id=series,
        target=target,
        plan=DevelopmentPlan(hold, (window,)),
        anchors=anchors,
        rows=rows,
    )


def _pin(issued):
    stage = freeze_weekly_daily_issue(issue=issued)
    return PinnedWeeklyDailyIssue(payload=stage.payload, trusted_sha256=stage.sha256)


def _pool(issues, rows=OUTCOMES, cut=CUT):
    return score_pooled_weekly_daily_issues(issues=issues, score_at=cut, rows=rows)


@pytest.fixture(scope="module")
def pair():
    a, b = _issue(A, WA), _issue(B, WB)
    return a, b, (_pin(a), _pin(b))


class NoOutcomeRead(Sequence):
    def __len__(self):
        raise AssertionError("invalid pool consulted outcome size")

    def __getitem__(self, key):
        raise AssertionError("invalid pool tried to read an outcome")

    def __iter__(self):
        raise AssertionError("invalid pool opened an outcome tape")


class Once(Sequence):
    def __init__(self, values):
        self.values = values
        self.passes = 0

    def __len__(self):
        return len(self.values)

    def __getitem__(self, index):
        return self.values[index]

    def __iter__(self):
        self.passes += 1
        if self.passes > 1:
            raise AssertionError("pooled scorer reopened a caller-owned tape")
        return iter(self.values)


def test_recompute_over_one_plus_three_scored_weeks_not_over_fold_averages(pair):
    a, b, pins = pair
    r = _pool(pins)
    assert (r.series_id, r.target, r.basis, r.holdout_start, r.score_at) == (
        SERIES,
        "MONDAY_GAP",
        (SERIES, "USD", "split", "v1"),
        HOLD,
        CUT,
    )
    assert r.fold_pins == tuple(p.trusted_sha256 for p in pins)
    assert r.fold_scores == (_score(a, OUTCOMES, CUT), _score(b, OUTCOMES, CUT))
    assert _counts(r) == (4, 0, 0, 0, 0, 4, 0, 4)
    a0, b0 = r.fold_scores
    assert (a0.scored_count, b0.scored_count) == (1, 3)
    _metrics(a0.baseline, F(1, 4), F(1))
    _metrics(a0.knn, F(4, 9), F(0))
    _metrics(b0.baseline, F(2, 9), F(2, 3))
    _metrics(b0.knn, F(2, 9), F(2, 3))
    _metrics(r.baseline, F(11, 48), F(3, 4))
    _metrics(r.knn, F(5, 18), F(1, 2))
    assert r.baseline.brier_exact != (a0.baseline.brier_exact + b0.baseline.brier_exact) / 2
    assert r.knn.accuracy_exact != (a0.knn.accuracy_exact + b0.knn.accuracy_exact) / 2
    # Even correctly WEIGHTED displayed fold values cannot recover exact rational loss.
    assert r.knn.brier_exact != (F(a0.knn.brier) + 3 * F(b0.knn.brier)) / 4
    with pytest.raises(FrozenInstanceError):
        r.scored_count = 99


@pytest.mark.parametrize("later_n", [0, 2])
def test_all_five_statuses_remain_distinct_on_the_same_mixed_support(later_n):
    wa = BaselineWindow(AA[4].cutoff, AA[7].cutoff)
    wb = BaselineWindow(AA[7].cutoff, AA[8].cutoff + US)
    rows = tuple(
        q for q in EVIDENCE if q is not RAW[6 * 8 + 3]
    )  # Missing Wednesday in earlier fold.
    a = _issue(AA[:7], wa, rows=rows)
    b = _issue((*AA[:later_n], *AA[7:9]), wb, rows=rows)
    cut = AA[7].cutoff + US
    # First week's actual is known, second has no supplied outcome; the third's
    # contradictory outcome is ignored because its feature was dropped.
    o4, o5, o6, o7 = OUTCOMES
    outcomes = (
        o4,
        o6,
        replace(o6, ref="ignored-drop-conflict"),
        o7,
        replace(o7, ref="ignored-abstain"),
    )
    r = _pool((_pin(a), _pin(b)), outcomes, cut)
    assert r.fold_scores == (_score(a, outcomes, cut), _score(b, outcomes, cut))
    assert _counts(r) == (5, 1, 1, int(later_n == 0), 1, 2, 1, 1)
    assert [item.status for one in r.fold_scores for item in one.rows] == [
        "SCORED",
        "UNRESOLVED",
        "FEATURE_DROPPED",
        "ABSTAINED",
        "NOT_YET_ISSUED",
    ]
    abstained, future = r.fold_scores[1].rows
    assert abstained.baseline_probability_exact == (None if not later_n else F(1, 2))
    assert future.label is future.baseline_probability_exact is future.knn_probability_exact is None
    _metrics(r.baseline, F(1, 4), F(1))
    _metrics(r.knn, F(4, 9), F(0))


def test_zero_common_support_with_four_paired_pending_weeks_is_not_a_zero_score(pair):
    a, b, pins = pair
    r = _pool(pins, ())
    assert _counts(r) == (4, 0, 0, 0, 0, 4, 4, 0)
    assert r.fold_scores == (_score(a, (), CUT), _score(b, (), CUT))
    _metrics(r.baseline, None, None)
    _metrics(r.knn, None, None)


def test_each_fold_sees_the_identical_one_shot_evidence_snapshot_and_never_refits(pair):
    a, b, pins = pair
    changed = replace(OUTCOMES[0], ref="revised-at-score", price=D(2) * RAW[4 * 8 + 5].price)
    rows = (changed, *OUTCOMES[1:], RAW[0], replace(RAW[0], ref="irrelevant-training-conflict"))
    supplied, outcomes = Once(pins), Once(rows)
    r = _pool(supplied, outcomes)
    assert supplied.passes == outcomes.passes == 1
    assert r.fold_scores == (_score(a, rows, CUT), _score(b, rows, CUT))
    ctrl = _pool(pins)
    assert r.fold_pins == ctrl.fold_pins and r.fold_scores[1] == ctrl.fold_scores[1]
    before, after = ctrl.fold_scores[0].rows[0], r.fold_scores[0].rows[0]
    assert (before.baseline_probability_exact, before.knn_probability_exact) == (
        after.baseline_probability_exact,
        after.knn_probability_exact,
    )
    assert before.label.up is False and after.label.up is True


def test_earlier_validation_can_train_a_later_window_and_neighbor_revision_is_per_fit(pair):
    a, _, pins = pair
    # A later fit can use the earlier validation truth as historical training;
    # validation/validation alone must be unique, not all appearances of a Friday.
    opening = RAW[1 * 8 + 6]
    late = replace(
        opening,
        revision=2,
        ref="after-first-fit",
        price=RAW[1 * 8 + 5].price,
        available_at=WA.fit_at + US,
        ingested_at=WA.fit_at + US,
    )
    raw = (*RAW, late)
    aa = _issue(A, WA, rows=raw)
    assert _pin(aa) == pins[0]
    b = _issue((*AA[:5], *AA[5:8]), WB, rows=raw)
    assert any(x.anchor == AA[4] for x in b.knn.scaling.fold.train)
    assert b.knn.scaling.fold.train[1].label.refs[-1] == late.ref
    r = _pool((pins[0], _pin(b)))
    assert r.fold_scores == (_score(a, OUTCOMES, CUT), _score(b, OUTCOMES, CUT))


@pytest.mark.parametrize(
    "kind",
    [
        "series",
        "target",
        "holdout",
        "currency",
        "adjustment",
        "generation",
        "null-later",
        "null-earlier",
        "first-valid-second-wrong-pin",
    ],
)
def test_scope_or_pin_mismatch_is_rejected_before_reading_the_score_tape(pair, kind):
    _, _, (first, second) = pair
    if kind in ("currency", "adjustment", "generation"):
        raw = tuple(replace(q, **{kind: "different"}) for q in EVIDENCE)
        second = _pin(_issue(B, WB, rows=raw))
    elif kind == "series":
        raw = tuple(replace(q, series_id="alternative") for q in EVIDENCE)
        second = _pin(_issue(B, WB, rows=raw, series="alternative"))
    elif kind == "target":
        second = _pin(_issue(B, WB, target="MONDAY_CLOSE"))
    elif kind == "holdout":
        second = _pin(_issue(B, WB, hold=HOLD + US))
    elif kind == "null-later":
        second = _pin(_issue((), WB, rows=()))
    elif kind == "null-earlier":
        first = _pin(_issue((), WA, rows=()))
    else:
        second = replace(second, trusted_sha256="a" * 64)
    with pytest.raises(ValueError):
        _pool((first, second), NoOutcomeRead())


@pytest.mark.parametrize(
    "kind", ["reverse", "overlap-no-shared-friday", "duplicate-pin", "equal-fit"]
)
def test_unsorted_overlap_or_duplicate_identity_never_sorts_or_deduplicates_the_request(pair, kind):
    _, _, (a, b) = pair
    if kind == "reverse":
        issues = (b, a)
    elif kind == "duplicate-pin":
        issues = (a, a)
    elif kind == "equal-fit":
        issues = (a, _pin(_issue(AA[:3], BaselineWindow(WA.fit_at, WB.validation_end))))
    else:
        # No common actual validation anchor, only overlapping declared intervals.
        issues = (_pin(_issue(A, replace(WA, validation_end=WB.fit_at + US))), b)
    with pytest.raises(ValueError):
        _pool(issues, NoOutcomeRead())


def test_gapped_windows_add_no_forecast_and_need_not_have_monotonic_training_counts(pair):
    a, b, (_, bpin) = pair
    gap = replace(WA, validation_end=WB.fit_at - US)
    left = _issue(A, gap)
    r = _pool((_pin(left), bpin))
    assert r.fold_scores == (_score(left, OUTCOMES, CUT), _score(b, OUTCOMES, CUT))
    assert (a.train_count, b.train_count) == (4, 3)
    assert r.validation_count == 4


@pytest.mark.parametrize("drop", [False, True])
def test_disjoint_windows_reject_the_same_friday_even_if_later_cut_is_future(drop):
    first = AA[4]
    later = WeeklyAnchor(first.friday, first.cutoff + timedelta(hours=1))
    split = first.cutoff + US
    wa = BaselineWindow(first.cutoff - timedelta(hours=1), split)
    wb = BaselineWindow(split, AA[5].cutoff)
    a = _issue((*AA[:4], first), wa)
    data = tuple(q for q in EVIDENCE if not drop or q is not RAW[4 * 8 + 3])
    b = _issue((*AA[:3], later), wb, rows=data)
    q = split + US
    assert _score(b, (), q).rows[0].status == "NOT_YET_ISSUED"
    assert _score(b, (), HOLD - US).rows[0].status == ("FEATURE_DROPPED" if drop else "UNRESOLVED")
    with pytest.raises(ValueError):
        _pool((_pin(a), _pin(b)), NoOutcomeRead(), q)


def test_common_cut_must_follow_every_fit_but_need_not_pass_the_last_validation_end(pair):
    _, _, pins = pair
    for invalid in (
        WA.fit_at,
        WB.fit_at - US,
        WB.fit_at,
        HOLD,
        HOLD + US,
        CUT.replace(tzinfo=None),
    ):
        with pytest.raises(ValueError):
            _pool(pins, NoOutcomeRead(), invalid)
    cut = WB.fit_at + US
    r = _pool(pins, OUTCOMES, cut)
    assert _counts(r) == (4, 2, 0, 0, 0, 2, 1, 1)
    assert _pool(pins, OUTCOMES, cut.astimezone(timezone(timedelta(hours=9)))) == r


def _empty_pin(fit, end, hold=HOLD):
    obj = json.loads(GOLDEN)
    obj.update(fit_at=_utc(fit), validation_end=_utc(end), holdout_start=_utc(hold))
    raw = _json(obj)
    return PinnedWeeklyDailyIssue(raw, _sha(raw))


def test_null_scope_can_match_null_scope_and_32_pinned_empty_folds_is_the_limit():
    start = WA.fit_at - timedelta(days=2)
    pins = tuple(_empty_pin(start + i * US, start + (i + 1) * US) for i in range(33))
    assert len(set(p.trusted_sha256 for p in pins)) == 33
    r = _pool(pins[:32], ())
    assert (
        r.basis is None
        and len(r.fold_scores) == 32
        and r.fold_pins == tuple(p.trusted_sha256 for p in pins[:32])
    )
    assert _counts(r) == (0, 0, 0, 0, 0, 0, 0, 0)
    _metrics(r.baseline, None, None)
    _metrics(r.knn, None, None)
    with pytest.raises(ValueError):
        _pool(pins, NoOutcomeRead())


@pytest.mark.parametrize(
    "kind",
    [
        "no-folds",
        "bytes-collection",
        "generator",
        "dict-entry",
        "dto-subclass",
        "bytearray",
        "str-payload",
        "bad-sha-type",
        "upper-sha",
        "over-8m",
    ],
)
def test_invalid_pack_and_native_scalar_types_fail_before_outcome_access(pair, kind):
    class Child(PinnedWeeklyDailyIssue):
        pass

    _, _, (a, b) = pair
    cases = {
        "no-folds": (),
        "bytes-collection": a.payload,
        "generator": iter((a, b)),
        "dict-entry": ({"payload": a.payload, "trusted_sha256": a.trusted_sha256},),
        "dto-subclass": (Child(a.payload, a.trusted_sha256),),
        "bytearray": (replace(a, payload=bytearray(a.payload)),),
        "str-payload": (replace(a, payload=a.payload.decode()),),
        "bad-sha-type": (replace(a, trusted_sha256=a.trusted_sha256.encode()),),
        "upper-sha": (replace(a, trusted_sha256=a.trusted_sha256.upper()),),
    }
    bad = (replace(a, payload=b"x" * (8 * 1024 * 1024 + 1)),) if kind == "over-8m" else cases[kind]
    with pytest.raises(ValueError):
        _pool(bad, NoOutcomeRead())


def test_no_paired_outcome_still_enforces_real_tape_limit_and_type():
    pin = _empty_pin(WA.fit_at, WA.validation_end)
    assert _pool((pin,), (OUTCOMES[0],) * 8192).scored_count == 0
    with pytest.raises(ValueError):
        _pool((pin,), (OUTCOMES[0],) * 8193)
    with pytest.raises(ValueError):
        _pool((pin,), (object(),))


def _historical_drops(start, n):
    # Synthetic evidence-absent Fridays outside the pinned calendar years. Each
    # of these is an authentic individually admissible S60 FEATURE_DROPPED row.
    stamps = [datetime.combine(start + timedelta(weeks=i), time(20), tzinfo=UTC) for i in range(n)]
    end = stamps[-1] + timedelta(days=7)
    aa = tuple(WeeklyAnchor(s.date(), s) for s in stamps)
    return _pin(_issue(aa, BaselineWindow(stamps[0], end), rows=(), hold=HOLD))


def test_all_validation_fridays_count_towards_4096_even_when_none_were_feature_eligible():
    start = date(1920, 1, 2)
    pins = tuple(_historical_drops(start + timedelta(weeks=1024 * j), 1024) for j in range(4))
    extra = _historical_drops(start + timedelta(weeks=4096), 1)
    ok = _pool(pins, ())
    assert _counts(ok) == (4096, 0, 4096, 0, 0, 0, 0, 0)
    assert ok.basis is None and [s.validation_count for s in ok.fold_scores] == [1024] * 4
    with pytest.raises(ValueError):
        _pool((*pins, extra), NoOutcomeRead())


def test_pooled_decimal_rendering_respects_caller_precision_and_flags(pair):
    _, _, pins = pair
    ref = _pool(pins)
    with localcontext() as c:
        c.prec, c.rounding = 3, ROUND_UP
        c.traps[Inexact] = True
        c.clear_flags()
        c.flags[Inexact] = True
        state = (dict(c.flags), dict(c.traps), c.prec, c.rounding)
        assert _pool(pins) == ref
        assert state == (dict(c.flags), dict(c.traps), c.prec, c.rounding)


def test_four_exactly_8_mib_pins_work_but_an_aggregate_one_byte_larger_is_rejected():
    # A wire-domain boundary, not a claim that the reported neighbors were
    # obtained from a raw market dataset. All five individual receipts parse,
    # cover distinct windows and share a valid scope. No control-character padding.
    cap = 8 * 1024 * 1024
    days = []
    day = date(2024, 1, 12)
    while len(days) < 183 and day <= date(2028, 12, 28):
        sessions = [bounds(day + timedelta(days=i), XNYS_VERSION) for i in (-4, -3, -2, -1, 0, 3)]
        if all(sessions):
            days.append((day, sessions[4][1], sessions[5][0]))
        day += timedelta(days=7)
    assert len(days) == 183
    train, valid = days[:3], days[3:]
    last = valid[-1][1] + US
    hold = last + timedelta(days=21)
    cut = hold - US

    def padded(label):
        return label + "x" * (4096 - len(label))

    basis = [SERIES, padded("currency"), padded("adjustment"), padded("generation")]
    # Consecutive integers yield a reduced, nonnegative 32768-bit distance.
    encoded = [format(v, "x") for v in ((1 << 32767) + 1, 1 << 32767)]
    voters = []
    for i, (d, stamp, opening) in enumerate(train):
        refs = [padded(f"T{i}-fix-{j}") for j in range(6)]
        voters.append(
            dict(
                friday=d.isoformat(),
                cutoff=_utc(stamp),
                feature_refs=refs,
                label_refs=[refs[-1], padded(f"T{i}-open")],
                known_at=_utc(opening),
                up=(i == 1),
                distance_squared=encoded,
            )
        )

    def header(first, end):
        obj = json.loads(GOLDEN)
        obj.update(
            basis=basis,
            train_count=3,
            up_count=1,
            fit_at=_utc(first),
            validation_end=_utc(end),
            holdout_start=_utc(hold),
        )
        return obj

    def size_to(obj, wanted):
        remaining = len(_json(obj)) - wanted
        assert remaining >= 0
        for row in obj["rows"]:
            for j in range(5):  # Only shorten unconstrained nonterminal validation references.
                refs = row["feature_refs"]
                count = min(remaining, len(refs[j]) - 20)
                if count:
                    refs[j] = refs[j][:-count]
                    remaining -= count
            if not remaining:
                break
        assert remaining == 0
        packed = _json(obj)
        assert len(packed) == wanted
        return PinnedWeeklyDailyIssue(packed, _sha(packed))

    pins = []
    first_doc = None
    for i in range(4):
        group = valid[45 * i : 45 * (i + 1)]
        end = valid[45 * (i + 1)][1] if i < 3 else last
        obj = header(group[0][1], end)
        for d, stamp, _ in group:
            at = _utc(stamp)
            refs = [padded(f"V{d}-fix-{j}") for j in range(6)]
            q = dict(
                series_id=SERIES,
                ref=refs[-1],
                revision=1,
                event_at=at,
                available_at=at,
                ingested_at=at,
                price="1",
                currency=basis[1],
                adjustment=basis[2],
                generation=basis[3],
                final=True,
            )
            obj["rows"].append(
                dict(
                    friday=d.isoformat(),
                    cutoff=at,
                    feature_refs=refs,
                    friday_fix=q,
                    neighbors=voters,
                    status="ISSUED",
                    reason=None,
                )
            )
        pins.append(size_to(obj, cap))
        if i == 0:
            first_doc = obj
    good = _pool(pins, (), cut)
    assert _counts(good) == (180, 0, 0, 0, 0, 180, 180, 0)
    assert sum(len(p.payload) for p in pins) == 33_554_432
    small = _json(header(last, last + timedelta(days=1)))
    extra = PinnedWeeklyDailyIssue(small, _sha(small))
    smaller = size_to(first_doc, cap - len(small) + 1)
    assert _replay(smaller.payload, (), cut, smaller.trusted_sha256).validation_count == 45
    assert _replay(extra.payload, (), cut, extra.trusted_sha256).validation_count == 0
    over = (smaller, *pins[1:], extra)
    assert sum(len(p.payload) for p in over) == 33_554_433
    with pytest.raises(ValueError):
        _pool(over, NoOutcomeRead(), cut)

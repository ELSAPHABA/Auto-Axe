"""Auditable fixed-seed samples of historical weekly up-frequency, never a forecast."""

import random
from dataclasses import FrozenInstanceError, fields, replace
from datetime import timedelta, timezone
from decimal import ROUND_UP, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction

import pytest
from test_phase4_weekly_correlation import ANCHORS, FIT, HOLD, SERIES, US, _fix, _t

from autoaxe.domain import weekly_block_bootstrap as bootstrap
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_block_bootstrap import (
    SyntheticBlockBootstrapPlan,
    summarize_development_block_bootstrap,
)
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_holdout import DevelopmentPlan

D = Decimal
# Includes the week of the spring clock change (NY Friday closes seven
# local dates apart but only 167 UTC hours from 2026-03-06 to 2026-03-13).
WEEKS = (*ANCHORS, WeeklyAnchor(FIT.date(), FIT))
FINAL = _t("2026-04-17", "20:00")
PLAN = DevelopmentPlan(FINAL, (BaselineWindow(HOLD, FINAL),))
SAMPLE = SyntheticBlockBootstrapPlan(2, 20, 0, ANCHORS[0].cutoff - US)
OPENS = (
    _t("2026-03-02", "14:30"),
    _t("2026-03-09", "13:30"),
    _t("2026-03-16", "13:30"),
    _t("2026-03-23", "13:30"),
    _t("2026-03-30", "13:30"),
)


def _rows(returns):
    fixtures = []
    for i, up in enumerate(returns):
        fri, opening = WEEKS[i].cutoff, OPENS[i]
        fixtures.extend(
            (
                _fix(fri, 100, f"{i}-fri"),
                _fix(opening, 100, f"{i}-open"),
                _fix(opening + timedelta(hours=6, minutes=30), 100 + up, f"{i}-close"),
            )
        )
    return tuple(fixtures)


def _run(rows, sampling=SAMPLE, **changes):
    query = dict(series_id=SERIES, target="MONDAY_INTRADAY", plan=PLAN, anchors=WEEKS, rows=rows)
    return summarize_development_block_bootstrap(sampling=sampling, **(query | changes))


def _obs(result):
    mark = result.observed
    return mark.n, mark.up_count, mark.exact_rate, mark.rate


def test_all_generated_draws_match_pinned_stream_and_do_not_advance_global_random_state():
    # For [up,up,flat,down] the 3 overlapping adjacent blocks have up-counts
    # [2,1,0]. With seed 0 the first block-index pairs are (1,1),(0,1),(2,1).
    raw = _rows((6, 2, 0, -1))
    before = random.getstate()
    actual = _run(raw)
    assert random.getstate() == before
    assert (
        actual.series_id,
        actual.target,
        actual.window,
        actual.holdout_start,
        actual.sampling,
    ) == (
        SERIES,
        "MONDAY_INTRADAY",
        PLAN.windows[0],
        FINAL,
        SAMPLE,
    )
    assert _obs(actual) == (4, 2, Fraction(1, 2), D(".5"))
    assert (actual.eligible_blocks, actual.covered_weeks, actual.reason) == (3, 4, None)
    assert actual.replicate_up_counts == (
        2,
        3,
        1,
        2,
        2,
        2,
        2,
        3,
        2,
        1,
        0,
        3,
        2,
        2,
        2,
        2,
        2,
        1,
        2,
        1,
    )
    assert (actual.lower, actual.upper) == (Fraction(0), Fraction(3, 4))
    changed = _run(raw, replace(SAMPLE, seed=7))
    assert changed.replicate_up_counts == (
        3,
        1,
        4,
        2,
        1,
        2,
        4,
        3,
        3,
        4,
        1,
        2,
        4,
        0,
        2,
        0,
        3,
        4,
        2,
        2,
    )
    assert changed.observed == actual.observed
    assert _run(raw[::-1], anchors=WEEKS[::-1]) == actual


def test_last_block_is_truncated_to_chronological_prefix_not_dropped_reversed_or_wrapped():
    # n=5, L=3: completed first block and only first TWO rows of second.
    # Blocks [1,0,0], [0,0,1], [0,1,1], so the full counts are [1,1,2],
    # but the final prefix counts are [1,0,1].
    result = _run(_rows((4, 0, -2, 7, 3)), replace(SAMPLE, block_length=3, seed=17))
    assert (result.eligible_blocks, result.covered_weeks, result.reason) == (3, 5, None)
    assert result.replicate_up_counts == (
        2,
        1,
        2,
        3,
        3,
        2,
        2,
        2,
        1,
        2,
        3,
        2,
        2,
        2,
        2,
        3,
        3,
        1,
        3,
        3,
    )
    assert _obs(result) == (5, 3, Fraction(3, 5), D(".6"))
    assert (result.lower, result.upper) == (Fraction(1, 5), Fraction(3, 5))


def test_fixed_percentiles_use_one_based_nearest_ranks_and_exact_fractions_no_interpolation():
    result = _run(_rows((4, 2, 0, -1)), replace(SAMPLE, replicates=41, seed=276))
    ordered = sorted(result.replicate_up_counts)
    assert [ordered.count(i) for i in range(5)] == [1, 10, 12, 17, 1]
    # Rank ceil(41/40)=2 and ceil(39*41/40)=40, whereas min/max would be 0/1.
    assert (result.lower, result.upper) == (Fraction(1, 4), Fraction(3, 4))
    assert type(result.lower) is type(result.upper) is Fraction


def test_missing_middle_week_splits_candidate_starts_without_bridging_blocks():
    raw = _rows((1, 2, 9, -1, 0))
    # Middle week still has a Friday and Monday open but no usable Monday close.
    without_middle_target = raw[:8] + raw[9:]
    result = _run(without_middle_target, replace(SAMPLE, replicates=150, seed=7))
    assert (result.eligible_blocks, result.covered_weeks, result.reason) == (2, 4, None)
    assert _obs(result) == (4, 2, Fraction(1, 2), D(".5"))
    # Only AB (two ups) and DE (no ups) can be drawn. A fake bridge BD would
    # create odd replicate counts. Gaps BETWEEN independent draws are allowed.
    assert set(result.replicate_up_counts) == {0, 2, 4}
    assert _run(raw[:6] + raw[9:], result.sampling, anchors=WEEKS[:2] + WEEKS[3:]) == result


@pytest.mark.parametrize(
    ("keep", "reason", "blocks", "covered", "n", "up"),
    [
        ((), "insufficient_weeks", 0, 0, 0, 0),
        ((0,), "insufficient_weeks", 0, 0, 1, 0),
        ((0, 1), "insufficient_blocks", 1, 2, 2, 0),
        ((0, 2), "uncovered_weeks", 0, 0, 2, 0),
        ((0, 1, 3), "uncovered_weeks", 1, 2, 3, 1),
    ],
    ids=("empty", "single", "only-one-block", "no-adjacent-pair", "orphan-is-only-up"),
)
def test_support_failure_keeps_all_mature_observations_not_just_resamplable_rows(
    keep, reason, blocks, covered, n, up
):
    raw = _rows((0, -2, 0, 3))
    rows = tuple(p for i in keep for p in raw[3 * i : 3 * i + 3])
    r = _run(rows)
    assert (r.reason, r.eligible_blocks, r.covered_weeks) == (reason, blocks, covered)
    assert (r.observed.n, r.observed.up_count, r.observed.exact_rate) == (
        n,
        up,
        Fraction(up, n) if n else None,
    )
    assert (r.replicate_up_counts, r.lower, r.upper) == ((), None, None)


@pytest.mark.parametrize(
    ("values", "n_up"), [((0, 0, 0, 0), 0), ((-1, -2, -3, -4), 0), ((1, 2, 3, 4), 4)]
)
def test_constant_supported_cohort_has_degenerate_but_defined_distribution(values, n_up):
    r = _run(_rows(values))
    assert r.reason is None
    assert r.replicate_up_counts == (n_up,) * 20
    assert (r.lower, r.upper) == (Fraction(n_up, 4), Fraction(n_up, 4))


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_target_maturity_at_fit_changes_only_its_own_support_and_block_starts(clock):
    raw = list(_rows((1, 2, 3, 4, 5)))
    raw[8] = replace(raw[8], **{clock: HOLD})
    late = _run(tuple(raw))
    assert (late.observed.n, late.eligible_blocks, late.covered_weeks) == (4, 2, 4)
    assert _run(tuple(raw), target="MONDAY_GAP").observed.n == 5
    raw[8] = replace(raw[8], **{clock: HOLD - US})
    early = _run(tuple(raw))
    assert (early.observed.n, early.eligible_blocks, early.covered_weeks) == (5, 4, 5)


def test_held_out_conflicting_anchors_and_revisions_cannot_change_observed_or_drawn_data():
    raw = _rows((0, 1, 2, -1, 3))
    val = WeeklyAnchor(HOLD.date(), HOLD)
    held = WeeklyAnchor(FINAL.date(), FINAL)
    junk = (
        _fix(HOLD, 1, "v-a"),
        _fix(HOLD, 99999, "v-b"),
        _fix(FINAL, 1, "h-a"),
        _fix(FINAL, 99999, "h-b"),
        replace(raw[2], ingested_at=FINAL, revision=2, price=D(1)),
    )
    assert _run(junk + raw, anchors=(*WEEKS, val, val, held, held)) == _run(raw)


def test_sampling_declaration_precedes_fit_and_first_admitted_event_not_delayed_anchor():
    raw = _rows((0, 1, 2, -1))
    first = WEEKS[0]
    delayed = replace(first, cutoff=first.cutoff + timedelta(seconds=2))
    for t in (first.cutoff, first.cutoff + US):
        with pytest.raises(ValueError):
            _run(raw, replace(SAMPLE, declared_at=t), anchors=(delayed, *WEEKS[1:]))
    # With no mature Monday outcome, week 1 sets no declaration deadline.
    others = raw[:2] + raw[3:]
    result = _run(others, replace(SAMPLE, declared_at=first.cutoff + US))
    assert result.observed.n == 3 and result.reason is None
    for t in (HOLD, HOLD + US):
        with pytest.raises(ValueError):
            _run((), replace(SAMPLE, declared_at=t))
    assert _run((), replace(SAMPLE, declared_at=HOLD - US)).reason == "insufficient_weeks"


@pytest.mark.parametrize(
    "changes",
    [
        {"block_length": 1},
        {"block_length": 53},
        {"block_length": True},
        {"replicates": 19},
        {"replicates": 1025},
        {"replicates": 20.0},
        {"seed": -1},
        {"seed": 2**32},
        {"seed": False},
        {"declared_at": SAMPLE.declared_at.replace(tzinfo=None)},
    ],
)
def test_invalid_sampling_request_requires_rejection_even_on_empty_observations(changes):
    with pytest.raises(ValueError):
        _run((), replace(SAMPLE, **changes))


def test_supported_parameter_ends_and_utc_equivalent_declaration():
    raw = _rows((0, 1, 0, 1))
    local = timezone(timedelta(hours=5, minutes=45))
    alias = replace(SAMPLE, declared_at=SAMPLE.declared_at.astimezone(local))
    assert _run(raw, alias) == _run(raw)
    assert _run(raw, alias).sampling.declared_at.utcoffset() == timedelta(0)
    largest = replace(SAMPLE, block_length=52, replicates=1024, seed=2**32 - 1)
    unsupported = _run(raw, largest)
    assert unsupported.reason == "insufficient_weeks"
    rendered = _run(raw, replace(largest, block_length=2))
    assert len(rendered.replicate_up_counts) == 1024


def test_oversized_admitted_cohort_guard_at_unit_boundary(monkeypatch):
    # The pinned 2024..2028 XNYS calendar cannot provide 1025 unique historical
    # Fridays. Exercise only the bootstrap's own bound, not calendar admission.
    def oversized(**kwargs):
        return PLAN.windows[0], (None,) * 1025, (), ()

    monkeypatch.setattr(bootstrap, "_development_pairs", oversized)
    with pytest.raises(ValueError, match="cohort bound"):
        _run(())


def test_three_week_rate_preserves_decimal_context_and_performs_no_external_io(monkeypatch):
    raw = _rows((1, 0, -1))

    def no_effect(*args, **kwargs):
        pytest.fail("external I/O in synthetic bootstrap")

    with localcontext() as context, monkeypatch.context() as guard:
        context.prec, context.rounding = 2, ROUND_UP
        context.traps[Inexact] = context.traps[Rounded] = True
        context.flags[Inexact] = True
        before = (dict(context.flags), dict(context.traps))
        for name in ("builtins.open", "socket.socket", "subprocess.Popen"):
            guard.setattr(name, no_effect)
        output = _run(raw)
        assert (dict(context.flags), dict(context.traps)) == before
    assert output.observed.exact_rate == Fraction(1, 3)
    assert output.observed.rate == D("0.3333333333333333333333333333333333")
    assert tuple(f.name for f in fields(output)) == (
        "series_id",
        "target",
        "window",
        "holdout_start",
        "sampling",
        "observed",
        "eligible_blocks",
        "covered_weeks",
        "replicate_up_counts",
        "lower",
        "upper",
        "reason",
    )
    assert type(output.replicate_up_counts) is tuple
    with pytest.raises(FrozenInstanceError):
        output.reason = "insufficient_weeks"

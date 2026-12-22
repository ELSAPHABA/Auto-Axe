"""Five Friday-known adjacent close changes; use synthetic prices, never substituted days."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import timedelta, timezone
from decimal import ROUND_HALF_EVEN, ROUND_UP, Context, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from math import prod

import pytest
from test_phase4_weekly_correlation import US, _t
from test_phase4_weekly_research import SERIES, fix

from autoaxe.domain.weekly_cumulative_return import build_weekly_cumulative_return
from autoaxe.domain.weekly_daily_returns import build_weekly_daily_returns
from autoaxe.domain.weekly_fold import WeeklyAnchor

D = Decimal
DATES = ("2026-03-09", "2026-03-10", "2026-03-11", "2026-03-12", "2026-03-13")
STAMPS = (_t("2026-03-06", "21:00"), *(_t(day, "20:00") for day in DATES))
ANCHOR = WeeklyAnchor(STAMPS[-1].date(), STAMPS[-1])
PRICES = (100, 110, 99, 99, 90, 108)


def _raw(prices=PRICES, stamps=STAMPS):
    return tuple(
        fix(f"close-{i}", at, str(price))
        for i, (at, price) in enumerate(zip(stamps, prices, strict=True))
    )


def _run(raw, anchor=ANCHOR):
    return build_weekly_daily_returns(series_id=SERIES, anchor=anchor, rows=raw)


def _weekly(raw, anchor=ANCHOR):
    return build_weekly_cumulative_return(series_id=SERIES, anchor=anchor, rows=raw)


def _d34(r):
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        return D(r.numerator) / D(r.denominator)


def _pair(leg, head, tail):
    assert leg.prior_fix == head and leg.current_fix == tail
    assert (leg.prior_close_at, leg.current_close_at) == (head.event_at, tail.event_at)
    want = (Fraction(tail.price) - Fraction(head.price)) / Fraction(head.price)
    assert (leg.status, leg.reason) == ("AVAILABLE", None)
    assert type(leg.return_exact) is Fraction and type(leg.return_ratio) is D
    assert (leg.return_exact, leg.return_ratio) == (want, _d34(want))
    return want


def test_five_consecutive_unitless_changes_exactly_compound_without_adding_their_rates():
    raw = _raw()
    r = _run(raw)
    assert r.weekly == _weekly(raw) and len(r.days) == 5
    assert tuple(e.day.isoformat() for e in r.days) == DATES
    pieces = tuple(_pair(e, raw[i], raw[i + 1]) for i, e in enumerate(r.days))
    assert pieces == (
        Fraction(1, 10),
        Fraction(-1, 10),
        Fraction(0),
        Fraction(-1, 11),
        Fraction(1, 5),
    )
    assert (
        r.compounded_return_exact
        == prod(1 + x for x in pieces) - 1
        == r.weekly.return_exact
        == Fraction(2, 25)
    )
    assert sum(pieces) != r.compounded_return_exact
    assert r.days[2].return_ratio == D(0)  # Known flat return, not unknown or excluded.


@pytest.mark.parametrize(
    "prices",
    [
        (7, 11, 13, 17, 19, 23),
        (3, 10**35 + 8, 101, 3, 101, 3),
        ("1E-128", "1E+128", "1E-128", "1E+128", "1E-128", "1E+128"),
        (13, 13, 13, 13, 13, 13),
    ],
)
def test_compounding_uses_original_fraction_values_including_rounded_minus_one_or_zero(prices):
    raw = _raw(prices)
    with localcontext() as caller:
        caller.prec = 4
        caller.rounding = ROUND_UP
        caller.clear_flags()
        caller.traps[Inexact] = caller.traps[Rounded] = True
        caller.flags[Rounded] = True
        before = (dict(caller.flags), dict(caller.traps), caller.prec, caller.rounding)
        r = _run(raw)
        assert before == (dict(caller.flags), dict(caller.traps), caller.prec, caller.rounding)
    want = Fraction(raw[-1].price) / Fraction(raw[0].price) - 1
    pieces = [_pair(e, raw[i], raw[i + 1]) for i, e in enumerate(r.days)]
    assert (
        r.compounded_return_exact
        == prod(1 + x for x in pieces) - 1
        == r.weekly.return_exact
        == want
    )
    if prices[0] == "1E-128":
        assert r.days[1].return_ratio == D(-1) and r.days[1].return_exact > -1
        assert prod(1 + Fraction(e.return_ratio) for e in r.days) - 1 != want


@pytest.mark.parametrize(
    "index", range(6), ids=["prior", "monday", "tuesday", "wednesday", "thursday", "friday"]
)
def test_missing_close_invalidates_only_adjacent_legs_even_with_nearby_prices(
    index,
):
    raw = _raw()
    missing = raw[index]
    earlier = replace(missing, event_at=missing.event_at - US, ref="neighbor-wrong", price=D(25))
    foreign = replace(missing, series_id="another-series", ref="foreign")
    actual = (*raw[:index], *raw[index + 1 :], earlier, foreign)
    r = _run(actual)
    assert r.weekly == _weekly(actual)
    for i, e in enumerate(r.days):
        assert (e.prior_close_at, e.current_close_at) == (raw[i].event_at, raw[i + 1].event_at)
        if i == index:
            assert (e.status, e.reason, e.prior_fix, e.current_fix) == (
                "UNKNOWN",
                "prior_close_unavailable",
                None,
                raw[i + 1],
            )
        elif i + 1 == index:
            assert (e.status, e.reason, e.prior_fix, e.current_fix) == (
                "UNKNOWN",
                "current_close_unavailable",
                raw[i],
                None,
            )
        else:
            _pair(e, raw[i], raw[i + 1])
            continue
        assert e.return_exact is e.return_ratio is None
    assert r.compounded_return_exact is None
    assert r.weekly.return_exact == (None if index in (0, 5) else Fraction(2, 25))


def test_multiple_missing_closes_or_empty_tape_still_report_the_five_scheduled_pairs():
    raw = _raw()
    r = _run(())
    assert tuple(e.reason for e in r.days) == ("both_closes_unavailable",) * 5
    assert tuple((e.prior_close_at, e.current_close_at) for e in r.days) == tuple(
        (raw[i].event_at, raw[i + 1].event_at) for i in range(5)
    )
    assert r.weekly.reason == "both_closes_unavailable"
    assert r.compounded_return_exact is None
    # Prior close and Friday alone suffice for S54. There is still NO valid daily pair.
    only = _run((raw[0], raw[-1]))
    assert only.weekly.return_exact == Fraction(2, 25) and only.compounded_return_exact is None
    assert [e.reason for e in only.days] == [
        "current_close_unavailable",
        *(["both_closes_unavailable"] * 3),
        "prior_close_unavailable",
    ]


@pytest.mark.parametrize(
    ("prior_day", "prior_h", "mon", "close_h", "phantom_h"),
    [
        ("2026-04-02", "20:00", "2026-04-06", "20:00", "21:00"),
        ("2026-11-27", "18:00", "2026-11-30", "21:00", "21:00"),
        ("2026-10-30", "20:00", "2026-11-02", "21:00", "21:00"),
    ],
)
def test_monday_binds_last_scheduled_previous_week_close_including_holiday_and_early_close(
    prior_day, prior_h, mon, close_h, phantom_h
):
    prior = _t(prior_day, prior_h)
    monday = _t(mon, close_h)
    stamps = (prior, *(monday + timedelta(days=i) for i in range(5)))
    raw = _raw(stamps=stamps)
    anchor = WeeklyAnchor(stamps[-1].date(), stamps[-1])
    phantom = fix("not-the-prior-RTH-end", _t(prior_day, phantom_h), "70")
    no_prior = _run((phantom, *raw[1:]), anchor)
    assert (
        no_prior.days[0].reason,
        no_prior.days[0].prior_close_at,
        no_prior.days[0].prior_fix,
    ) == ("prior_close_unavailable", prior, None)
    assert all(e.status == "AVAILABLE" for e in no_prior.days[1:])
    r = _run((*raw, phantom), anchor)
    assert _pair(r.days[0], raw[0], raw[1]) == Fraction(1, 10)
    assert [e.current_close_at for e in r.days] == list(stamps[1:])
    assert r.compounded_return_exact == r.weekly.return_exact == Fraction(2, 25)


@pytest.mark.parametrize("basis", ["currency", "adjustment", "generation"])
def test_a_coherent_two_day_basis_island_remains_valid_but_disables_whole_path_compounding(basis):
    raw = list(_raw())
    raw[2] = replace(raw[2], **{basis: "other"})
    raw[3] = replace(raw[3], **{basis: "other"})
    r = _run(raw)
    assert r.weekly == _weekly(raw) and r.weekly.return_exact == Fraction(2, 25)
    assert [e.status for e in r.days] == [
        "AVAILABLE",
        "UNKNOWN",
        "AVAILABLE",
        "UNKNOWN",
        "AVAILABLE",
    ]
    for i in (1, 3):
        e = r.days[i]
        assert (e.reason, e.prior_fix, e.current_fix, e.return_exact, e.return_ratio) == (
            "price_basis_mismatch",
            raw[i],
            raw[i + 1],
            None,
            None,
        )
    _pair(r.days[2], raw[2], raw[3])
    assert r.days[2].return_exact == 0 and r.compounded_return_exact is None


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_single_friday_knowledge_cut_changes_both_uses_of_a_revised_midweek_fix_and_nothing_else(
    clock,
):
    raw = _raw()
    cut = ANCHOR.cutoff + timedelta(seconds=5)
    withdrawal = cut + timedelta(seconds=1)
    corrected = replace(raw[3], ref="revised-wed", price=D(120), revision=2, **{clock: cut})
    invalid = replace(
        raw[3], ref="nonfinal-wed", price=D(111), revision=3, final=False, **{clock: withdrawal}
    )
    tape = (invalid, *raw, corrected)

    def at(t):
        return _run(tape, WeeklyAnchor(ANCHOR.friday, t))

    early, visible, still, hidden = (at(t) for t in (cut - US, cut, withdrawal - US, withdrawal))
    assert early.days[2].current_fix == early.days[3].prior_fix == raw[3]
    for r in (visible, still):
        assert r.days[2].current_fix == r.days[3].prior_fix == corrected
        assert _pair(r.days[2], raw[2], corrected) == Fraction(7, 33)
        assert _pair(r.days[3], corrected, raw[4]) == Fraction(-1, 4)
        assert r.compounded_return_exact == early.compounded_return_exact == Fraction(2, 25)
    for i in (0, 1, 4):
        assert early.days[i] == visible.days[i] == still.days[i] == hidden.days[i]
    assert (hidden.days[2].reason, hidden.days[3].reason) == (
        "current_close_unavailable",
        "prior_close_unavailable",
    )
    assert hidden.days[2].current_fix is hidden.days[3].prior_fix is None
    assert hidden.compounded_return_exact is None and hidden.weekly.return_exact == Fraction(2, 25)


@pytest.mark.parametrize(
    ("day", "hour", "status", "reason"),
    [
        ("2026-11-27", "18:00", "EXCLUDED", "incomplete_feature_week"),
        ("2026-04-03", "20:00", "EXCLUDED", "target_session_closed"),
        ("2026-09-04", "19:59", "EXCLUDED", "target_session_closed"),
        ("2026-03-13", "19:59:59.999999", "UNKNOWN", "friday_not_closed"),
        ("2028-12-29", "21:00", "UNKNOWN", "calendar_out_of_range"),
    ],
)
def test_global_policy_withholds_timestamps_and_facts_of_all_five_dated_slots(
    day, hour, status, reason
):
    now = _t(day, hour)
    anchor = WeeklyAnchor(now.date(), now)
    raw = _raw()
    r = _run(raw, anchor)
    assert r.weekly == _weekly(raw, anchor) and (r.weekly.status, r.weekly.reason) == (
        status,
        reason,
    )
    assert r.compounded_return_exact is None
    assert tuple(e.day for e in r.days) == tuple(
        anchor.friday - timedelta(days=i) for i in range(4, -1, -1)
    )
    assert all(
        (
            e.status,
            e.reason,
            e.prior_close_at,
            e.current_close_at,
            e.prior_fix,
            e.current_fix,
            e.return_exact,
            e.return_ratio,
        )
        == (status, reason, None, None, None, None, None, None)
        for e in r.days
    )


def test_foreign_series_wrong_time_and_next_monday_conflicts_do_not_affect_the_frozen_path():
    raw = _raw()
    later = fix("next-mon", _t("2026-03-16", "13:30"), "999")
    later2 = replace(later, price=D(1))
    shifted = replace(raw[2], event_at=raw[2].event_at - US, price=D(50))
    future = replace(raw[3], revision=2, ingested_at=ANCHOR.cutoff + US, price=D(20))
    foreign = replace(raw[4], series_id="unselected", price=D(1000))
    offset = timezone(timedelta(hours=-7))
    alias = replace(
        raw[1],
        event_at=raw[1].event_at.astimezone(offset),
        available_at=raw[1].available_at.astimezone(offset),
        ingested_at=raw[1].ingested_at.astimezone(offset),
    )
    assert _run((later2, foreign, shifted, future, *raw[::-1], later, alias)) == _run(raw)
    with pytest.raises(ValueError):
        _run((*raw, replace(raw[2], ref="conflicting-visible-revision")))


def test_frozen_receipts_carry_daily_price_evidence_but_no_following_monday_outcomes_or_orders():
    r = _run(_raw())
    assert tuple(f.name for f in fields(r)) == ("weekly", "days", "compounded_return_exact")
    assert tuple(f.name for f in fields(r.days[0])) == (
        "day",
        "prior_close_at",
        "current_close_at",
        "prior_fix",
        "current_fix",
        "status",
        "reason",
        "return_exact",
        "return_ratio",
    )
    with pytest.raises(FrozenInstanceError):
        r.days[0].current_fix = None
    with pytest.raises(FrozenInstanceError):
        r.compounded_return_exact = Fraction(1)


def test_different_bases_at_week_endpoints_do_not_withhold_the_four_usable_local_pairs():
    raw = list(_raw())
    raw[4], raw[5] = (replace(r, generation="after-change") for r in (raw[4], raw[5]))
    r = _run(raw)
    assert (r.weekly.status, r.weekly.reason, r.weekly.return_exact) == (
        "UNKNOWN",
        "price_basis_mismatch",
        None,
    )
    assert [e.status for e in r.days] == [
        "AVAILABLE",
        "AVAILABLE",
        "AVAILABLE",
        "UNKNOWN",
        "AVAILABLE",
    ]
    assert r.days[3].reason == "price_basis_mismatch"
    assert r.days[-1].return_exact == Fraction(1, 5) and r.compounded_return_exact is None


@pytest.mark.parametrize("bad", ["invalid-scalar", "equal-comparing-copy"])
def test_selected_middle_winner_is_validated_and_an_unseen_malformed_revision_is_not(bad):
    raw = _raw()
    mid = raw[2]
    if bad == "invalid-scalar":
        bad_fix = replace(mid, revision=2, price=D("1E+129"))
    else:
        bad_fix = replace(mid, revision=True)
        assert bad_fix == mid
    with pytest.raises(ValueError):
        _run((*raw, bad_fix))
    assert _run((*raw, replace(bad_fix, ingested_at=ANCHOR.cutoff + US))) == _run(raw)


def test_one_observation_snapshot_supplies_both_the_independent_week_and_daily_legs():
    class OneRead(list):
        def __init__(self, values):
            super().__init__(values)
            self.reads = 0

        def __iter__(self):
            self.reads += 1
            assert self.reads == 1, (
                "do not reacquire a possibly changed price sequence for a different leg"
            )
            return super().__iter__()

    tape = OneRead(_raw())
    assert _run(tape) == _run(_raw())
    assert tape.reads == 1

"""Independent synthetic checks of a unitless, Friday-known weekly close return."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, ROUND_UP, Context, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from zoneinfo import ZoneInfo

import pytest
from test_phase4_weekly_correlation import US, _t
from test_phase4_weekly_research import SERIES, fix

from autoaxe.domain.weekly_cumulative_return import build_weekly_cumulative_return
from autoaxe.domain.weekly_fold import WeeklyAnchor

D = Decimal
P = fix("march-pre-DST", _t("2026-03-06", "21:00"), "100")
C = fix("march-post-DST", _t("2026-03-13", "20:00"), "105")
ANCHOR = WeeklyAnchor(C.event_at.date(), C.event_at)


def _run(rows, *, at=ANCHOR.cutoff, series_id=SERIES):
    return build_weekly_cumulative_return(
        series_id=series_id,
        anchor=WeeklyAnchor(at.astimezone(ZoneInfo("America/New_York")).date(), at),
        rows=rows,
    )


def _decimal34(ratio):
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        return D(ratio.numerator) / D(ratio.denominator)


def _expect_known(result, p, c):
    exact = (Fraction(c.price) - Fraction(p.price)) / Fraction(p.price)
    assert (result.status, result.reason) == ("AVAILABLE", None)
    assert (result.prior_close_at, result.current_close_at) == (p.event_at, c.event_at)
    assert (result.prior_fix, result.current_fix) == (p, c)
    assert type(result.return_exact) is Fraction and type(result.return_ratio) is D
    assert result.return_exact == exact
    assert result.return_ratio == _decimal34(exact)
    return exact


@pytest.mark.parametrize(
    ("old", "new", "ratio"),
    [
        ("100", "105", Fraction(1, 20)),
        ("100", "80", Fraction(-1, 5)),
        ("100.00", "100", Fraction(0)),
        ("6", "8", Fraction(1, 3)),
        ("3", str(10**35 + 8), Fraction(10**35 + 5, 3)),
    ],
)
def test_only_the_two_selected_prices_define_the_signed_unitless_feature_and_one_rounding(
    old, new, ratio
):
    p, c = replace(P, price=D(old)), replace(C, price=D(new))
    r = _run((c, p))
    assert (r.series_id, r.anchor, r.calendar_version) == (
        SERIES,
        ANCHOR,
        "xnys_regular_2024_2028_reviewed_20261129",
    )
    assert _expect_known(r, p, c) == ratio
    if old == "3":
        # A Decimal34 subtraction first would produce ...3333, not ...3334.
        assert r.return_ratio == D("3.333333333333333333333333333333334E+34")


@pytest.mark.parametrize(
    (
        "current_day",
        "current_clock",
        "prior_day",
        "prior_clock",
        "earlier_day",
        "earlier_clock",
        "phantom_day",
        "phantom_clock",
    ),
    [
        # Good Friday on Apr 3: Thu Apr 2 was the prior week's final session.
        (
            "2026-04-10",
            "20:00",
            "2026-04-02",
            "20:00",
            "2026-04-01",
            "20:00",
            "2026-04-03",
            "20:00",
        ),
        # Thanksgiving week: Friday opened, but its close was 18:00Z, not 21:00Z.
        (
            "2026-12-04",
            "21:00",
            "2026-11-27",
            "18:00",
            "2026-11-25",
            "21:00",
            "2026-11-27",
            "21:00",
        ),
        # DST spring and fall: previous Friday's actual UTC clock differs by one hour.
        (
            "2026-03-13",
            "20:00",
            "2026-03-06",
            "21:00",
            "2026-03-05",
            "21:00",
            "2026-03-06",
            "20:00",
        ),
        (
            "2026-11-06",
            "21:00",
            "2026-10-30",
            "20:00",
            "2026-10-29",
            "20:00",
            "2026-10-30",
            "21:00",
        ),
    ],
)
def test_prior_end_is_set_by_the_reviewed_calendar_never_the_latest_price_found(
    current_day,
    current_clock,
    prior_day,
    prior_clock,
    earlier_day,
    earlier_clock,
    phantom_day,
    phantom_clock,
):
    p = fix("exact-prior", _t(prior_day, prior_clock), "80")
    c = fix("exact-current", _t(current_day, current_clock), "100")
    nearby = (
        fix("one-earlier", _t(earlier_day, earlier_clock), "30"),
        fix("made-up-RTH", _t(phantom_day, phantom_clock), "50"),
        fix("one-microsecond-before-exact", p.event_at - US, "60"),
        replace(p, series_id="other-series", ref="foreign-exact"),
    )
    missing = _run((*nearby, c), at=c.event_at)
    assert (missing.status, missing.reason, missing.prior_close_at, missing.current_close_at) == (
        "UNKNOWN",
        "prior_close_unavailable",
        p.event_at,
        c.event_at,
    )
    assert (missing.prior_fix, missing.current_fix, missing.return_exact, missing.return_ratio) == (
        None,
        c,
        None,
        None,
    )
    assert _expect_known(_run((p, *nearby, c), at=c.event_at), p, c) == Fraction(1, 4)


@pytest.mark.parametrize(
    ("rows", "why", "prior", "current"),
    [
        ((), "both_closes_unavailable", None, None),
        ((C,), "prior_close_unavailable", None, C),
        ((P,), "current_close_unavailable", P, None),
    ],
)
def test_missing_is_not_zero_and_retains_the_independently_selected_side(rows, why, prior, current):
    r = _run(rows)
    assert (r.status, r.reason, r.prior_fix, r.current_fix, r.return_exact, r.return_ratio) == (
        "UNKNOWN",
        why,
        prior,
        current,
        None,
        None,
    )
    assert (r.prior_close_at, r.current_close_at) == (P.event_at, C.event_at)


@pytest.mark.parametrize(
    ("day", "hour", "status", "reason", "current_close"),
    [
        ("2026-04-03", "20:00", "EXCLUDED", "target_session_closed", None),
        ("2026-09-04", "19:59", "EXCLUDED", "target_session_closed", "20:00"),
        ("2026-11-27", "17:59", "EXCLUDED", "incomplete_feature_week", "18:00"),
        ("2026-11-27", "18:00", "EXCLUDED", "incomplete_feature_week", "18:00"),
        ("2026-03-13", "19:59:59.999999", "UNKNOWN", "friday_not_closed", "20:00"),
        ("2028-12-29", "21:00", "UNKNOWN", "calendar_out_of_range", None),
        ("2029-01-05", "21:00", "UNKNOWN", "calendar_out_of_range", None),
    ],
)
def test_unreviewed_excluded_or_immature_current_week_withholds_the_entire_price_pair(
    day, hour, status, reason, current_close
):
    cut = _t(day, hour)
    # Even plausible raw positive prices cannot waive an ineligible calendar.
    raw = (fix("other", cut - timedelta(days=7), "100"), fix("candidate", cut, "110"))
    r = _run(raw, at=cut)
    assert (r.status, r.reason, r.prior_close_at, r.current_close_at) == (
        status,
        reason,
        None,
        None if current_close is None else _t(day, current_close),
    )
    assert (r.prior_fix, r.current_fix, r.return_exact, r.return_ratio) == (None, None, None, None)


@pytest.mark.parametrize("side", ["prev", "current"])
@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_both_clocks_inclusive_at_the_current_anchor_correction_and_provisional_supersession(
    side, clock
):
    original = P if side == "prev" else C
    other = C if side == "prev" else P
    reveal = C.event_at + timedelta(minutes=1)
    stop = reveal + timedelta(seconds=1)
    corr = replace(original, price=D(140), revision=2, ref="visible-r2", **{clock: reveal})
    nonfinal = replace(
        original, price=D(9), revision=3, ref="partial-r3", final=False, **{clock: stop}
    )
    raw = (nonfinal, other, corr, original)
    _expect_known(_run(raw, at=reveal - US), P, C)
    for at in (reveal, stop - US):
        r = _run(raw, at=at)
        _expect_known(r, corr if side == "prev" else P, C if side == "prev" else corr)
    withheld = _run(raw, at=stop)
    assert (withheld.reason, withheld.prior_fix, withheld.current_fix) == (
        "prior_close_unavailable" if side == "prev" else "current_close_unavailable",
        None if side == "prev" else P,
        C if side == "prev" else None,
    )
    assert withheld.return_exact is withheld.return_ratio is None


@pytest.mark.parametrize("side", ["prev", "current"])
def test_selection_waits_for_the_later_clock_not_the_first_or_the_price_event(side):
    delayed, rest = (P, C) if side == "prev" else (C, P)
    publish = C.event_at + timedelta(seconds=5)
    ingest = publish + timedelta(seconds=10)
    delayed = replace(delayed, available_at=publish, ingested_at=ingest)
    raw = (rest, delayed)
    assert _run(raw, at=publish).return_ratio is None
    assert _run(raw, at=ingest - US).return_ratio is None
    assert _expect_known(
        _run(raw, at=ingest),
        delayed if side == "prev" else rest,
        rest if side == "prev" else delayed,
    ) == Fraction(1, 20)


@pytest.mark.parametrize("field", ["currency", "adjustment", "generation"])
def test_two_visible_fixes_on_different_bases_do_not_create_a_number_or_get_substituted(field):
    incompatible = replace(C, revision=2, ref="new-basis", **{field: "changed"})
    alternate = replace(C, series_id="other-series", revision=5, ref="apparently-compatible")
    r = _run((P, C, incompatible, alternate))
    assert (r.status, r.reason, r.prior_fix, r.current_fix) == (
        "UNKNOWN",
        "price_basis_mismatch",
        P,
        incompatible,
    )
    assert r.return_ratio is r.return_exact is None


def test_unrelated_series_other_sessions_and_future_monday_payload_are_never_inputs():
    ctrl = _run((P, C))
    before = fix("previous-monday", _t("2026-03-09", "20:00"), "1000")
    after = fix("next-monday", _t("2026-03-16", "20:00"), "888")
    future = replace(C, revision=2, available_at=C.event_at + US, ref="after-cut", price=D(2))
    foreign = replace(C, series_id="foreign")
    extras = (
        before,
        replace(before, price=D(1)),
        after,
        replace(after, price=D(3)),
        future,
        replace(future, price=D(7)),
        foreign,
        replace(foreign, price=D(8)),
    )
    assert _run((C, *extras, P, C)) == ctrl
    with pytest.raises(ValueError):
        _run((P, C, replace(C, ref="same-revision-conflict")))
    with pytest.raises(ValueError):
        _run((P, C, future, replace(future, price=D(7))), at=C.event_at + US)


def test_zone_aliases_and_permutations_match_but_distinct_repeated_hour_instants_do_not():
    offset = timezone(timedelta(hours=9))
    equivalent = [
        replace(
            r,
            event_at=r.event_at.astimezone(offset),
            available_at=r.available_at.astimezone(offset),
            ingested_at=r.ingested_at.astimezone(offset),
        )
        for r in (C, P)
    ]
    assert _run((*equivalent, P, C), at=C.event_at.astimezone(offset)) == _run((P, C))
    p = fix("oct-close", _t("2026-10-30", "20:00"), "100")
    c = fix("nov-close", _t("2026-11-06", "21:00"), "110")
    first = datetime(2026, 11, 1, 1, 30, tzinfo=ZoneInfo("America/New_York"))
    second = first.replace(fold=1)
    assert first.astimezone(UTC) != second.astimezone(UTC)
    early = replace(p, ingested_at=first)
    early_utc = replace(early, ingested_at=first.astimezone(UTC))
    assert _expect_known(_run((early, early_utc, c), at=c.event_at), early, c) == Fraction(1, 10)
    with pytest.raises(ValueError):
        _run((early, replace(p, ingested_at=second), c), at=c.event_at)


def test_decimal_context_is_untouched_and_report_has_no_outcome_or_order_payload():
    p, c = replace(P, price=D(7)), replace(C, price=D(9))
    with localcontext() as caller:
        caller.prec = 3
        caller.rounding = ROUND_UP
        caller.clear_flags()
        caller.traps[Inexact] = caller.traps[Rounded] = True
        caller.flags[Inexact] = True
        before = (dict(caller.flags), dict(caller.traps), caller.prec, caller.rounding)
        r = _run((p, c))
        after = (dict(caller.flags), dict(caller.traps), caller.prec, caller.rounding)
        assert before == after
    assert _expect_known(r, p, c) == Fraction(2, 7)
    assert tuple(f.name for f in fields(r)) == (
        "series_id",
        "anchor",
        "calendar_version",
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
        r.return_ratio = D(0)


@pytest.mark.parametrize(("old", "new"), [("1E-128", "1E+128"), ("1E+128", "1E-128")])
def test_valid_extreme_prices_do_not_restrict_the_derived_ratio_to_the_input_range(old, new):
    p = replace(P, price=D(old))
    c = replace(C, price=D(new))
    r = _run((p, c))
    ratio = _expect_known(r, p, c)
    if old == "1E-128":
        assert ratio == 10**256 - 1 and r.return_ratio == D("1E256")
    else:
        assert ratio == Fraction(1, 10**256) - 1 and r.return_ratio == D(-1)


@pytest.mark.parametrize("raw", ["1E-129", "1E129", "100." + "0" * 140])
def test_numeric_schema_applies_to_selected_prices_not_foreign_or_future_revisions(raw):
    bad = replace(C, price=D(raw), revision=2)
    with pytest.raises(ValueError):
        _run((P, C, bad))
    good = _run((P, C))
    assert (
        _run((P, C, replace(bad, ingested_at=C.event_at + US), replace(bad, series_id="other")))
        == good
    )
    new = replace(C, revision=3, ref="valid-newer")
    assert _run((P, bad, new)) == _run((P, new))


@pytest.mark.parametrize("reverse", [False, True])
def test_native_type_on_all_copies_of_selected_revision_cannot_depend_on_tape_order(reverse):
    invalid = replace(C, revision=True)
    assert invalid == C
    rows = (invalid, C) if reverse else (C, invalid)
    with pytest.raises(ValueError):
        _run((P, *rows))


def test_bounded_raw_table_includes_identical_copies_and_never_silently_truncates():
    assert _run((P,) * 8191 + (C,)) == _run((P, C))
    with pytest.raises(ValueError):
        _run((P,) * 8192 + (C,))


@pytest.mark.parametrize("series_id", ["", " ", "a" * 257, "\ud800"])
def test_invalid_series_never_substitutes_another_visible_series(series_id):
    with pytest.raises(ValueError):
        _run((P, C), series_id=series_id)

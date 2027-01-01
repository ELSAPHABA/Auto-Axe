"""Independent point-in-time coherent whole-OHLC admission and exact synthetic ATR14."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Context, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from random import Random
from zoneinfo import ZoneInfo

import pytest
from test_phase4_synthetic_close_indicators import BASIS, CLOSES, DATES, US

from autoaxe.domain.synthetic_daily_atr import (
    SyntheticDailyBarRevision,
    derive_synthetic_daily_atr,
)
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

D = Decimal
F = Fraction
SOURCE = "fixture-designated-daily-bars"
OPENS = tuple(datetime(d.year, d.month, d.day, 14, 30, tzinfo=UTC) for d in DATES)
# Alternating normal and gap-up/gap-down days makes prior close necessary.
OHLC = tuple(
    tuple(
        map(
            D,
            ((100, 105, 95, 100), (111, 120, 110, 115), (90, 95, 80, 85), (80, 100, 70, 90))[i % 4],
        )
    )
    for i in range(len(DATES))
)


def _bar(start, end, prices, ref):
    return SyntheticDailyBarRevision(
        source_id=SOURCE,
        series_id=BASIS[0],
        ref=ref,
        revision=1,
        start_at=start,
        end_at=end,
        available_at=end,
        ingested_at=end,
        open=D(prices[0]),
        high=D(prices[1]),
        low=D(prices[2]),
        close=D(prices[3]),
        currency=BASIS[1],
        adjustment=BASIS[2],
        generation=BASIS[3],
        final=True,
    )


def _raw(values=OHLC, opens=OPENS, closes=CLOSES):
    return tuple(
        _bar(o, c, v, f"daily-fixture-{i}")
        for i, (o, c, v) in enumerate(zip(opens, closes, values, strict=True))
    )


RAW = _raw()


def _run(rows=RAW, *, start=DATES[0], target=DATES[-1], cut=CLOSES[-1], **kwargs):
    return derive_synthetic_daily_atr(
        **{
            "source_id": SOURCE,
            "basis": BASIS,
            "seed_start": start,
            "target_session": target,
            "as_of": cut,
            "rows": rows,
            **kwargs,
        }
    )


def _d34(x):
    return Context(prec=34, rounding=ROUND_HALF_EVEN).divide(D(x.numerator), D(x.denominator))


def _tr_oracle(prior, current):
    # Equivalent independent gap envelope, not the max-of-three abs differences.
    return max(F(current.high), F(prior.close)) - min(F(current.low), F(prior.close))


def _atr_oracle(rows):
    if len(rows) < 15:
        return None
    ranges = tuple(_tr_oracle(a, b) for a, b in zip(rows[:-1], rows[1:], strict=True))
    # Closed-form finite weighted sum with 14 equally weighted initial TRs.
    # No production recurrence or intermediate Decimal rounding.
    decay = F(13, 14)
    tail = len(ranges) - 14
    weights = (decay**tail,) * 14 + tuple(decay**i for i in range(tail - 1, -1, -1))
    return sum(a * b for a, b in zip(ranges, weights, strict=True)) / 14


def _tr_unknown(metric, reason, status="UNKNOWN"):
    assert (metric.status, metric.reason, metric.value_exact, metric.value) == (
        status,
        reason,
        None,
        None,
    )


def _atr_unknown(metric, reason, days, status="UNKNOWN"):
    _tr_unknown(metric, reason, status)
    assert metric.required_sessions == days


def _available(metric, want):
    assert (metric.status, metric.reason, metric.value_exact, metric.value) == (
        "AVAILABLE",
        None,
        want,
        _d34(want),
    )
    assert type(metric.value_exact) is F and type(metric.value) is D


def _check_values(report, rows, days):
    assert tuple(e.session for e in report.history) == days
    assert tuple(e.bar for e in report.history) == rows
    assert tuple(e.session for e in report.true_ranges) == days
    assert tuple(e.previous_session for e in report.true_ranges) == (None, *days[:-1])
    assert all(e.status == "AVAILABLE" and e.reason is None for e in report.history)
    _tr_unknown(report.true_ranges[0], "no_declared_prior_close", "WARMUP")
    for metric, a, b in zip(report.true_ranges[1:], rows[:-1], rows[1:], strict=True):
        _available(metric, _tr_oracle(a, b))
    assert report.atr14.period == 14 and report.atr14.required_sessions == days
    if len(rows) < 15:
        _atr_unknown(report.atr14, "insufficient_declared_history", days, "WARMUP")
    else:
        _available(report.atr14, _atr_oracle(rows))


def test_literal_regular_calendar_early_close_holiday_year_rollover_true_ranges_and_atr():
    r = _run()
    assert (r.source_id, r.basis, r.calendar_version) == (SOURCE, BASIS, XNYS_VERSION)
    assert (r.seed_start, r.target_session, r.as_of, r.target_close_at) == (
        DATES[0],
        DATES[-1],
        CLOSES[-1],
        CLOSES[-1],
    )
    assert tuple((e.start_at, e.end_at) for e in r.history) == tuple(
        zip(OPENS, CLOSES, strict=True)
    )
    _check_values(r, RAW, DATES)
    assert [x.value_exact for x in r.true_ranges[:4]] == [None, 20, 35, 30]
    # Holiday(s) and weekends do not create windows or lose predecessor evidence.
    holiday_reopen = DATES.index(date(2026, 11, 27))
    christmas_reopen = DATES.index(date(2026, 12, 28))
    new_year_reopen = DATES.index(date(2027, 1, 4))
    for i in (holiday_reopen, christmas_reopen, new_year_reopen):
        assert r.true_ranges[i].previous_session == DATES[i - 1]
        assert r.true_ranges[i].value_exact == _tr_oracle(RAW[i - 1], RAW[i])
    assert r.atr14.value_exact != _atr_oracle(RAW[-15:])
    assert _run(RAW[::-1]) == r


@pytest.mark.parametrize("length", [1, 2, 5, 13, 14, 15, 16, 21, 37])
def test_exact_14_change_seed_requires_15_declared_bars_and_no_implicit_prior(length):
    i = len(DATES) - length
    r = _run(start=DATES[i])
    _check_values(r, RAW[i:], DATES[i:])
    assert r == _run(RAW[i:], start=DATES[i])
    if length == 15:
        assert r.atr14.value_exact == sum(x.value_exact for x in r.true_ranges[1:]) / 14
    if length == 16:
        first = sum(x.value_exact for x in r.true_ranges[1:15]) / 14
        assert r.atr14.value_exact == (13 * first + r.true_ranges[15].value_exact) / 14


def test_initial_bar_uses_prior_close_only_for_first_range_and_open_is_not_prior_close():
    first = replace(RAW[0], open=D(1), high=D(999), low=D(1), ref="first-wide-range")
    r = _run((first, *RAW[1:]))
    assert r.true_ranges == _run().true_ranges
    assert r.atr14 == _run().atr14
    changed = replace(first, close=D(999), ref="new-prior-close")
    r2 = _run((changed, *RAW[1:]))
    _check_values(r2, (changed, *RAW[1:]), DATES)
    assert r2.true_ranges[1].value_exact == D(999) - RAW[1].low
    assert r2.atr14.value_exact != r.atr14.value_exact
    open_only = replace(RAW[1], open=RAW[1].high, ref="same-bar-other-open")
    r3 = _run((RAW[0], open_only, *RAW[2:]))
    assert r3.true_ranges == r.true_ranges and r3.atr14 == r.atr14


def test_flat_prices_and_zero_width_ranges_are_known_not_unknown():
    flat = (D(10),) * 4
    rows = _raw((flat,) * len(DATES))
    r = _run(rows)
    _check_values(r, rows, DATES)
    assert r.atr14.value_exact == r.atr14.value == 0
    assert all(e.value_exact == 0 and e.status == "AVAILABLE" for e in r.true_ranges[1:])


@pytest.mark.parametrize("index", [0, 1, 2, 13, 14, 15, 17, 24, 31, 35, 36])
def test_missing_bar_breaks_two_adjacent_true_ranges_and_never_reseeds_atr(index):
    missing = RAW[index]
    wrong = replace(missing, end_at=missing.end_at - US, ref="neighbor-inexact-close")
    foreign = replace(missing, source_id="foreign-source")
    r = _run((*RAW[:index], *RAW[index + 1 :], wrong, foreign))
    assert (r.history[index].bar, r.history[index].status, r.history[index].reason) == (
        None,
        "UNKNOWN",
        "no_visible_bar",
    )
    _tr_unknown(r.true_ranges[0], "no_declared_prior_close", "WARMUP")
    for i, e in enumerate(r.true_ranges[1:], 1):
        if i == index:
            _tr_unknown(e, "current_bar_unavailable")
        elif i == index + 1:
            _tr_unknown(e, "prior_bar_unavailable")
        else:
            _available(e, _tr_oracle(RAW[i - 1], RAW[i]))
    _atr_unknown(
        r.atr14, "prior_bar_unavailable" if index == 0 else "current_bar_unavailable", DATES
    )


def test_two_consecutive_missing_bars_current_failure_precedence_and_short_seed_warmup():
    r = _run((*RAW[:5], *RAW[7:]))
    _tr_unknown(r.true_ranges[5], "current_bar_unavailable")
    _tr_unknown(r.true_ranges[6], "current_bar_unavailable")
    _tr_unknown(r.true_ranges[7], "prior_bar_unavailable")
    _available(r.true_ranges[8], _tr_oracle(RAW[7], RAW[8]))
    _atr_unknown(r.atr14, "current_bar_unavailable", DATES)
    short = _run((), start=DATES[-14])
    _atr_unknown(short.atr14, "insufficient_declared_history", DATES[-14:], "WARMUP")
    _tr_unknown(short.true_ranges[0], "no_declared_prior_close", "WARMUP")


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"final": False}, "not_final"),
        ({"currency": "EUR"}, "price_basis_mismatch"),
        ({"adjustment": "raw"}, "price_basis_mismatch"),
        ({"generation": "fixture-other"}, "price_basis_mismatch"),
    ],
)
def test_latest_whole_bar_dual_clock_revision_no_fallback_then_recovery(clock, change, reason):
    index = 17
    old = RAW[index]
    cut = CLOSES[-1] + US
    new = replace(old, revision=2, ref="latest-bad", **{clock: cut}, **change)
    assert _run((new, *RAW)) == _run()
    r = _run((new, *RAW), cut=cut)
    assert (r.history[index].bar, r.history[index].status, r.history[index].reason) == (
        new,
        "UNKNOWN",
        reason,
    )
    _tr_unknown(r.true_ranges[index], "current_bar_unavailable")
    _tr_unknown(r.true_ranges[index + 1], "prior_bar_unavailable")
    _atr_unknown(r.atr14, "current_bar_unavailable", DATES)
    good = replace(old, revision=3, high=D(999), close=D(777), ref="recovered", **{clock: cut + US})
    rows = (*RAW[:index], good, *RAW[index + 1 :])
    restored = _run((new, good, *RAW), cut=cut + US)
    _check_values(restored, rows, DATES)
    assert restored.true_ranges[index].value_exact != _run().true_ranges[index].value_exact
    assert restored.true_ranges[index + 1].value_exact != _run().true_ranges[index + 1].value_exact


@pytest.mark.parametrize(
    "key,value",
    [
        ("open", D(102)),
        ("high", D(901)),
        ("low", D(1)),
        ("close", D(101)),
        ("ref", "another-ref"),
        ("currency", "EUR"),
        ("final", False),
        ("available_at", CLOSES[-1]),
        ("ingested_at", CLOSES[-1]),
    ],
)
def test_conflicting_whole_visible_same_revision_rejected_even_if_only_high_low_or_clock_differs(
    key, value
):
    old = RAW[0]
    conflict = replace(old, **{key: value})
    highest = replace(old, revision=2, ref="higher")
    with pytest.raises(ValueError, match="conflict"):
        _run((*RAW, conflict, highest))
    with pytest.raises(ValueError, match="conflict"):
        _run((highest, conflict, *RAW[::-1]))
    assert _run((*RAW, *RAW[::-1])) == _run()


@pytest.mark.parametrize(
    "change",
    [
        {"open": D(0)},
        {"high": D(-1)},
        {"low": D("NaN")},
        {"close": D("Infinity")},
        {"open": D("sNaN")},
        {"open": "100"},
        {"close": 100},
        {"high": 100.0},
        {"close": None},
        {"open": D(106)},
        {"close": D(94)},
        {"low": D(106)},
        {"high": D(99)},
        {"high": D("1e129")},
        {"low": D("1e-129")},
        {"high": D("1." + "0" * 126 + "1")},
        {"revision": 0},
        {"revision": True},
        {"revision": 2**53},
        {"final": 1},
        {"ref": " "},
        {"ref": "x" * 4097},
        {"ref": "가" * 1366},
        {"available_at": CLOSES[0] - US},
        {"ingested_at": CLOSES[0] - US},
    ],
)
def test_malformed_visible_full_ohlc_metadata_rejected_no_superseded_conflict_escape(change):
    old = RAW[0]
    bad = replace(old, **change)
    new_good = replace(old, revision=3, ref="higher-good")
    with pytest.raises(ValueError):
        _run((*RAW, new_good, bad))
    # No malformed quote field may leak from a foreign or out-of-slot row.
    assert _run((*RAW, replace(bad, source_id="foreign"))) == _run()
    assert _run((*RAW, replace(bad, series_id="foreign"))) == _run()
    assert _run((*RAW, replace(bad, start_at=old.start_at - US))) == _run()
    # Earlier than the availability gate even if ingestion is otherwise malformed.
    invisible = replace(bad, available_at=CLOSES[-1] + US)
    assert _run((*RAW, invisible)) == _run()


def test_invalid_nonfinal_bar_still_requires_complete_valid_ohlc_not_diagnostic_arbitrary_payload():
    bad = replace(RAW[-2], revision=2, final=False, high=None)
    with pytest.raises(ValueError):
        _run((*RAW, bad))
    other = replace(RAW[-2], revision=2, currency="EUR", low=D("sNaN"))
    with pytest.raises(ValueError):
        _run((*RAW, other))


def test_future_foreign_afterhours_and_holiday_payload_never_considered_and_preclose_no_read():
    current = RAW[-1]
    bad = replace(current, revision=2, high="not-decimal", ingested_at=CLOSES[-1] + US)
    off_start = replace(bad, start_at=current.start_at + US, available_at=None)
    off_end = replace(bad, end_at=current.end_at + US, ingested_at=None)
    off_source = replace(bad, source_id="unrelated", start_at=None, end_at=None)
    off_series = replace(bad, series_id="unrelated", start_at=None, end_at=None)
    holiday_open = datetime(2026, 11, 26, 14, 30, tzinfo=UTC)
    holiday_close = datetime(2026, 11, 26, 21, tzinfo=UTC)
    holiday = replace(
        bad, start_at=holiday_open, end_at=holiday_close, available_at=None, ingested_at=None
    )
    tape = (*RAW, bad, off_start, off_end, off_source, off_series, holiday)
    assert _run(tape) == _run()
    with pytest.raises(ValueError):
        _run(tape, cut=CLOSES[-1] + US)
    preclose = _run((*tape, replace(RAW[0], high=None)), cut=CLOSES[-1] - US)
    assert all(e.bar is None and e.reason == "target_not_closed" for e in preclose.history)
    for tr in preclose.true_ranges:
        _tr_unknown(tr, "target_not_closed")
    _atr_unknown(preclose.atr14, "target_not_closed", DATES)


@pytest.mark.parametrize(
    ("days_text", "hours", "opening_hours"),
    [
        ("2026-03-06 2026-03-09 2026-03-10", (21, 20, 20), (14, 13, 13)),
        ("2026-10-30 2026-11-02 2026-11-03", (20, 21, 21), (13, 14, 14)),
        ("2026-04-02 2026-04-06 2026-04-07", (20, 20, 20), (13, 13, 13)),
        ("2025-01-08 2025-01-10 2025-01-13", (21, 21, 21), (14, 14, 14)),
        ("2027-11-24 2027-11-26 2027-11-29", (21, 18, 21), (14, 14, 14)),
    ],
)
def test_dst_holiday_special_closure_exact_both_regular_slot_endpoints(
    days_text, hours, opening_hours
):
    days = tuple(date.fromisoformat(x) for x in days_text.split())
    opens = tuple(
        datetime(d.year, d.month, d.day, h, 30, tzinfo=UTC)
        for d, h in zip(days, opening_hours, strict=True)
    )
    closes = tuple(
        datetime(d.year, d.month, d.day, h, tzinfo=UTC) for d, h in zip(days, hours, strict=True)
    )
    rows = _raw(OHLC[:3], opens, closes)
    wrong = tuple(replace(r, start_at=r.start_at + timedelta(hours=1), revision=2) for r in rows)
    wrong += tuple(replace(r, end_at=r.end_at + timedelta(hours=1), revision=2) for r in rows)
    actual = _run((*wrong, *rows), start=days[0], target=days[-1], cut=closes[-1])
    _check_values(actual, rows, days)
    assert tuple((e.start_at, e.end_at) for e in actual.history) == tuple(
        zip(opens, closes, strict=True)
    )


@pytest.mark.parametrize("reverse_clocks", [False, True])
@pytest.mark.parametrize("reverse_tape", [False, True])
def test_raw_dst_fold_timestamp_both_clocks_compare_in_utc_and_proof_is_normalized(
    reverse_clocks, reverse_tape
):
    end = date(2024, 11, 1)
    days = tuple(
        end - timedelta(days=i)
        for i in range(29, -1, -1)
        if (end - timedelta(days=i)).weekday() < 5
    )
    opens = tuple(datetime(d.year, d.month, d.day, 13, 30, tzinfo=UTC) for d in days)
    closes = tuple(datetime(d.year, d.month, d.day, 20, tzinfo=UTC) for d in days)
    rows = _raw(OHLC[: len(days)], opens, closes)
    ny = ZoneInfo("America/New_York")
    fold0 = datetime(2024, 11, 3, 1, 30, tzinfo=ny, fold=0)
    fold1 = fold0.replace(fold=1)
    early = fold0.astimezone(UTC)
    later = fold1.astimezone(UTC)
    assert fold0 == fold1 and later - early == timedelta(hours=1)
    available, ingested = (fold1, fold0) if reverse_clocks else (fold0, fold1)
    corrected = replace(
        rows[-1],
        revision=2,
        high=D(555),
        ref="revised-dst",
        available_at=available.astimezone(UTC),
        ingested_at=ingested.astimezone(UTC),
    )
    forged = replace(corrected)
    object.__setattr__(forged, "start_at", forged.start_at.astimezone(ny))
    object.__setattr__(forged, "end_at", forged.end_at.astimezone(ny))
    object.__setattr__(forged, "available_at", available)
    object.__setattr__(forged, "ingested_at", ingested)
    args = {"start": days[0], "target": days[-1]}
    tape = (forged, *rows) if reverse_tape else (*rows, forged)
    for c in (early - US, early, later - US):
        assert _run(tape, cut=c, **args) == _run(rows, cut=c, **args)
    for c in (later, later + US, fold1):
        result = _run(tape, cut=c, **args)
        _check_values(result, (*rows[:-1], corrected), days)
        selected = result.history[-1].bar
        assert selected == corrected
        assert all(
            getattr(selected, k).tzinfo is UTC
            for k in ("start_at", "end_at", "available_at", "ingested_at")
        )


@pytest.mark.parametrize("clock", ["start_at", "end_at", "available_at", "ingested_at"])
def test_matching_naive_raw_clock_refused_foreign_ignored(clock):
    bad = replace(RAW[2], revision=2)
    object.__setattr__(bad, clock, getattr(bad, clock).replace(tzinfo=None))
    with pytest.raises(ValueError):
        _run((*RAW, bad))
    assert _run((*RAW, replace(bad, source_id="foreign"))) == _run()
    assert _run((*RAW, bad), cut=CLOSES[-1] - US) == _run(cut=CLOSES[-1] - US)


@pytest.mark.parametrize(
    "mode", ["mixed", "tiny-spread", "all-tiny", "all-huge", "small-exact-loss"]
)
def test_exact_fraction_extreme_bounds_and_hostile_ambient_decimal_context(mode):
    if mode == "mixed":
        prices = tuple(
            D("1e-128") if i % 3 == 0 else D("1e128") if i % 3 == 1 else D("7e-120")
            for i in range(len(RAW))
        )
        raw = _raw(tuple((x, x, x, x) for x in prices))
    elif mode == "tiny-spread":
        prices = tuple(D(10**125 + i * 7) for i in range(len(RAW)))
        raw = _raw(tuple((x, D(int(x) + 10), D(int(x) - 1), x) for x in prices))
    elif mode in ("all-tiny", "all-huge"):
        x = D("1e-128" if mode == "all-tiny" else "1e128")
        raw = _raw(((x, x, x, x),) * len(RAW))
    else:
        raw = _raw(((D("1e128"),) * 4,) + ((D("1e-128"),) * 4,) * (len(RAW) - 1))
    with localcontext() as caller:
        caller.prec = 4
        caller.rounding = ROUND_DOWN
        caller.traps[Inexact] = caller.traps[Rounded] = True
        caller.flags[Rounded] = True
        before = (caller.prec, caller.rounding, dict(caller.flags), dict(caller.traps))
        result = _run(raw)
        assert (caller.prec, caller.rounding, dict(caller.flags), dict(caller.traps)) == before
    _check_values(result, raw, DATES)
    assert result == _run(raw)
    if mode == "small-exact-loss":
        tr = result.true_ranges[1]
        assert tr.value == D("1e128") and tr.value_exact < F(D("1e128"))
        assert result.atr14.value_exact > 0


def test_seeded_varied_ohlc_whole_tape_oracle_and_exact_session_capacity():
    rng = Random(8601)
    for n in (15, 16, 21, 30, 37):
        for _ in range(8):
            values = []
            for _i in range(n):
                low = rng.randint(1, 10**10)
                high = low + rng.randint(0, 10**10)
                opening = rng.randint(low, high)
                closing = rng.randint(low, high)
                values.append((opening, high, low, closing))
            rows = _raw(values, OPENS[-n:], CLOSES[-n:])
            _check_values(_run(rows, start=DATES[-n]), rows, DATES[-n:])
    day = date(2024, 1, 2)
    sessions = []
    while len(sessions) < 257:
        session = bounds(day, XNYS_VERSION)
        if session:
            sessions.append(session)
        day += timedelta(days=1)
    opens, closes = tuple(zip(*sessions, strict=True))
    days = tuple(t.date() for t in closes)
    raw = _raw(tuple(OHLC[i % len(OHLC)] for i in range(257)), opens, closes)
    r = _run(raw, start=days[0], target=days[255], cut=closes[255])
    _check_values(r, raw[:256], days[:256])
    with pytest.raises(ValueError):
        _run(raw, start=days[0], target=days[256], cut=closes[256])


@pytest.mark.parametrize(
    ("kwargs", "status", "reason"),
    [
        ({"start": date(2026, 11, 15)}, "EXCLUDED", "seed_session_closed"),
        ({"target": date(2026, 12, 25)}, "EXCLUDED", "target_session_closed"),
        ({"target": date(2027, 1, 1)}, "EXCLUDED", "target_session_closed"),
        ({"start": date(2023, 12, 29)}, "UNKNOWN", "calendar_out_of_range"),
        ({"target": date(2029, 1, 2)}, "UNKNOWN", "calendar_out_of_range"),
    ],
)
def test_calendar_endpoint_gate_no_nearest_fallback_or_proof(kwargs, status, reason):
    r = _run(**kwargs)
    assert not r.history and not r.true_ranges
    _atr_unknown(r.atr14, reason, (), status)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"start": date(2024, 1, 2)},
        {"start": date(2027, 1, 11)},
        {"start": datetime(2026, 11, 16, tzinfo=UTC)},
        {"cut": datetime(2027, 1, 8, 21)},
        {"source_id": ""},
        {"source_id": True},
        {"source_id": "x" * 4097},
        {"basis": list(BASIS)},
        {"basis": BASIS[:3]},
        {"basis": ("x" * 257, *BASIS[1:])},
        {"basis": (BASIS[0], "", *BASIS[2:])},
        {"calendar_version": "fixture-1"},
    ],
)
def test_invalid_request_basis_source_clock_and_civil_session_bounds(kwargs):
    with pytest.raises(ValueError):
        _run(**kwargs)


def test_raw_tape_exact_capacity_and_frozen_receipt():
    extra = replace(RAW[0], source_id="ignored")
    full = (*RAW, *((extra,) * (8192 - len(RAW))))
    assert _run(full) == _run()
    with pytest.raises(ValueError):
        _run((*full, extra))
    for invalid in (list(RAW), (None,), iter(RAW)):
        with pytest.raises(ValueError):
            _run(invalid)
    local = timezone(timedelta(hours=-5))
    aliases = tuple(
        replace(
            r,
            start_at=r.start_at.astimezone(local),
            end_at=r.end_at.astimezone(local),
            available_at=r.available_at.astimezone(local),
            ingested_at=r.ingested_at.astimezone(local),
        )
        for r in RAW
    )
    actual = _run(aliases, cut=CLOSES[-1].astimezone(local))
    assert actual == _run()
    assert tuple(f.name for f in fields(actual)) == (
        "source_id",
        "basis",
        "calendar_version",
        "seed_start",
        "target_session",
        "as_of",
        "target_close_at",
        "history",
        "true_ranges",
        "atr14",
    )
    with pytest.raises(FrozenInstanceError):
        actual.atr14.value = D(0)
    with pytest.raises(FrozenInstanceError):
        actual.history[0].bar = None

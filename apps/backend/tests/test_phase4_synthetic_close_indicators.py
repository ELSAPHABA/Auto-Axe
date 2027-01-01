"""Pinned synthetic closes: independent exact ROC and Wilder RSI, never live signals."""

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import (
    ROUND_DOWN,
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    Inexact,
    Rounded,
    localcontext,
)
from fractions import Fraction

import pytest

from autoaxe.domain.synthetic_close_indicators import derive_synthetic_close_indicators
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

D = Decimal
F = Fraction
US = timedelta(microseconds=1)
SERIES = "synthetic-momentum-designated"
BASIS = (SERIES, "USD", "split", "fixture-v1")
# Literal reviewed dates, not generated with the production calendar under test.
DATES = tuple(
    date.fromisoformat(d)
    for d in (
        "2026-11-16 2026-11-17 2026-11-18 2026-11-19 2026-11-20 "
        "2026-11-23 2026-11-24 2026-11-25 2026-11-27 2026-11-30 "
        "2026-12-01 2026-12-02 2026-12-03 2026-12-04 2026-12-07 "
        "2026-12-08 2026-12-09 2026-12-10 2026-12-11 2026-12-14 "
        "2026-12-15 2026-12-16 2026-12-17 2026-12-18 2026-12-21 "
        "2026-12-22 2026-12-23 2026-12-24 2026-12-28 2026-12-29 "
        "2026-12-30 2026-12-31 2027-01-04 2027-01-05 2027-01-06 "
        "2027-01-07 2027-01-08"
    ).split()
)
EARLY = {date(2026, 11, 27), date(2026, 12, 24)}
CLOSES = tuple(
    datetime(d.year, d.month, d.day, 18 if d in EARLY else 21, tzinfo=UTC) for d in DATES
)
PRICES = tuple(D(127 + ((i * 19 + 7) % 43) - (i % 8) * 3) for i in range(len(DATES)))


def _fix(at, price, ref):
    return PriceFix(SERIES, ref, 1, at, at, at, D(price), *BASIS[1:], True)


def _raw(prices=PRICES, closes=CLOSES):
    return tuple(
        _fix(at, price, f"fixture-{i}")
        for i, (at, price) in enumerate(zip(closes, prices, strict=True))
    )


RAW = _raw()


def _run(rows=RAW, *, start=DATES[0], target=DATES[-1], cut=CLOSES[-1], **kwargs):
    basis = tuple(
        kwargs.pop(k, v)
        for k, v in zip(("series_id", "currency", "adjustment", "generation"), BASIS, strict=True)
    )
    return derive_synthetic_close_indicators(
        **{
            "basis": basis,
            "seed_start": start,
            "target_session": target,
            "as_of": cut,
            "rows": rows,
            **kwargs,
        }
    )


def _d34(x):
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        return D(x.numerator) / D(x.denominator)


def _rsi_oracle(prices):
    """Direct finite weighted sums, not the implementation's recursive algorithm."""
    changes = [F(b) - F(a) for a, b in zip(prices[:-1], prices[1:], strict=True)]
    assert len(changes) >= 14
    # The common 1/14 factor cancels. All original seed changes get the
    # same factor; later changes retain their individual temporal decay.
    decay = F(13, 14)
    tail = len(changes) - 14
    weights = [decay**tail] * 14 + [decay**k for k in range(tail - 1, -1, -1)]
    gain = sum(max(x, 0) * weight for x, weight in zip(changes, weights, strict=True))
    loss = sum(max(-x, 0) * weight for x, weight in zip(changes, weights, strict=True))
    return F(50) if gain == loss == 0 else 100 * gain / (gain + loss)


def _roc_oracle(prices, period):
    return 100 * (F(prices[-1]) - F(prices[-1 - period])) / F(prices[-1 - period])


def _available(metric, want, days, period):
    assert (metric.period, metric.required_sessions, metric.status, metric.reason) == (
        period,
        days,
        "AVAILABLE",
        None,
    )
    assert type(metric.value_exact) is F and type(metric.percent) is D
    assert metric.value_exact == want and metric.percent == _d34(want)


def _withheld(metric, status):
    assert metric.status == status and metric.reason is not None
    if status == "WARMUP":
        assert metric.reason == "insufficient_declared_history"
    assert metric.value_exact is metric.percent is None


def _check_values(report, rows, days):
    prices = tuple(r.price for r in rows)
    assert tuple((m.name, m.period) for m in report.roc) == (
        ("ROC5", 5),
        ("ROC10", 10),
        ("ROC20", 20),
    )
    assert report.rsi14.name == "RSI14"
    for metric, period in zip(report.roc, (5, 10, 20), strict=True):
        if len(rows) < period + 1:
            _withheld(metric, "WARMUP")
        else:
            _available(metric, _roc_oracle(prices, period), days[-period - 1 :], period)
    if len(rows) < 15:
        _withheld(report.rsi14, "WARMUP")
    else:
        _available(report.rsi14, _rsi_oracle(prices), days, 14)


def test_literal_reviewed_session_history_and_exact_wilder_recurrence():
    report = _run()
    assert report.calendar_version == XNYS_VERSION
    assert tuple(row.session for row in report.history) == DATES
    assert tuple(row.close_at for row in report.history) == CLOSES
    assert tuple(row.fix for row in report.history) == RAW
    assert all(row.status == "AVAILABLE" and row.reason is None for row in report.history)
    _check_values(report, RAW, DATES)
    assert report.rsi14.value_exact != _rsi_oracle(PRICES[-15:])
    assert report.rsi14.value_exact != 100 * sum(
        max(F(b) - F(a), 0) for a, b in zip(PRICES, PRICES[1:], strict=False)
    ) / sum(abs(F(b) - F(a)) for a, b in zip(PRICES, PRICES[1:], strict=False))
    assert report == _run(RAW[::-1])


@pytest.mark.parametrize("n", [1, 5, 6, 10, 11, 14, 15, 16, 20, 21, 28, 37])
def test_warmup_requires_exact_number_of_declared_regular_sessions(n):
    # Full raw tape still includes both prior and future prices; declared seed
    # and exact cutoff, not row count or unrestricted prior tape, bound indicators.
    start = len(DATES) - n
    r = _run(start=DATES[start])
    assert tuple(x.session for x in r.history) == DATES[start:]
    _check_values(r, RAW[start:], DATES[start:])
    seed_only = _run(RAW[start:], start=DATES[start])
    assert r == seed_only
    if n == 15:
        deltas = tuple(F(b) - F(a) for a, b in zip(PRICES[-15:-1], PRICES[-14:], strict=True))
        assert r.rsi14.value_exact == 100 * sum(max(d, 0) for d in deltas) / sum(
            abs(d) for d in deltas
        )


@pytest.mark.parametrize(
    ("prices", "rsi", "roc_sign"),
    [
        ((D(17),) * len(DATES), F(50), 0),
        (tuple(D(i + 1) for i in range(len(DATES))), F(100), 1),
        (tuple(D(len(DATES) - i) for i in range(len(DATES))), F(0), -1),
        (tuple(D(1 + i // 3) for i in range(len(DATES))), F(100), 1),
        (tuple(D(len(DATES) - i // 3) for i in range(len(DATES))), F(0), -1),
    ],
)
def test_flat_all_gain_all_loss_known_endpoints(prices, rsi, roc_sign):
    rows = _raw(prices)
    r = _run(rows)
    _check_values(r, rows, DATES)
    assert r.rsi14.value_exact == rsi
    for metric in r.roc:
        assert (metric.value_exact > 0) - (metric.value_exact < 0) == roc_sign


def test_flat_tail_does_not_reset_prior_wilder_gain_loss_or_create_a_fake_recent_seed():
    prices = PRICES[:-22] + (PRICES[-23],) * 22
    rows = _raw(prices)
    r = _run(rows)
    _check_values(r, rows, DATES)
    assert [m.value_exact for m in r.roc] == [0, 0, 0]
    assert r.rsi14.value_exact != 50
    assert _rsi_oracle(prices[-15:]) == 50


@pytest.mark.parametrize("index", [0, 10, 15, 16, 17, 25, 26, 27, 30, 31, 32, 35, 36])
def test_missing_interior_or_endpoint_close_invalidates_only_affected_roc_suffix_and_full_rsi(
    index,
):
    absent = RAW[index]
    wrong_time = replace(absent, event_at=absent.event_at - US, ref="nearby-not-close")
    wrong_series = replace(absent, series_id="foreign-series", ref="foreign")
    rows = (*RAW[:index], *RAW[index + 1 :], wrong_time, wrong_series)
    r = _run(rows)
    selected = r.history[index]
    assert (selected.status, selected.reason, selected.fix) == (
        "UNKNOWN",
        "no_visible_close",
        None,
    )
    for metric in r.roc:
        if index >= len(RAW) - 1 - metric.period:
            _withheld(metric, "UNKNOWN")
        else:
            _available(
                metric,
                _roc_oracle(PRICES, metric.period),
                DATES[-metric.period - 1 :],
                metric.period,
            )
    _withheld(r.rsi14, "UNKNOWN")


@pytest.mark.parametrize(
    "field,new", [("currency", "EUR"), ("adjustment", "raw"), ("generation", "v2")]
)
def test_selected_wrong_basis_diagnostic_no_compatible_source_fallback(field, new):
    index = len(RAW) - 8
    old = RAW[index]
    winner = replace(old, revision=2, ref="new-wrong-basis", **{field: new})
    rows = (*RAW, winner)
    r = _run(rows)
    assert r.history[index].fix == winner
    assert (r.history[index].status, r.history[index].reason) == (
        "UNKNOWN",
        "price_basis_mismatch",
    )
    _available(r.roc[0], _roc_oracle(PRICES, 5), DATES[-6:], 5)
    for metric in (*r.roc[1:], r.rsi14):
        _withheld(metric, "UNKNOWN")
    # Caller chooses a different basis explicitly: an old homogeneous source
    # is not accepted merely because its metadata is internally consistent.
    pinned = _run(**{field: new})
    assert all(x.status == "UNKNOWN" for x in pinned.history)


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_dual_clock_visibility_exact_inclusive_cut_revision_withdrawal_and_no_fallback(clock):
    index = len(RAW) - 3
    old = RAW[index]
    cut = CLOSES[-1] + timedelta(seconds=1)
    withdrawn_at = cut + US
    revised = replace(old, revision=2, ref="visible-v2", price=D(777), **{clock: cut})
    withdrawn = replace(old, revision=3, ref="nonfinal-v3", final=False, **{clock: withdrawn_at})
    all_rows = (withdrawn, *RAW, revised)
    before = _run(all_rows, cut=cut - US)
    assert before == _run(cut=cut - US)
    at = _run(all_rows, cut=cut)
    assert at.history[index].fix == revised
    _check_values(at, (*RAW[:index], revised, *RAW[index + 1 :]), DATES)
    # ROC endpoint ratios cannot change from an interior revised price, whereas RSI does.
    assert tuple(m.value_exact for m in at.roc) == tuple(m.value_exact for m in before.roc)
    assert at.rsi14.value_exact != before.rsi14.value_exact
    after = _run(all_rows, cut=withdrawn_at)
    assert (after.history[index].fix, after.history[index].status, after.history[index].reason) == (
        withdrawn,
        "UNKNOWN",
        "not_final",
    )
    for metric in (*after.roc, after.rsi14):
        _withheld(metric, "UNKNOWN")


def test_target_close_cut_exact_and_future_or_foreign_conflict_never_selected():
    current = RAW[-1]
    later = _fix(CLOSES[-1] + timedelta(days=3), 888, "next-session")
    off_session = _fix(CLOSES[-1] - US, 999, "preclose")
    late = replace(current, revision=2, price=D(4), available_at=CLOSES[-1] + US)
    noise = (
        *RAW,
        later,
        replace(later, price=D(1)),
        off_session,
        replace(off_session, price=D(2)),
        late,
        replace(late, price=D(3)),
        replace(current, series_id="foreign", price=D(9)),
        replace(current, series_id="foreign", price=D(8)),
    )
    preclose = _run(noise, cut=current.event_at - US)
    for metric in (*preclose.roc, preclose.rsi14):
        _withheld(metric, "UNKNOWN")
        assert metric.reason == "target_not_closed"
    assert all(x.fix is None and x.reason == "target_not_closed" for x in preclose.history)
    assert _run(noise) == _run()
    assert _run((*RAW, *RAW[::-1])) == _run()
    with pytest.raises(ValueError, match="conflict"):
        _run(noise, cut=CLOSES[-1] + US)


@pytest.mark.parametrize("index", [0, 17, 36])
def test_visible_conflicting_revision_rejected_even_if_higher_revision_would_win(index):
    old = RAW[index]
    conflict = replace(old, ref="conflict", price=D(3000))
    latest = replace(old, revision=2, ref="higher", price=D(4000))
    with pytest.raises(ValueError, match="conflict"):
        _run((*RAW, latest, conflict))
    with pytest.raises(ValueError, match="conflict"):
        _run((conflict, latest, *RAW[::-1]))


@pytest.mark.parametrize(
    ("dates", "hours"),
    [
        (("2026-03-06", "2026-03-09", "2026-03-10"), (21, 20, 20)),
        (("2026-10-30", "2026-11-02", "2026-11-03"), (20, 21, 21)),
        (("2026-04-02", "2026-04-06", "2026-04-07"), (20, 20, 20)),
        (("2025-01-08", "2025-01-10", "2025-01-13"), (21, 21, 21)),
        (("2027-11-24", "2027-11-26", "2027-11-29"), (21, 18, 21)),
    ],
)
def test_dst_good_friday_special_closure_and_reviewed_2027_calendar(dates, hours):
    days = tuple(date.fromisoformat(d) for d in dates)
    closes = tuple(
        datetime(d.year, d.month, d.day, h, tzinfo=UTC) for d, h in zip(days, hours, strict=True)
    )
    rows = _raw((D(1), D(2), D(3)), closes)
    wrong = tuple(_fix(t + timedelta(hours=1), 80, f"wrong-utc-{i}") for i, t in enumerate(closes))
    r = _run((*rows, *wrong), start=days[0], target=days[-1], cut=closes[-1])
    assert tuple(x.session for x in r.history) == days
    assert tuple(x.close_at for x in r.history) == closes
    assert tuple(x.fix for x in r.history) == rows
    assert all(x.status == "AVAILABLE" for x in r.history)
    _check_values(r, rows, days)


@pytest.mark.parametrize("day", sorted(EARLY))
def test_early_close_not_normal_close_and_holiday_prices_not_scheduled(day):
    index = DATES.index(day)
    cut = CLOSES[index]
    ordinary_end = replace(
        RAW[index],
        event_at=cut + timedelta(hours=3),
        available_at=cut + timedelta(hours=3),
        ingested_at=cut + timedelta(hours=3),
        ref="unreviewed-ordinary-close",
    )
    holiday = _fix(
        datetime(2026, 11, 26, 21, tzinfo=UTC)
        if day.month == 11
        else datetime(2026, 12, 25, 21, tzinfo=UTC),
        99,
        "other-instant",
    )
    args = {"target": day, "cut": cut}
    r = _run((*RAW, ordinary_end, holiday), **args)
    assert tuple(x.close_at for x in r.history) == CLOSES[: index + 1]
    assert r.history[-1].fix == RAW[index]
    _check_values(r, RAW[: index + 1], DATES[: index + 1])
    missing = _run(
        (*RAW[:index], *RAW[index + 1 :], ordinary_end), target=day, cut=cut + timedelta(hours=4)
    )
    assert (missing.history[-1].fix, missing.history[-1].reason) == (None, "no_visible_close")


@pytest.mark.parametrize(
    "prices",
    [
        tuple(
            (D("1e-128"), D("1e128"), D("3.333333333333333333333333333333333333"))[i % 3]
            for i in range(len(RAW))
        ),
        tuple(D(10**41 + i) for i in range(len(RAW))),
        tuple(D(f"{10**97 + (i * 7) % 17}e-98") for i in range(len(RAW))),
    ],
)
def test_exact_extreme_scale_and_context_independent_one_round_display(prices):
    rows = _raw(prices)
    with localcontext() as caller:
        caller.prec = 4
        caller.rounding = ROUND_DOWN
        caller.traps[Inexact] = caller.traps[Rounded] = True
        caller.flags[Rounded] = True
        before = dict(caller.flags), dict(caller.traps), caller.prec, caller.rounding
        actual = _run(rows)
        assert (dict(caller.flags), dict(caller.traps), caller.prec, caller.rounding) == before
    _check_values(actual, rows, DATES)
    assert actual == _run(rows)
    if prices[0] == D("1e-128"):
        assert all(-100 < m.value_exact for m in actual.roc)
        assert 0 < actual.rsi14.value_exact < 100


def test_extreme_negative_roc_rounded_minus_one_hundred_is_still_above_exact_minus_hundred():
    prices = [D("1e128")] * len(DATES)
    prices[-1] = D("1e-128")
    report = _run(_raw(prices))
    for metric in report.roc:
        assert metric.percent == -100 and -100 < metric.value_exact < 0
    assert report.rsi14.value_exact == report.rsi14.percent == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"start": date(2027, 1, 11)},
        {"start": datetime(2026, 11, 16, tzinfo=UTC)},
        {"cut": datetime(2027, 1, 8, 21)},
        {"series_id": ""},
        {"currency": ""},
        {"adjustment": ""},
        {"generation": ""},
        {"series_id": "x" * 257},
        {"series_id": True},
    ],
)
def test_invalid_declared_seed_calendar_cutoff_and_basis_rejected(kwargs):
    with pytest.raises(ValueError):
        _run(**kwargs)


def test_raw_and_session_capacity_exact_limits():
    # Actual calendar used solely to make a bound fixture. Chronological
    # correctness is independently asserted by the literal golden closes above.
    day = date(2024, 1, 2)
    stamps = []
    days = []
    while len(days) < 257:
        session = bounds(day, XNYS_VERSION)
        if session is not None:
            days.append(day)
            stamps.append(session[1])
        day += timedelta(days=1)
    rows = _raw(tuple(D(i + 1) for i in range(257)), tuple(stamps))
    allowed = _run(rows, start=days[0], target=days[255], cut=stamps[255])
    assert len(allowed.history) == 256
    _check_values(allowed, rows[:256], tuple(days[:256]))
    with pytest.raises(ValueError):
        _run(rows, start=days[0], target=days[256], cut=stamps[256])
    extra = replace(RAW[0], series_id="ignored")
    full = RAW + (extra,) * (8192 - len(RAW))
    assert _run(full) == _run()
    with pytest.raises(ValueError):
        _run((*full, extra))
    for wrong in (list(RAW), iter(RAW), RAW + (None,)):
        with pytest.raises(ValueError):
            _run(wrong)


def test_frozen_receipt_and_timezone_aliases_preserve_exact_admitted_facts():
    local = timezone(timedelta(hours=-5))
    alias = tuple(
        replace(
            row,
            event_at=row.event_at.astimezone(local),
            available_at=row.available_at.astimezone(local),
            ingested_at=row.ingested_at.astimezone(local),
        )
        for row in RAW
    )
    report = _run(alias, cut=CLOSES[-1].astimezone(local))
    assert report == _run()
    with pytest.raises(FrozenInstanceError):
        report.rsi14.percent = D(1)
    with pytest.raises(FrozenInstanceError):
        report.history[0].fix = None


@pytest.mark.parametrize(
    ("kwargs", "status", "reason"),
    [
        ({"start": date(2026, 11, 15)}, "EXCLUDED", "seed_session_closed"),
        ({"target": date(2026, 11, 26)}, "EXCLUDED", "target_session_closed"),
        ({"target": date(2026, 12, 25)}, "EXCLUDED", "target_session_closed"),
        ({"target": date(2027, 1, 1)}, "EXCLUDED", "target_session_closed"),
        ({"start": date(2023, 12, 29)}, "UNKNOWN", "calendar_out_of_range"),
        ({"target": date(2029, 1, 2)}, "UNKNOWN", "calendar_out_of_range"),
        (
            {"start": date(2026, 11, 15), "target": date(2027, 1, 9)},
            "EXCLUDED",
            "target_session_closed",
        ),
    ],
)
def test_closed_or_outside_reviewed_endpoints_never_roll_to_neighbor_session(
    kwargs, status, reason
):
    result = _run(**kwargs)
    assert not result.history
    for metric in (*result.roc, result.rsi14):
        _withheld(metric, status)
        assert metric.reason == reason and metric.required_sessions == ()


@pytest.mark.parametrize(
    "change",
    [
        {"revision": True},
        {"revision": 2**53},
        {"final": 1},
        {"price": D("1e129")},
        {"price": D("1e-129")},
        {"ref": "x" * 4097},
        {"ref": "가" * 1366},
        {"ref": " "},
    ],
)
def test_malformed_visible_matching_price_fact_rejected_but_not_invisible_or_foreign(change):
    # Invalid fact is at a matching scheduled close and within review range.
    old = RAW[5]
    bad = replace(old, **change)
    with pytest.raises(ValueError):
        _run((*RAW, bad))
    # Both clocks are mandatory; no invisible malformed fact can poison earlier result.
    assert _run((*RAW, replace(bad, ingested_at=CLOSES[-1] + US))) == _run()
    assert _run((*RAW, replace(bad, series_id="unselected-source"))) == _run()
    assert _run((*RAW, replace(bad, event_at=old.event_at - US))) == _run()
    # Earlier-than-target-close request must not inspect *any* price payload,
    # even an old visible same-series observation, and cannot use last close instead.
    assert _run((*RAW, bad), cut=CLOSES[-1] - US) == _run(cut=CLOSES[-1] - US)


def test_explicit_calendar_version_basis_and_reviewed_civil_span():
    result = _run()
    assert result.basis == BASIS and result.calendar_version == XNYS_VERSION
    assert (result.seed_start, result.target_session, result.as_of, result.target_close_at) == (
        DATES[0],
        DATES[-1],
        CLOSES[-1],
        CLOSES[-1],
    )
    for wrong in ("fixture-1", "latest", None):
        with pytest.raises(ValueError):
            _run(calendar_version=wrong)
    for wrong in (list(BASIS), BASIS[:3], (*BASIS, "extra"), None):
        with pytest.raises(ValueError):
            _run(basis=wrong)
    with pytest.raises(ValueError):
        _run(start=date(2024, 1, 2), target=DATES[-1])


@pytest.mark.parametrize("reverse_clocks", [False, True])
@pytest.mark.parametrize("reverse_tape", [False, True])
@pytest.mark.parametrize("final", [False, True])
def test_forged_fall_back_fold_clocks_compare_absolute_instants_and_normalize_evidence(
    reverse_clocks, reverse_tape, final
):
    # PriceFix's constructor normally converts every timestamp to UTC. Model
    # raw hydrated facts that bypass the constructor and retain ambiguous local times.
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    days = (date(2024, 10, 25), *(date(2024, 10, 28) + timedelta(days=i) for i in range(5)))
    closes = tuple(datetime(day.year, day.month, day.day, 20, tzinfo=UTC) for day in days)
    rows = _raw((100, 102, 101, 106, 98, 111), closes)
    early = datetime(2024, 11, 3, 5, 30, tzinfo=UTC)
    later = datetime(2024, 11, 3, 6, 30, tzinfo=UTC)
    fold0 = datetime(2024, 11, 3, 1, 30, tzinfo=ny, fold=0)
    fold1 = fold0.replace(fold=1)
    assert fold0 == fold1 and fold0.astimezone(UTC) == early and fold1.astimezone(UTC) == later
    a, b = (fold1, fold0) if reverse_clocks else (fold0, fold1)
    corrected = replace(
        rows[-1],
        revision=2,
        ref="dst-corrected",
        price=D(135),
        final=final,
        available_at=a,
        ingested_at=b,
    )
    raw = replace(corrected)
    object.__setattr__(raw, "event_at", raw.event_at.astimezone(ny))
    object.__setattr__(raw, "available_at", a)
    object.__setattr__(raw, "ingested_at", b)
    tape = (raw, *rows) if reverse_tape else (*rows, raw)
    opts = {"start": days[0], "target": days[-1]}
    for cut in (early - US, early, later - US):
        assert _run(tape, cut=cut, **opts) == _run(rows, cut=cut, **opts)
    for cut in (later, later + US, fold1):
        report = _run(tape, cut=cut, **opts)
        assert report == _run((*rows, corrected), cut=cut, **opts)
        chosen = report.history[-1].fix
        assert chosen == corrected and chosen.revision == 2
        assert all(
            getattr(chosen, k).tzinfo is UTC for k in ("event_at", "available_at", "ingested_at")
        )
        if final:
            assert report.roc[0].value_exact == 35
        else:
            _withheld(report.roc[0], "UNKNOWN")
            assert report.roc[0].reason == "not_final"


@pytest.mark.parametrize("clock", ["available_at", "ingested_at", "event_at"])
def test_forged_relevant_naive_clock_refused_but_unrelated_fact_inert(clock):
    old = RAW[5]
    bad = replace(old, revision=2, ref="forged-naive")
    object.__setattr__(bad, clock, getattr(bad, clock).replace(tzinfo=None))
    with pytest.raises(ValueError):
        _run((*RAW, bad))
    # Unrelated series cannot enter, even with unusable clocks.
    object.__setattr__(bad, "series_id", "foreign-series")
    assert _run((*RAW, bad)) == _run()
    # Before target close, no selected payload or clock is required.
    object.__setattr__(bad, "series_id", SERIES)
    assert _run((*RAW, bad), cut=CLOSES[-1] - US) == _run(cut=CLOSES[-1] - US)


def test_forged_future_revision_payload_is_not_read_before_both_utc_clocks():
    old = RAW[0]
    poison = replace(old, revision=2, ref="future-poison", ingested_at=CLOSES[-1] + US)
    object.__setattr__(poison, "price", "invalid-not-decimal")
    assert _run((*RAW, poison)) == _run()
    with pytest.raises(ValueError):
        _run((*RAW, poison), cut=CLOSES[-1] + US)

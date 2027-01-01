"""Independent exact sample return variance and fixed annualized synthetic volatility."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import (
    ROUND_DOWN,
    ROUND_FLOOR,
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    Inexact,
    Rounded,
    localcontext,
)
from fractions import Fraction
from math import isqrt
from random import Random
from zoneinfo import ZoneInfo

import pytest
from test_phase4_synthetic_close_indicators import BASIS, CLOSES, DATES, PRICES, RAW, US, _raw

from autoaxe.domain.synthetic_close_indicators import derive_synthetic_close_indicators
from autoaxe.domain.synthetic_close_volatility import derive_synthetic_close_volatility
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

D = Decimal
F = Fraction
RESULT_FIELDS = (
    "mean_return_exact",
    "mean_return_ratio",
    "sample_variance_exact",
    "sample_variance",
    "annualized_variance_exact",
    "annualized_variance",
    "daily_volatility_percent_exact",
    "daily_volatility_percent",
    "annualized_volatility_percent_exact",
    "annualized_volatility_percent",
)
CONTEXT34 = Context(prec=34, rounding=ROUND_HALF_EVEN)


def _run(rows=RAW, *, start=DATES[0], target=DATES[-1], cut=CLOSES[-1], **kwargs):
    args = {
        "basis": BASIS,
        "seed_start": start,
        "target_session": target,
        "as_of": cut,
        "rows": rows,
        **kwargs,
    }
    result = derive_synthetic_close_volatility(**args)
    assert result.close_indicators == derive_synthetic_close_indicators(**args)
    return result


def _d34(value):
    return Context(prec=34, rounding=ROUND_HALF_EVEN).divide(
        D(value.numerator), D(value.denominator)
    )


def _sqrt_oracle(squared):
    assert squared >= 0
    n, d = isqrt(squared.numerator), isqrt(squared.denominator)
    rational = F(n, d) if (n * n == squared.numerator and d * d == squared.denominator) else None
    # Independent high precision Decimal.sqrt, not product integer root helper.
    with localcontext(Context(prec=1200, rounding=ROUND_HALF_EVEN)):
        approx = (D(squared.numerator) / D(squared.denominator)).sqrt()
    shown = _d34(rational) if rational is not None else CONTEXT34.plus(approx)
    # Independent exact midpoint cell. No comparison of already-rounded
    # square roots; squared boundaries are rational even when root irrational.
    if shown:
        prev = CONTEXT34.next_minus(shown)
        after = CONTEXT34.next_plus(shown)
        left = (F(prev) + F(shown)) / 2
        right = (F(shown) + F(after)) / 2
        assert left * left <= squared <= right * right
        if squared == left * left or squared == right * right:
            # Align with the precision grid at a power-of-ten boundary.
            assert shown.as_tuple().digits[-1] % 2 == 0
    else:
        assert squared == 0
    return rational, shown


def _returns(rows):
    return tuple(
        (F(b.price) - F(a.price)) / F(a.price) for a, b in zip(rows[:-1], rows[1:], strict=True)
    )


def _oracle(rows):
    changes = _returns(rows[-21:])
    assert len(changes) == 20
    average = sum(changes, F(0)) / 20
    # Sample variance identity: sum of all unordered pair differences squared/(n(n-1)).
    # This is not the centered sum or E[x²]-E[x]² implementation.
    variance = sum((x - y) ** 2 for i, x in enumerate(changes) for y in changes[i + 1 :]) / 380
    annual = 252 * variance
    daily_root, daily_view = _sqrt_oracle(10000 * variance)
    annual_root, annual_view = _sqrt_oracle(10000 * annual)
    return (
        average,
        _d34(average),
        variance,
        _d34(variance),
        annual,
        _d34(annual),
        daily_root,
        daily_view,
        annual_root,
        annual_view,
    )


def _agg_withheld(result, status, reason, days):
    assert (result.status, result.reason, result.required_sessions) == (status, reason, days)
    assert all(getattr(result, x) is None for x in RESULT_FIELDS)


def _day_withheld(result, reason):
    assert (result.status, result.reason, result.return_exact, result.return_ratio) == (
        "UNKNOWN",
        reason,
        None,
        None,
    )


def _check_values(result, rows, days):
    rows = rows[-21:]
    days = days[-21:]
    assert (result.period, result.annualization_sessions, result.required_sessions) == (
        20,
        252,
        days,
    )
    assert tuple(x.session for x in result.returns) == days[1:]
    assert tuple(x.previous_session for x in result.returns) == days[:-1]
    for metric, want in zip(result.returns, _returns(rows), strict=True):
        assert (metric.status, metric.reason, metric.return_exact, metric.return_ratio) == (
            "AVAILABLE",
            None,
            want,
            _d34(want),
        )
        assert type(metric.return_exact) is F and type(metric.return_ratio) is D
    if len(rows) < 21:
        _agg_withheld(result, "WARMUP", "insufficient_declared_history", days)
    else:
        assert (result.status, result.reason) == ("AVAILABLE", None)
        actual = tuple(getattr(result, x) for x in RESULT_FIELDS)
        expected = _oracle(rows)
        assert actual == expected
        for i in range(0, len(actual), 2):
            if actual[i] is not None:
                assert type(actual[i]) is F
            assert type(actual[i + 1]) is D


def _strip_nested(result):
    return tuple(getattr(result, f.name) for f in fields(result) if f.name != "close_indicators")


def test_actual_pinned_reviewed_calendar_and_last_20_simple_return_sample_variance():
    r = _run()
    assert tuple(e.session for e in r.close_indicators.history) == DATES
    assert tuple(e.close_at for e in r.close_indicators.history) == CLOSES
    _check_values(r, RAW, DATES)
    assert tuple(e.session for e in r.returns) == DATES[-20:]
    change = _returns(RAW[-21:])
    variance = sum((x - r.mean_return_exact) ** 2 for x in change) / 19
    assert r.sample_variance_exact == variance
    assert r.sample_variance_exact != sum(x * x for x in change) / 20
    assert r.sample_variance_exact != sum((x - r.mean_return_exact) ** 2 for x in change) / 20
    assert r.annualized_variance_exact == 252 * r.sample_variance_exact
    assert r.annualized_volatility_percent_exact is None
    assert _run(RAW[::-1]) == r
    assert _strip_nested(_run(start=DATES[-21])) == _strip_nested(r)


@pytest.mark.parametrize("length", [1, 2, 5, 15, 19, 20, 21, 22, 37])
def test_20_return_warmup_needs_21_declared_sessions_no_implicit_old_close(length):
    i = len(DATES) - length
    r = _run(start=DATES[i])
    _check_values(r, RAW[i:], DATES[i:])
    assert r == _run(RAW[i:], start=DATES[i])
    assert len(r.returns) == min(length - 1, 20)


@pytest.mark.parametrize(
    ("shape", "constant_return"),
    [
        ("flat", F(0)),
        ("doubling", F(1)),
        ("halving", F(-1, 2)),
    ],
)
def test_constant_nonzero_return_or_flat_zero_volatility_known_not_unknown(shape, constant_return):
    if shape == "flat":
        prices = (D(9),) * len(DATES)
    elif shape == "doubling":
        prices = tuple(D(2**i) for i in range(len(DATES)))
    else:
        prices = tuple(D(2 ** (len(DATES) - 1 - i)) for i in range(len(DATES)))
    raw = _raw(prices)
    r = _run(raw)
    _check_values(r, raw, DATES)
    assert all(m.return_exact == constant_return for m in r.returns)
    assert r.mean_return_exact == constant_return
    assert (
        r.sample_variance_exact
        == r.annualized_variance_exact
        == r.daily_volatility_percent_exact
        == r.annualized_volatility_percent_exact
        == 0
    )
    assert r.daily_volatility_percent == r.annualized_volatility_percent == 0


def test_genuine_rational_daily_root_nonzero_and_irrational_annual_root():
    # 20 changes sum to zero and sum squares=19*(2/16)^2:
    # six nonzero ±6/16,±1/16,±1/16 changes. Generate exact terminating close path.
    series = (F(6, 16), F(-6, 16), F(1, 16), F(-1, 16), F(1, 16), F(-1, 16)) + (F(0),) * 14
    prices = [F(100)]
    for change in series:
        prices.append(prices[-1] * (1 + change))
    with localcontext(Context(prec=128, rounding=ROUND_HALF_EVEN)):
        tail = tuple(D(x.numerator) / D(x.denominator) for x in prices)
    raw = _raw(PRICES[:-21] + tail)
    r = _run(raw)
    _check_values(r, raw, DATES)
    assert _returns(raw[-21:]) == series
    assert r.mean_return_exact == 0 and r.sample_variance_exact == F(1, 64)
    assert r.daily_volatility_percent_exact == F(25, 2) and r.daily_volatility_percent == D("12.5")
    assert r.annualized_volatility_percent_exact is None and r.annualized_volatility_percent > 0


@pytest.mark.parametrize("index", [0, 10, 15, 16, 17, 18, 25, 30, 31, 32, 35, 36])
def test_old_gap_inert_required_gap_blocks_aggregate_but_adjacent_returns_diagnostic(
    index,
):
    absent = RAW[index]
    wrong = replace(absent, event_at=absent.event_at - US)
    foreign = replace(absent, series_id="foreign-series")
    r = _run((*RAW[:index], *RAW[index + 1 :], wrong, foreign))
    first = len(RAW) - 21
    if index < first:
        assert _strip_nested(r) == _strip_nested(_run())
        assert r.close_indicators.rsi14.status == "UNKNOWN"
    else:
        _agg_withheld(r, "UNKNOWN", "no_visible_close", DATES[-21:])
        for i, metric in enumerate(r.returns, first + 1):
            if i == index:
                _day_withheld(metric, "current_close_unavailable")
            elif i == index + 1:
                _day_withheld(metric, "prior_close_unavailable")
            else:
                assert metric.return_exact == _returns((RAW[i - 1], RAW[i]))[0]


def test_current_failure_precedes_prior_failure_and_warmup_precedes_missing_aggregate():
    r = _run((*RAW[:20], *RAW[22:]))
    first = len(RAW) - 21
    for index, reason in (
        (20, "current_close_unavailable"),
        (21, "current_close_unavailable"),
        (22, "prior_close_unavailable"),
    ):
        _day_withheld(r.returns[index - first - 1], reason)
    _agg_withheld(r, "UNKNOWN", "no_visible_close", DATES[-21:])
    r2 = _run((), start=DATES[-20])
    _agg_withheld(r2, "WARMUP", "insufficient_declared_history", DATES[-20:])
    for daily in r2.returns:
        _day_withheld(daily, "current_close_unavailable")


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"final": False}, "not_final"),
        ({"currency": "EUR"}, "price_basis_mismatch"),
        ({"adjustment": "raw"}, "price_basis_mismatch"),
        ({"generation": "new"}, "price_basis_mismatch"),
    ],
)
def test_pit_latest_visible_whole_close_withholds_required_return_no_fallback(
    clock, change, reason
):
    index = 22
    old = RAW[index]
    cut = CLOSES[-1] + US
    bad = replace(old, revision=2, ref="bad-latest", **change, **{clock: cut})
    tape = (bad, *RAW)
    assert _run(tape) == _run()
    report = _run(tape, cut=cut)
    _agg_withheld(report, "UNKNOWN", reason, DATES[-21:])
    first = len(RAW) - 21
    _day_withheld(report.returns[index - first - 1], "current_close_unavailable")
    _day_withheld(report.returns[index - first], "prior_close_unavailable")
    assert report.close_indicators.history[index].fix == bad
    restored = replace(old, revision=3, ref="restored", price=D(42), **{clock: cut + US})
    final = _run((restored, *tape), cut=cut + US)
    _check_values(final, (*RAW[:index], restored, *RAW[index + 1 :]), DATES)


def test_older_nonfinal_revision_before_suffix_does_not_poison_complete_volatility():
    bad = replace(RAW[0], revision=2, ref="nonfinal-old", final=False)
    actual = _run((*RAW, bad))
    assert actual.close_indicators.history[0].reason == "not_final"
    assert _strip_nested(actual) == _strip_nested(_run())


@pytest.mark.parametrize(
    "mode", ["tiny", "huge-ratios", "tiny-spread", "near-minus-one", "scale-neutral"]
)
def test_exact_extreme_ratio_variance_percent_and_hostile_caller_decimal_context(mode):
    if mode == "tiny":
        prices = tuple(D("1e-128") * D(i + 1) for i in range(len(DATES)))
    elif mode == "huge-ratios":
        prices = tuple(D("1e128") if i % 2 else D("1e-128") for i in range(len(DATES)))
    elif mode == "tiny-spread":
        prices = tuple(D(10**125 + (i * 17) % 29) for i in range(len(DATES)))
    elif mode == "near-minus-one":
        prices = (D("1e128"),) * (len(DATES) - 1) + (D("1e-128"),)
    else:
        prices = tuple(D(f"{int(p)}e120") for p in PRICES)
    raw = _raw(prices)
    with localcontext() as ambient:
        ambient.prec = 5
        ambient.rounding = ROUND_DOWN
        ambient.traps[Inexact] = ambient.traps[Rounded] = True
        ambient.flags[Rounded] = True
        before = (ambient.prec, ambient.rounding, dict(ambient.flags), dict(ambient.traps))
        r = _run(raw)
        assert (ambient.prec, ambient.rounding, dict(ambient.flags), dict(ambient.traps)) == before
    _check_values(r, raw, DATES)
    assert r == _run(raw)
    if mode == "tiny-spread":
        assert 0 < r.daily_volatility_percent < D("1e-120")
    if mode == "near-minus-one":
        assert r.returns[-1].return_ratio == -1 and r.returns[-1].return_exact > -1
    if mode == "huge-ratios":
        assert r.daily_volatility_percent > D("1e250")
    if mode == "scale-neutral":
        assert _strip_nested(r) == _strip_nested(_run())


@pytest.mark.parametrize("annual", [False, True])
def test_irrational_percent_root_direct_rounding_across_34_digit_midpoint(annual):
    # N=20 and only final return nonzero d => sample variance d²/20.
    # Construct adjacent decimal close inputs surrounding a real rounding
    # threshold for the specific (daily or annualized) percent, 1+5e-34.
    midpoint = D("1." + "0" * 33 + "5")
    annualization = 252 if annual else 1
    with localcontext(Context(prec=300, rounding=ROUND_HALF_EVEN)):
        threshold = midpoint * (D(20) / D(annualization)).sqrt() / 100
        floor = int((threshold * D(10**110)).to_integral_value(rounding=ROUND_FLOOR))
    target_square = F(midpoint) ** 2
    outputs = []
    for last_coeff in (floor, floor + 1):
        shifted = D(f"{10**110 + last_coeff}e-110")
        rows = _raw(PRICES[:-21] + (D(1),) * 20 + (shifted,))
        actual = _run(rows)
        _check_values(actual, rows, DATES)
        variance = actual.annualized_variance_exact if annual else actual.sample_variance_exact
        shown = actual.annualized_volatility_percent if annual else actual.daily_volatility_percent
        exact = (
            actual.annualized_volatility_percent_exact
            if annual
            else actual.daily_volatility_percent_exact
        )
        assert exact is None
        outputs.append((variance * 10000, shown))
    assert outputs[0][0] < target_square < outputs[1][0]
    assert outputs[0][1] == 1
    assert outputs[1][1] == D("1." + "0" * 32 + "1")


def test_seeded_bounded_paths_independent_exact_pairwise_variance_and_rounding_cell_oracle():
    rng = Random(87252)
    for _ in range(48):
        n = rng.randrange(21, 38)
        raw = _raw(
            tuple(D(f"{rng.randint(1, 10**18)}e{rng.randint(-40, 40)}") for _ in range(n)),
            CLOSES[-n:],
        )
        _check_values(_run(raw, start=DATES[-n]), raw, DATES[-n:])


@pytest.mark.parametrize("reverse_clocks", [False, True])
def test_forged_dst_fold_clocks_exact_visibility_in_utc_before_using_20_return_aggregate(
    reverse_clocks,
):
    end = date(2024, 11, 1)
    days = tuple(
        end - timedelta(days=i)
        for i in range(42, -1, -1)
        if (end - timedelta(days=i)).weekday() < 5
    )
    closes = tuple(datetime(d.year, d.month, d.day, 20, tzinfo=UTC) for d in days)
    rows = _raw(tuple(D(75 + (i * 31) % 44) for i in range(len(days))), closes)
    ny = ZoneInfo("America/New_York")
    a = datetime(2024, 11, 3, 1, 30, tzinfo=ny, fold=0)
    b = a.replace(fold=1)
    early, later = a.astimezone(UTC), b.astimezone(UTC)
    if reverse_clocks:
        a, b = b, a
    corrected = replace(rows[-1], revision=2, price=D(900), available_at=a, ingested_at=b)
    forged = replace(corrected)
    object.__setattr__(forged, "event_at", forged.event_at.astimezone(ny))
    object.__setattr__(forged, "available_at", a)
    object.__setattr__(forged, "ingested_at", b)
    args = {"start": days[0], "target": days[-1]}
    for cut in (early - US, early, later - US):
        assert _run((forged, *rows), cut=cut, **args) == _run(rows, cut=cut, **args)
    actual = _run((forged, *rows), cut=later, **args)
    _check_values(actual, (*rows[:-1], corrected), days)
    assert actual.close_indicators.history[-1].fix == corrected


def test_global_preclose_no_payload_read_future_foreign_inert_and_relevant_invalid_fail_closed():
    poison = replace(RAW[0], revision=2)
    object.__setattr__(poison, "price", "not-decimal")
    current = RAW[-1]
    future = replace(current, revision=2, final=False, ingested_at=CLOSES[-1] + US)
    ignored = replace(RAW[0], series_id="foreign", revision=2)
    object.__setattr__(ignored, "price", "not-decimal")
    before = _run((*RAW, poison), cut=CLOSES[-1] - US)
    _agg_withheld(before, "UNKNOWN", "target_not_closed", DATES[-21:])
    for diagnostic in before.returns:
        _day_withheld(diagnostic, "target_not_closed")
    assert all(e.fix is None for e in before.close_indicators.history)
    with pytest.raises(ValueError):
        _run((*RAW, poison))
    assert _run((*RAW, future, ignored)) == _run()
    late = _run((*RAW, future, ignored), cut=CLOSES[-1] + US)
    _agg_withheld(late, "UNKNOWN", "not_final", DATES[-21:])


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
def test_calendar_rejection_does_not_shift_to_previous_session(kwargs, status, reason):
    r = _run(**kwargs)
    _agg_withheld(r, status, reason, ())
    assert not r.returns


@pytest.mark.parametrize(
    ("days_text", "hours"),
    [
        ("2026-03-06 2026-03-09 2026-03-10", (21, 20, 20)),
        ("2026-10-30 2026-11-02 2026-11-03", (20, 21, 21)),
        ("2026-04-02 2026-04-06 2026-04-07", (20, 20, 20)),
        ("2025-01-08 2025-01-10 2025-01-13", (21, 21, 21)),
        ("2027-11-24 2027-11-26 2027-11-29", (21, 18, 21)),
    ],
)
def test_contiguous_reviewed_calendar_only_exact_previous_close_across_dst_and_holidays(
    days_text, hours
):
    days = tuple(date.fromisoformat(d) for d in days_text.split())
    closes = tuple(
        datetime(d.year, d.month, d.day, h, tzinfo=UTC) for d, h in zip(days, hours, strict=True)
    )
    rows = _raw((D(100), D(110), D(99)), closes)
    wrong = replace(rows[0], event_at=rows[0].event_at - US, price=D(10))
    result = _run((*rows, wrong), start=days[0], target=days[-1], cut=closes[-1])
    _check_values(result, rows, days)
    assert tuple(r.return_exact for r in result.returns) == (F(1, 10), F(-1, 10))


def test_s84_raw_and_calendar_bounds_frozen_metadata_and_timezone_compatibility():
    local = timezone(timedelta(hours=-5))
    aliases = tuple(
        replace(
            r,
            event_at=r.event_at.astimezone(local),
            available_at=r.available_at.astimezone(local),
            ingested_at=r.ingested_at.astimezone(local),
        )
        for r in RAW
    )
    actual = _run(aliases, cut=CLOSES[-1].astimezone(local))
    assert actual == _run()
    assert tuple(f.name for f in fields(actual)) == (
        "close_indicators",
        "period",
        "annualization_sessions",
        "status",
        "reason",
        "required_sessions",
        "returns",
        *RESULT_FIELDS,
    )
    with pytest.raises(FrozenInstanceError):
        actual.sample_variance = D(0)
    with pytest.raises(FrozenInstanceError):
        actual.returns[0].return_ratio = D(0)
    extra = replace(RAW[0], series_id="ignored")
    full = (*RAW, *((extra,) * (8192 - len(RAW))))
    assert _run(full) == actual
    with pytest.raises(ValueError):
        _run((*full, extra))
    for invalid in (list(RAW), (None,), iter(RAW)):
        with pytest.raises(ValueError):
            _run(invalid)
    for kwargs in (
        {"basis": list(BASIS)},
        {"calendar_version": "fixture-1"},
        {"cut": datetime(2027, 1, 8, 21)},
        {"start": date(2024, 1, 2)},
    ):
        with pytest.raises(ValueError):
            _run(**kwargs)
    day = date(2024, 1, 2)
    times = []
    while len(times) < 257:
        s = bounds(day, XNYS_VERSION)
        if s:
            times.append(s[1])
        day += timedelta(days=1)
    days = tuple(t.date() for t in times)
    rows = _raw(tuple(D(120 + (i * 31) % 46) for i in range(257)), tuple(times))
    result = _run(rows, start=days[0], target=days[255], cut=times[255])
    _check_values(result, rows[:256], days[:256])
    with pytest.raises(ValueError):
        _run(rows, start=days[0], target=days[256], cut=times[256])

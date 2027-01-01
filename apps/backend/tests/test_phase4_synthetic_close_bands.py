"""Independent exact-price MACD and Bollinger bands on the S84 synthetic PIT tape."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Context, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from math import isqrt
from random import Random
from zoneinfo import ZoneInfo

import pytest
from test_phase4_synthetic_close_indicators import BASIS, CLOSES, DATES, PRICES, RAW, US, _raw

from autoaxe.domain.synthetic_close_bands import derive_synthetic_close_bands
from autoaxe.domain.synthetic_close_indicators import derive_synthetic_close_indicators
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

D = Decimal
F = Fraction
MACD_NAMES = ("MACD_LINE", "MACD_SIGNAL", "MACD_HISTOGRAM")
BAND_NAMES = (
    "BOLLINGER_MEAN",
    "BOLLINGER_VARIANCE",
    "BOLLINGER_STDDEV",
    "BOLLINGER_LOWER",
    "BOLLINGER_UPPER",
)


def _run(rows=RAW, *, start=DATES[0], target=DATES[-1], cut=CLOSES[-1], **kwargs):
    args = {
        "basis": BASIS,
        "seed_start": start,
        "target_session": target,
        "as_of": cut,
        "rows": rows,
        **kwargs,
    }
    actual = derive_synthetic_close_bands(**args)
    assert actual.close_indicators == derive_synthetic_close_indicators(**args)
    return actual


def _d34(value):
    with localcontext(Context(prec=34, rounding=ROUND_HALF_EVEN)):
        return D(value.numerator) / D(value.denominator)


def _ema_oracle(values, span):
    """Nonrecursive exact finite weighed sum of SMA seed and all subsequent closes."""
    assert len(values) >= span
    weights = F(2, span + 1)
    decay = 1 - weights
    seed = sum(values[:span], F(0)) / span
    rest = values[span:]
    return seed * decay ** len(rest) + weights * sum(
        x * decay ** (len(rest) - 1 - i) for i, x in enumerate(rest)
    )


def _macd_oracle(prices):
    values = tuple(F(x) for x in prices)
    if len(values) < 26:
        return None, None, None
    # Recompute the two finite weighted sums for EACH historical MACD point;
    # no reuse of production recurrence, no signal before the ninth MACD point.
    lines = tuple(
        _ema_oracle(values[:i], 12) - _ema_oracle(values[:i], 26)
        for i in range(26, len(values) + 1)
    )
    last = lines[-1]
    if len(lines) < 9:
        return last, None, None
    signal = _ema_oracle(lines, 9)
    return last, signal, last - signal


def _root_exact(value):
    n = isqrt(value.numerator)
    d = isqrt(value.denominator)
    return F(n, d) if n * n == value.numerator and d * d == value.denominator else None


def _bands_oracle(prices):
    values = tuple(F(x) for x in prices[-20:])
    assert len(values) == 20
    mean = sum(values, F(0)) / 20
    # Independent pairwise-difference moment: avoids cancellation-prone
    # E[X²]-E[X]² and differs from centered-squares implementation.
    variance = sum((a - b) ** 2 for i, a in enumerate(values) for b in values[i + 1 :]) / 400
    exact_root = _root_exact(variance)
    exacts = (
        mean,
        variance,
        exact_root,
        None if exact_root is None else mean - 2 * exact_root,
        None if exact_root is None else mean + 2 * exact_root,
    )
    with localcontext(Context(prec=1200, rounding=ROUND_HALF_EVEN)):
        center = D(mean.numerator) / D(mean.denominator)
        var = D(variance.numerator) / D(variance.denominator)
        root = var.sqrt()
        displays_hi = (center, var, root, center - 2 * root, center + 2 * root)
        # Rational cases rounded directly once; for irrational cases independently
        # retain >1000 guard digits and round final result only (not the sqrt alone).
    displays = tuple(
        _d34(x) if x is not None else Context(prec=34, rounding=ROUND_HALF_EVEN).plus(y)
        for x, y in zip(exacts, displays_hi, strict=True)
    )
    return exacts, displays


def _withheld(metric, status, reason, days):
    assert (
        metric.status,
        metric.reason,
        metric.value_exact,
        metric.value,
        metric.required_sessions,
    ) == (
        status,
        reason,
        None,
        None,
        days,
    )


def _available(metric, exact, display, days):
    assert (
        metric.status,
        metric.reason,
        metric.value_exact,
        metric.value,
        metric.required_sessions,
    ) == (
        "AVAILABLE",
        None,
        exact,
        display,
        days,
    )
    if exact is not None:
        assert type(metric.value_exact) is F
    assert type(metric.value) is D


def _check_values(report, rows, days):
    assert tuple(x.name for x in report.macd) == MACD_NAMES
    assert tuple(x.name for x in report.bollinger) == BAND_NAMES
    prices = tuple(r.price for r in rows)
    for metric, want in zip(report.macd, _macd_oracle(prices), strict=True):
        if want is None:
            _withheld(metric, "WARMUP", "insufficient_declared_history", days)
        else:
            _available(metric, want, _d34(want), days)
    band_days = days[-20:]
    if len(rows) < 20:
        for metric in report.bollinger:
            _withheld(metric, "WARMUP", "insufficient_declared_history", band_days)
    else:
        exacts, displays = _bands_oracle(prices)
        for metric, exact, display in zip(report.bollinger, exacts, displays, strict=True):
            _available(metric, exact, display, band_days)


def test_actual_gold_calendar_exact_finite_weighted_macd_and_irrational_bollinger():
    r = _run()
    assert tuple(x.session for x in r.close_indicators.history) == DATES
    assert tuple(x.close_at for x in r.close_indicators.history) == CLOSES
    assert tuple(x.fix for x in r.close_indicators.history) == RAW
    _check_values(r, RAW, DATES)
    line, signal, hist = (x.value_exact for x in r.macd)
    assert line - signal == hist and hist != 0
    assert r.bollinger[2].value_exact is None and r.bollinger[2].value > 0
    assert r == _run(RAW[::-1])


@pytest.mark.parametrize("length", [1, 5, 12, 19, 20, 21, 25, 26, 27, 33, 34, 35, 37])
def test_20_bollinger_26_macd_line_34_signal_histogram_exact_warmup(length):
    i = len(RAW) - length
    result = _run(start=DATES[i])
    _check_values(result, RAW[i:], DATES[i:])
    assert result == _run(RAW[i:], start=DATES[i])
    ready = tuple(x.status == "AVAILABLE" for x in result.macd)
    assert ready == (length >= 26, length >= 34, length >= 34)
    assert all((x.status == "AVAILABLE") == (length >= 20) for x in result.bollinger)


@pytest.mark.parametrize("sign", [-1, 0, 1])
def test_constant_and_linear_paths_known_zero_and_signed_macd_not_ratios(sign):
    prices = tuple(D(100 + sign * i) for i in range(len(RAW)))
    r = _run(_raw(prices))
    _check_values(r, _raw(prices), DATES)
    # A linear ramp of +1/-1 each trading session has fixed lag difference 7,
    # from 12-vs-26 SMA seeding; signal is identical and histogram exactly zero.
    assert [x.value_exact for x in r.macd] == [7 * sign, 7 * sign, 0]
    if not sign:
        assert [x.value_exact for x in r.bollinger] == [100, 0, 0, 100, 100]
        assert all(x.status == "AVAILABLE" for x in (*r.macd, *r.bollinger))


def test_macd_uses_full_seed_not_last_26_or_last_34_prices_and_signal_sma_seed():
    raw = list(RAW)
    raw[0] = replace(raw[0], price=D(1), ref="old-seed-change")
    r = _run(tuple(raw))
    baseline = _run()
    _check_values(r, tuple(raw), DATES)
    assert r.macd != baseline.macd
    assert r.bollinger == baseline.bollinger
    assert r.close_indicators.roc == baseline.close_indicators.roc
    short = _run(start=DATES[-34])
    assert short.macd[1].value_exact != baseline.macd[1].value_exact
    hi = replace(RAW[-1], price=D(300), ref="last-rally")
    lo = replace(RAW[-1], price=D(1), ref="last-drop")
    rise = _run((*RAW[:-1], hi))
    fall = _run((*RAW[:-1], lo))
    assert rise.macd[-1].value_exact > 0 > fall.macd[-1].value_exact


def test_scale_and_translation_preserve_exact_macd_price_units_and_variance_square_units():
    baseline = _run()
    prices = tuple(D(int(p) * 7 + 31) for p in PRICES)
    transformed = _run(_raw(prices))
    _check_values(transformed, _raw(prices), DATES)
    for x, y in zip(baseline.macd, transformed.macd, strict=True):
        assert y.value_exact == 7 * x.value_exact
    assert transformed.bollinger[0].value_exact == 7 * baseline.bollinger[0].value_exact + 31
    assert transformed.bollinger[1].value_exact == 49 * baseline.bollinger[1].value_exact
    # Translated unscaled price series leaves MACD, width and variance unchanged.
    shifted = _run(_raw(tuple(D(int(p) + 10000) for p in PRICES)))
    assert [x.value_exact for x in shifted.macd] == [x.value_exact for x in baseline.macd]
    assert shifted.bollinger[1].value_exact == baseline.bollinger[1].value_exact


@pytest.mark.parametrize("missing", [0, 10, 16, 17, 18, 25, 31, 32, 35, 36])
def test_full_seed_macd_bad_older_gap_does_not_poison_recent_complete_bollinger_or_roc(missing):
    old = RAW[missing]
    wrong = replace(old, event_at=old.event_at - US, ref="not-an-exact-close")
    foreign = replace(old, series_id="not-designated")
    r = _run((*RAW[:missing], *RAW[missing + 1 :], wrong, foreign))
    assert r.close_indicators.history[missing].reason == "no_visible_close"
    for value in r.macd:
        _withheld(value, "UNKNOWN", "no_visible_close", DATES)
    if missing < len(RAW) - 20:
        assert r.bollinger == _run().bollinger
    else:
        for value in r.bollinger:
            _withheld(value, "UNKNOWN", "no_visible_close", DATES[-20:])
    for metric, period in zip(r.close_indicators.roc, (5, 10, 20), strict=True):
        assert (metric.status == "AVAILABLE") == (missing < len(RAW) - period - 1)


def test_warmup_precedes_missingness_for_longer_metrics_but_not_mature_shorter_metrics():
    i = len(RAW) - 28
    r = _run(RAW[i + 1 :], start=DATES[i])
    _withheld(r.macd[0], "UNKNOWN", "no_visible_close", DATES[i:])
    for value in r.macd[1:]:
        _withheld(value, "WARMUP", "insufficient_declared_history", DATES[i:])
    assert r.bollinger == _run().bollinger
    empty = _run((), start=DATES[-5])
    for value in (*empty.macd, *empty.bollinger):
        _withheld(value, "WARMUP", "insufficient_declared_history", DATES[-5:])


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
@pytest.mark.parametrize(
    "change,reason",
    [
        ({"final": False}, "not_final"),
        ({"currency": "EUR"}, "price_basis_mismatch"),
        ({"adjustment": "raw"}, "price_basis_mismatch"),
        ({"generation": "v2"}, "price_basis_mismatch"),
    ],
)
def test_latest_dual_clock_visible_revision_never_falls_back_on_nonfinal_or_basis_mismatch(
    clock, change, reason
):
    old = RAW[-7]
    at = CLOSES[-1] + US
    revised = replace(old, revision=2, ref="bad-latest", **{clock: at}, **change)
    tape = (revised, *RAW)
    assert _run(tape) == _run()
    result = _run(tape, cut=at)
    assert result.close_indicators.history[-7].fix == revised
    for value in result.macd:
        _withheld(value, "UNKNOWN", reason, DATES)
    for value in result.bollinger:
        _withheld(value, "UNKNOWN", reason, DATES[-20:])
    assert result.close_indicators.roc[0].status == "AVAILABLE"
    restored = replace(old, revision=3, price=D(333), ref="later-good", **{clock: at + US})
    good = _run((restored, *tape), cut=at + US)
    _check_values(good, (*RAW[:-7], restored, *RAW[-6:]), DATES)


@pytest.mark.parametrize(
    "tail",
    [
        [D(10)] * 10 + [D(30)] * 10,
        [D(1)] * 10 + [D(10)] * 10,
        [D("1e-128")] * 4 + [D("1e128")] * 16,
        [D(10**95)] * 10 + [D(3 * 10**95)] * 9 + [D(3 * 10**95 + 1)],
        [D(10**95)] * 9 + [D(10**95 + 1)] + [D(3 * 10**95)] * 10,
        [D(10**126 + i) for i in range(20)],
        [D(f"{10**99 + i * 3}e-101") for i in range(20)],
        [
            D("1e-128") if i % 3 == 0 else D("1e128") if i % 3 == 1 else D("7e-120")
            for i in range(20)
        ],
    ],
    ids=[
        "exact-zero",
        "negative",
        "extreme-rational-cancellation",
        "irrational-negative-cancel",
        "irrational-positive-cancel",
        "tiny-spread-on-huge-base",
        "tiny-spread",
        "mixed-exponents",
    ],
)
def test_bollinger_population_variance_exact_square_and_irrational_extreme_rounding(tail):
    prices = PRICES[:-20] + tuple(tail)
    rows = _raw(prices)
    with localcontext() as hostile:
        hostile.prec = 5
        hostile.rounding = ROUND_DOWN
        hostile.traps[Inexact] = hostile.traps[Rounded] = True
        hostile.flags[Rounded] = True
        before = (hostile.prec, hostile.rounding, dict(hostile.flags), dict(hostile.traps))
        actual = _run(rows)
        assert (hostile.prec, hostile.rounding, dict(hostile.flags), dict(hostile.traps)) == before
    _check_values(actual, rows, DATES)
    assert actual == _run(rows)
    center, var, stddev, lower, upper = actual.bollinger
    assert var.value >= 0 and stddev.value >= 0 and lower.value <= center.value <= upper.value
    if tail[0] == 10 and tail[-1] == 30:
        assert lower.value_exact == lower.value == 0
    if tail[0] == 1 and tail[-1] == 10:
        assert lower.value_exact == F(-7, 2)
    if tail.count(D("1e-128")) == 4 and tail.count(D("1e128")) == 16:
        assert lower.value_exact == F(1, 10**128) and lower.value == D("1e-128")
    if tail[0] == D(10**95):
        assert lower.value_exact is None and lower.value != 0


def test_seeded_exact_ema_and_independent_pairwise_moment_oracle_on_varied_paths():
    rng = Random(845)
    for _ in range(24):
        length = rng.randrange(34, 38)
        price = tuple(
            D(f"{rng.randrange(1, 10**20)}e{rng.randrange(-25, 26)}") for _ in range(length)
        )
        rows = _raw(price, CLOSES[-length:])
        _check_values(_run(rows, start=DATES[-length]), rows, DATES[-length:])


def test_preclose_calendar_gate_refuses_forged_matching_payload_no_partial_old_close_fallback():
    bad = replace(RAW[0], ref="conflict-in-history")
    poison = replace(RAW[1], revision=2)
    object.__setattr__(poison, "price", "not-decimal")
    result = _run((*RAW, bad, poison), cut=CLOSES[-1] - US)
    for x in result.macd:
        _withheld(x, "UNKNOWN", "target_not_closed", DATES)
    for x in result.bollinger:
        _withheld(x, "UNKNOWN", "target_not_closed", DATES[-20:])
    assert all(x.fix is None for x in result.close_indicators.history)
    with pytest.raises(ValueError):
        _run((*RAW, bad))
    with pytest.raises(ValueError):
        _run((*RAW, poison))


@pytest.mark.parametrize(
    ("start", "target", "status", "reason"),
    [
        (date(2026, 11, 15), DATES[-1], "EXCLUDED", "seed_session_closed"),
        (DATES[0], date(2027, 1, 1), "EXCLUDED", "target_session_closed"),
        (date(2023, 12, 29), DATES[-1], "UNKNOWN", "calendar_out_of_range"),
    ],
)
def test_calendar_endpoint_exclusion_no_shift(start, target, status, reason):
    r = _run(start=start, target=target)
    for m in (*r.macd, *r.bollinger):
        _withheld(m, status, reason, ())
    assert not r.close_indicators.history


@pytest.mark.parametrize("reverse_clocks", [False, True])
def test_forged_dst_fold_evidence_and_future_poison_do_not_enter_macd_or_bands(reverse_clocks):
    # Golden 37-session calendar already checks holiday/early closes; here use
    # 36 continuous reviewed trading sessions ending Nov1 2024 at EDT close.
    end = date(2024, 11, 1)
    days = tuple(
        end - timedelta(days=i)
        for i in range(49, -1, -1)
        if (end - timedelta(days=i)).weekday() < 5
    )
    assert len(days) >= 34
    at = tuple(datetime(d.year, d.month, d.day, 20, tzinfo=UTC) for d in days)
    prices = tuple(D(80 + (i * 11) % 25) for i in range(len(days)))
    rows = _raw(prices, at)
    ny = ZoneInfo("America/New_York")
    a = datetime(2024, 11, 3, 1, 30, tzinfo=ny, fold=0)
    b = a.replace(fold=1)
    cut = a.astimezone(UTC)
    later = b.astimezone(UTC)
    if reverse_clocks:
        a, b = b, a
    normalized = replace(rows[-1], revision=2, price=D(500), available_at=a, ingested_at=b)
    forged = replace(normalized)
    object.__setattr__(forged, "event_at", forged.event_at.astimezone(ny))
    object.__setattr__(forged, "available_at", a)
    object.__setattr__(forged, "ingested_at", b)
    poison = replace(forged, revision=3, ingested_at=later + US)
    object.__setattr__(poison, "price", "future-malformed")
    args = {"start": days[0], "target": days[-1]}
    for c in (cut - US, cut, later - US):
        assert _run((forged, *rows, poison), cut=c, **args) == _run(rows, cut=c, **args)
    new = _run((forged, *rows, poison), cut=later, **args)
    _check_values(new, (*rows[:-1], normalized), days)
    assert new.close_indicators.history[-1].fix == normalized
    with pytest.raises(ValueError):
        _run((forged, *rows, poison), cut=later + US, **args)


def test_bounded_raw_and_declared_session_caps_shared_with_s84_contract():
    extra = replace(RAW[0], series_id="irrelevant")
    full = (*RAW, *((extra,) * (8192 - len(RAW))))
    assert _run(full) == _run()
    with pytest.raises(ValueError):
        _run((*full, extra))
    for invalid in (list(RAW), (None,), iter(RAW)):
        with pytest.raises(ValueError):
            _run(invalid)
    for invalid in (list(BASIS), BASIS[:3], None):
        with pytest.raises(ValueError):
            _run(basis=invalid)
    with pytest.raises(ValueError):
        _run(calendar_version="fixture-1")
    with pytest.raises(ValueError):
        _run(start=date(2024, 1, 2))
    day = date(2024, 1, 2)
    times = []
    while len(times) < 257:
        session = bounds(day, XNYS_VERSION)
        if session:
            times.append(session[1])
        day += timedelta(days=1)
    rows = _raw(tuple(D(127 + (i * 37) % 41) for i in range(257)), tuple(times))
    days = tuple(t.date() for t in times)
    r = _run(rows, start=days[0], target=days[255], cut=times[255])
    _check_values(r, rows[:256], days[:256])
    with pytest.raises(ValueError):
        _run(rows, start=days[0], target=days[256], cut=times[256])


def test_receipt_frozen_and_only_close_proof_and_indicators_no_execution_or_broker():
    r = _run()
    assert tuple(f.name for f in fields(r)) == ("close_indicators", "macd", "bollinger")
    for metric in (*r.macd, *r.bollinger):
        assert tuple(f.name for f in fields(metric)) == (
            "name",
            "status",
            "reason",
            "value_exact",
            "value",
            "required_sessions",
        )
        with pytest.raises(FrozenInstanceError):
            metric.value = D(1)


def test_irrational_band_rounding_on_opposite_sides_of_34_digit_halfway_cut():
    midpoint = D("1." + "0" * 33 + "5")
    shifted = D("1." + "0" * 33 + "5" + "0" * (120 - 34 - 1) + "1")
    assert F(shifted) - F(midpoint) == F(1, 10**120)
    rows = _raw(PRICES[:-20] + (midpoint,) * 19 + (shifted,))
    result = _run(rows)
    _check_values(result, rows, DATES)
    lower, upper = result.bollinger[-2:]
    assert lower.value_exact is upper.value_exact is None
    assert lower.value == D(1)
    assert upper.value == D("1." + "0" * 32 + "1")


@pytest.mark.parametrize("perturb", [-1, 0, 1])
def test_near_zero_lower_exact_sign_through_120_orders_of_cancellation(perturb):
    # Mean=4e120, standard deviation=2e120 at the unperturbed boundary.
    # One price unit on one high close changes the sign of lower; never
    # round sigma independently before subtraction and never clamp negative.
    lo = 3 * 10**120
    hi = 8 * 10**120
    tail = tuple(map(D, [lo] * 16 + [hi] * 3 + [hi + perturb]))
    rows = _raw(PRICES[:-20] + tail)
    result = _run(rows)
    _check_values(result, rows, DATES)
    lower = result.bollinger[-2]
    assert (lower.value > 0) - (lower.value < 0) == -perturb
    if perturb == 0:
        assert lower.value_exact == lower.value == 0
    else:
        assert lower.value_exact is None and lower.value != 0

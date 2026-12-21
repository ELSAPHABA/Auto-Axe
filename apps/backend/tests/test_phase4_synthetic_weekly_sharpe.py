"""Independent S22-backed checks of sample Sharpe on complete synthetic UTC weeks."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Context, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from itertools import combinations
from random import Random

import pytest

from autoaxe.domain.realized_equity import RealizedTrade
from autoaxe.domain.synthetic_weekly_sharpe import summarize_weekly_sharpe
from autoaxe.domain.weekly_realized_returns import (
    WeekCoverage,
    WeeklyRealizedReturns,
    summarize_weekly_realized_returns,
)

D = Decimal
F = Fraction
START = datetime(2026, 10, 25, 12, tzinfo=UTC)
WEEK = timedelta(days=7)
HIGH = Context(prec=200, rounding=ROUND_HALF_EVEN, Emin=-999_999, Emax=999_999, traps=[])
FINAL = Context(prec=34, rounding=ROUND_HALF_EVEN, Emin=-999_999, Emax=999_999, traps=[])


def _rows(*nets, opening="100", covered=None) -> WeeklyRealizedReturns:
    # None in nets means confirmed no close, not incomplete evidence.
    if covered is None:
        covered = [True] * len(nets)
    cuts = [START + n * WEEK for n in range(1, len(nets) + 1)]
    return summarize_weekly_realized_returns(
        start_at=START,
        opening_balance=D(opening),
        currency="USD",
        coverage=tuple(WeekCoverage(t, flag) for t, flag in zip(cuts, covered, strict=True)),
        trades=tuple(
            RealizedTrade(t, "USD", D(net))
            for t, net in zip(cuts, nets, strict=True)
            if net is not None
        ),
    )


def _rounded(x: Fraction) -> Decimal:
    return FINAL.divide(D(x.numerator), D(x.denominator))


def _signed_root(squared: Fraction, sign: Fraction) -> Decimal:
    # Independent oracle: take the sign outside the high-precision root of a
    # single exact rational. Don't annualize an already rounded weekly Sharpe.
    root = HIGH.sqrt(HIGH.divide(D(squared.numerator), D(squared.denominator)))
    return FINAL.plus(root.copy_negate() if sign < 0 else root)


def _oracle(rates: list[Fraction], risk_free: Fraction, periods: int):
    n = len(rates)
    mean = sum(rates, F(0)) / n - risk_free
    # Pairwise-difference identity, no centered floating-point sum.
    var = sum(((a - b) ** 2 for a, b in combinations(rates, 2)), F(0)) / (n * (n - 1))
    ratio_sq = mean**2 / var
    return (
        _rounded(mean),
        _rounded(var),
        _signed_root(ratio_sq, mean),
        _signed_root(ratio_sq * periods, mean),
    )


def _metrics(report):
    return (
        report.mean_excess_return,
        report.sample_variance,
        report.weekly_sharpe,
        report.annualized_sharpe,
    )


@pytest.mark.parametrize(
    ("rf", "scale", "weekly", "annual"),
    [
        ("0.03", 25, ".7", "3.5"),
        (".1", 25, "0", "0"),
        (".13", 25, "-.3", "-1.5"),
        ("-.03", 1, "1.3", "1.3"),
    ],
)
def test_sample_denominator_explicit_policy_and_confirmed_zero_week(rf, scale, weekly, annual):
    rows = _rows(None, 10, 22)
    assert [r.return_fraction for r in rows.weeks] == [0, D(".1"), D(".2")]
    assert rows.weeks[0].trade_count == 0
    out = summarize_weekly_sharpe(returns=rows, weekly_risk_free=D(rf), periods_per_year=scale)
    assert (out.currency, out.week_count, out.weekly_risk_free, out.periods_per_year) == (
        "USD",
        3,
        D(rf),
        scale,
    )
    assert out.status == "OK"
    assert out.sample_variance == D(".01")  # SD .1 with n-1, not population SD.
    assert (out.weekly_sharpe, out.annualized_sharpe) == (D(weekly), D(annual))
    rates = [F(0), F(1, 10), F(1, 5)]
    assert _metrics(out) == _oracle(rates, F(D(rf)), scale)


def test_equal_displayed_returns_have_nonzero_exact_variance():
    # A compounded 10% and just over 10%. Both weekly reports display 0.1.
    second_net = D("0.11" + "0" * 75 + "1")
    rows = _rows(".1", second_net, opening="1")
    assert [r.return_fraction for r in rows.weeks] == [D(".1")] * 2
    actual_rates = [F(1, 10), F(second_net) / F(11, 10)]
    out = summarize_weekly_sharpe(returns=rows, weekly_risk_free=D(".1"), periods_per_year=2)
    assert out.status == "OK"
    assert out.sample_variance is not None and out.sample_variance > 0
    assert _metrics(out) == _oracle(actual_rates, F(1, 10), 2)
    assert out.annualized_sharpe == 1


def test_negative_ending_in_final_week_is_not_a_nonpositive_opening():
    rows = _rows(None, -150)
    assert rows.weeks[-1].ending_balance == -50
    out = summarize_weekly_sharpe(returns=rows, weekly_risk_free=D(0), periods_per_year=2)
    assert out.status == "OK" and out.annualized_sharpe == -1


@pytest.mark.parametrize(
    ("nets", "coverage", "status"),
    [
        ((3,), (True,), "INSUFFICIENT_WEEKS"),
        ((3,), (False,), "INCOMPLETE_COVERAGE"),
        ((1, 2, 3, 4), (True, True, False, True), "INCOMPLETE_COVERAGE"),
        ((-100, 5, 10, 3), (True,) * 4, "NONPOSITIVE_OPENING"),
        ((-150, 75, 10), (True,) * 3, "NONPOSITIVE_OPENING"),
        ((-100, 5, 10), (True, True, False), "INCOMPLETE_COVERAGE"),
    ],
)
def test_unavailable_cohorts_are_never_shortened_or_filled(nets, coverage, status):
    rows = _rows(*nets, covered=coverage)
    out = summarize_weekly_sharpe(returns=rows, weekly_risk_free=D(0), periods_per_year=52)
    assert out.status == status and out.week_count == len(nets)
    assert _metrics(out) == (None,) * 4


@pytest.mark.parametrize(
    ("nets", "rf", "mean"),
    [((None, None), "0", "0"), ((None,) * 256, ".05", "-.05"), ((10, 11), ".03", ".07")],
)
def test_zero_variance_does_not_return_infinity(nets, rf, mean):
    out = summarize_weekly_sharpe(returns=_rows(*nets), weekly_risk_free=D(rf), periods_per_year=52)
    assert out.status == "ZERO_VARIANCE" and out.week_count == len(nets)
    assert _metrics(out) == (D(mean), D(0), None, None)


def test_fixed_seed_pairwise_fraction_oracle_from_independent_cashflows():
    rng = Random(230412)
    for cohort in range(32):
        nets = [rng.randrange(-30, 51) for _ in range(3 + cohort % 8)] + [0, 1]
        balance = F(1000)
        rates = []
        for net in nets:
            rates.append(F(net) / balance)
            balance += net
        risk = D(("0.001", "-.002", "0")[cohort % 3])
        periods = (1, 25, 52, 366)[cohort % 4]
        out = summarize_weekly_sharpe(
            returns=_rows(*nets, opening="1000"), weekly_risk_free=risk, periods_per_year=periods
        )
        assert out.status == "OK" and _metrics(out) == _oracle(rates, F(risk), periods)


@pytest.mark.parametrize("sticky", [False, True])
def test_result_isolated_from_caller_decimal_flags_and_traps(sticky):
    rows = _rows(None, 10, 22)
    oracle = _oracle([F(0), F(1, 10), F(1, 5)], F(3, 100), 52)
    with localcontext() as caller:
        caller.prec, caller.rounding, caller.Emin, caller.Emax = 2, ROUND_DOWN, -2, 2
        caller.traps[Inexact] = caller.traps[Rounded] = True
        caller.flags[Inexact] = caller.flags[Rounded] = sticky
        before = (caller.flags.copy(), caller.traps.copy(), caller.prec, caller.rounding)
        out = summarize_weekly_sharpe(returns=rows, weekly_risk_free=D(".03"), periods_per_year=52)
        after = (caller.flags.copy(), caller.traps.copy(), caller.prec, caller.rounding)
    assert out.status == "OK" and _metrics(out) == oracle and before == after


@pytest.mark.parametrize("bad", [True, 0, -1, 367, 52.0, D(52)])
def test_reject_invalid_period_count(bad):
    with pytest.raises(ValueError):
        summarize_weekly_sharpe(
            returns=_rows(None, None), weekly_risk_free=D(0), periods_per_year=bad
        )


@pytest.mark.parametrize(
    "bad", [0.01, "0.01", D("NaN"), D("Infinity"), D("1.01"), D("-1.1"), D("1E-129")]
)
def test_reject_invalid_weekly_rate(bad):
    with pytest.raises(ValueError):
        summarize_weekly_sharpe(
            returns=_rows(None, None), weekly_risk_free=bad, periods_per_year=52
        )


def test_public_report_must_still_be_on_an_ordered_contiguous_consistent_grid():
    rows = _rows(10, 11, 1)
    a, b, c = rows.weeks
    bad_series = [
        (a, c),  # consecutive surviving rows cannot silently bridge a missing cut
        (a, a, b),
        (b, a, c),
        (replace(a, start_at=a.start_at + timedelta(hours=1)), b, c),
        (a, replace(b, opening_balance=D("120"), ending_balance=D("131")), c),
        (a,) * 257,
    ]
    for weeks in bad_series:
        with pytest.raises(ValueError):
            summarize_weekly_sharpe(
                returns=replace(rows, weeks=weeks), weekly_risk_free=D("0"), periods_per_year=52
            )


def test_no_policy_defaults():
    with pytest.raises(TypeError):
        summarize_weekly_sharpe(returns=_rows(None, 1), periods_per_year=52)
    with pytest.raises(TypeError):
        summarize_weekly_sharpe(returns=_rows(None, 1), weekly_risk_free=D(0))


def test_explicit_empty_return_cohort_is_insufficient_not_zero_risk():
    rows = replace(_rows(None), weeks=())
    out = summarize_weekly_sharpe(returns=rows, weekly_risk_free=D(0), periods_per_year=52)
    assert out.status == "INSUFFICIENT_WEEKS" and out.week_count == 0
    assert _metrics(out) == (None,) * 4

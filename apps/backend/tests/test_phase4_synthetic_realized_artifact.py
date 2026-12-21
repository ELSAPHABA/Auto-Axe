"""Independent canonical v1 wire contracts for an offline synthetic realized report."""

import io
import json
import socket
from collections.abc import Sequence
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal, Inexact, localcontext
from fractions import Fraction
from hashlib import sha256

import pytest

from autoaxe.domain.realized_equity import RealizedTrade
from autoaxe.domain.synthetic_realized_artifact import (
    SyntheticRealizedArtifact,
    build_synthetic_realized_artifact,
)
from autoaxe.domain.weekly_realized_returns import WeekCoverage

START = datetime(2026, 10, 25, 12, tzinfo=UTC)
WEEK = timedelta(days=7)
TICK = timedelta(microseconds=1)
OFFSET = timezone(timedelta(hours=5, minutes=45))
D = Decimal
OPENING, RISK_FREE = D(100), D(".01")
GOLDEN_SHA256 = "3a5f986432ae796f64f4a446b46442c32127fc7036f6327603a60ee7e6266574"


def _cut(i: int) -> datetime:
    return START + i * WEEK


def _coverage(*known: bool) -> tuple[WeekCoverage, ...]:
    return tuple(WeekCoverage(_cut(i), complete) for i, complete in enumerate(known, 1))


def _trade(at: datetime, value: str) -> RealizedTrade:
    return RealizedTrade(at, "USD", D(value))


def _build(
    coverage: Sequence[WeekCoverage],
    trades: Sequence[RealizedTrade] = (),
    *,
    start: datetime = START,
    opening: Decimal = OPENING,
    currency: str = "USD",
    risk_free: Decimal = RISK_FREE,
    periods: int = 25,
) -> SyntheticRealizedArtifact:
    return build_synthetic_realized_artifact(
        start_at=start,
        opening_balance=opening,
        currency=currency,
        coverage=coverage,
        trades=trades,
        weekly_risk_free=risk_free,
        periods_per_year=periods,
    )


def _unique_object(pairs):
    result = dict(pairs)
    assert len(result) == len(pairs), "wire object repeated a field"
    return result


def _reject_non_integer_json_number(text):
    pytest.fail(f"decimal/nonfinite value was encoded as a JSON number: {text}")


def _decode(artifact: SyntheticRealizedArtifact):
    assert type(artifact.canonical_json) is bytes
    fields = json.loads(
        artifact.canonical_json.decode("utf-8"),
        object_pairs_hook=_unique_object,
        parse_float=_reject_non_integer_json_number,
        parse_constant=_reject_non_integer_json_number,
    )
    assert artifact.canonical_json == _wire(fields)
    assert artifact.sha256 == sha256(artifact.canonical_json).hexdigest()
    return fields


def _wire(fields) -> bytes:
    return json.dumps(fields, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )


def _idle_golden_payload():
    left, right = "2026-10-25T12:00:00.000000Z", "2026-11-01T12:00:00.000000Z"
    drawdown = {
        "peak_at": left,
        "trough_at": left,
        "peak_balance": "100",
        "trough_balance": "100",
        "amount": "0",
        "fraction": "0",
    }
    return {
        "format_version": "synthetic-realized-report-v1",
        "currency": "USD",
        "start_at": left,
        "end_at": right,
        "opening_balance": "100",
        "status": "COMPLETE",
        "gaps": [],
        "trade_log": [],
        "weekly_returns": [
            {
                "start_at": left,
                "end_at": right,
                "complete": True,
                "trade_count": 0,
                "net": "0",
                "opening_balance": "100",
                "ending_balance": "100",
                "return_fraction": "0",
            }
        ],
        "weekly_sharpe": {
            "status": "INSUFFICIENT_WEEKS",
            "week_count": 1,
            "weekly_risk_free": "0.01",
            "periods_per_year": 25,
            "mean_excess_return": None,
            "sample_variance": None,
            "weekly_sharpe": None,
            "annualized_sharpe": None,
        },
        "close_activity": {
            "weeks": [
                {"start_at": left, "end_at": right, "status": "CONFIRMED_IDLE", "trade_count": 0}
            ],
            "active_count": 0,
            "confirmed_idle_count": 1,
            "unknown_count": 0,
            "longest_active_run": 0,
            "longest_confirmed_idle_run": 1,
            "longest_unknown_run": 0,
        },
        "equity": {
            "points": [{"at": left, "balance": "100"}],
            "max_absolute_drawdown": drawdown,
            "max_relative_drawdown": drawdown,
        },
        "payoff": {
            "win_count": 0,
            "loss_count": 0,
            "zero_count": 0,
            "total_gain": "0",
            "total_loss": "0",
            "net": "0",
            "average_win": None,
            "average_loss": None,
            "payoff_ratio": None,
        },
    }


def test_fixed_v1_golden_bytes_order_schema_and_functional_checksum():
    result = _build(_coverage(True))
    independently_mapped = _wire(_idle_golden_payload())
    assert len(independently_mapped) == 1517
    assert sha256(independently_mapped).hexdigest() == GOLDEN_SHA256
    assert result.canonical_json == independently_mapped
    assert result.sha256 == GOLDEN_SHA256
    assert _decode(result) == _idle_golden_payload()
    assert _build(list(_coverage(True))) == result
    with pytest.raises(FrozenInstanceError):
        result.canonical_json = b"{}"


def test_equivalent_decimal_and_date_spellings_survive_hostile_context_with_no_io(monkeypatch):
    originals = tuple(
        _trade(t, x)
        for t, x in (
            (START + TICK, "10.250"),
            (_cut(1), "-0.000"),
            (_cut(2), "-3.25"),
        )
    )
    iso_equivalent = tuple(
        _trade(t.closed_at.astimezone(OFFSET), value)
        for t, value in zip(
            originals,
            ("1025e-2", "0e-512", "-3250e-3"),
            strict=True,
        )
    )
    expected = _build(_coverage(True, True), originals)
    offsets = tuple(WeekCoverage(_cut(i).astimezone(OFFSET), True) for i in (1, 2))

    def reject_io(*args, **kwargs):
        pytest.fail("pure artifact builder attempted filesystem or network I/O")

    with localcontext() as caller, monkeypatch.context() as guard:
        caller.prec, caller.Emin, caller.Emax, caller.rounding = 2, -3, 3, ROUND_DOWN
        caller.traps[Inexact] = caller.flags[Inexact] = True
        before = (dict(caller.flags), dict(caller.traps))
        guard.setattr("builtins.open", reject_io)
        guard.setattr(io, "open", reject_io)
        guard.setattr(socket.socket, "connect", reject_io)
        actual = _build(
            offsets,
            iso_equivalent,
            start=START.astimezone(OFFSET),
            opening=D("1.000e2"),
            risk_free=D("100e-4"),
        )
        assert (caller.prec, caller.Emin, caller.Emax, caller.rounding) == (2, -3, 3, ROUND_DOWN)
        assert (dict(caller.flags), dict(caller.traps)) == before
    assert actual == expected
    wire = _decode(actual)
    assert wire["trade_log"] == [
        {"closed_at": "2026-10-25T12:00:00.000001Z", "net": "10.25"},
        {"closed_at": "2026-11-01T12:00:00.000000Z", "net": "0"},
        {"closed_at": "2026-11-08T12:00:00.000000Z", "net": "-3.25"},
    ]
    assert wire["payoff"]["net"] == "7"
    assert wire["equity"]["points"][-1]["balance"] == "107"


def test_gap_fragment_metadata_never_affects_disclosed_bytes_or_checksum():
    coverage = _coverage(True, False, True, True)
    before, later = _trade(_cut(1), "5"), _trade(_cut(3), "0")
    witness = _build(coverage, (before, later))
    hidden1 = (_trade(_cut(1) + TICK, "1e260"), _trade(_cut(2), "-5"))
    hidden2 = (_trade(_cut(2) - TICK, "1e-512"),)
    assert _build(coverage, (before, *hidden1, later)) == witness
    assert _build(coverage, (before, *hidden2, later)) == witness
    payload = _decode(witness)
    assert payload["status"] == "INCOMPLETE_COVERAGE"
    assert payload["equity"] is payload["payoff"] is None
    assert payload["gaps"] == [
        {
            "start_at": "2026-11-01T12:00:00.000000Z",
            "end_at": "2026-11-08T12:00:00.000000Z",
        }
    ]
    assert [trade["net"] for trade in payload["trade_log"]] == ["5", "0"]
    unknown = payload["weekly_returns"][1]
    assert unknown["complete"] is False
    assert [
        unknown[k]
        for k in (
            "trade_count",
            "net",
            "opening_balance",
            "ending_balance",
            "return_fraction",
        )
    ] == [None] * 5
    later_active, idle = payload["weekly_returns"][2:]
    assert (later_active["trade_count"], later_active["net"], later_active["return_fraction"]) == (
        1,
        "0",
        None,
    )
    assert (idle["trade_count"], idle["net"], idle["return_fraction"]) == (0, "0", None)
    assert [w["status"] for w in payload["close_activity"]["weeks"]] == [
        "ACTIVE",
        "UNKNOWN",
        "ACTIVE",
        "CONFIRMED_IDLE",
    ]
    assert payload["weekly_sharpe"]["status"] == "INCOMPLETE_COVERAGE"
    assert payload["weekly_sharpe"]["annualized_sharpe"] is None


def test_bytes_bind_precise_close_date_visible_net_coverage_and_policy():
    coverage = _coverage(True, False, True)
    original = (_trade(_cut(1), "3.5"), _trade(_cut(3), "-2"))
    base = _build(coverage, original)
    base_map = _decode(base)
    moved = (_trade(_cut(1) - TICK, "3.5"), original[1])
    shifted = _build(coverage, moved)
    shifted_map = _decode(shifted)
    # On a gap report none of the aggregates capture a within-week time move.
    assert shifted_map == dict(base_map, trade_log=shifted_map["trade_log"])
    assert shifted_map["trade_log"][0]["closed_at"] == "2026-11-01T11:59:59.999999Z"

    evidence_change = _build(
        coverage, (_trade(_cut(1), "3.5000000000000000000000000000001"), original[1])
    )
    assert _decode(evidence_change)["trade_log"][0]["net"] == "3.5000000000000000000000000000001"
    coverage_change = _build(_coverage(True, True, True), original)
    risk_change = _build(coverage, original, risk_free=D(".02"))
    annualization_change = _build(coverage, original, periods=52)
    opening_change = _build(coverage, original, opening=D(101))
    for alternative in (
        shifted,
        evidence_change,
        coverage_change,
        risk_change,
        annualization_change,
        opening_change,
    ):
        assert alternative.canonical_json != base.canonical_json
        assert alternative.sha256 != base.sha256
    assert _decode(coverage_change)["status"] == "COMPLETE"
    assert _decode(risk_change)["weekly_sharpe"] == dict(
        base_map["weekly_sharpe"],
        weekly_risk_free="0.02",
    )
    assert _decode(annualization_change)["weekly_sharpe"] == dict(
        base_map["weekly_sharpe"],
        periods_per_year=52,
    )


def test_decimal_notation_transition_preserves_economic_digits_and_sign():
    samples = ("0.00000100", "-0.0000009900", "999999999999999999999.00", "1000000000000000000000")
    result = _build(
        _coverage(True),
        tuple(_trade(START + i * TICK, t) for i, t in enumerate(samples, 1)),
        risk_free=D("-0e-999"),
    )
    fields = _decode(result)
    norms = [w["net"] for w in fields["trade_log"]]
    assert norms == ["0.000001", "-9.9e-7", "999999999999999999999", "1e21"]
    assert tuple(map(D, norms)) == tuple(map(D, samples))
    assert fields["weekly_sharpe"]["weekly_risk_free"] == "0"


def test_extreme_supported_scales_are_serialized_exactly_without_float_conversion():
    artifact = _build(
        _coverage(True, True),
        (_trade(_cut(1), "1e-512"), _trade(_cut(2), "-2e-512")),
        opening=D("1e260"),
    )
    fields = _decode(artifact)
    assert fields["opening_balance"] == "1e260"
    assert [r["net"] for r in fields["trade_log"]] == ["1e-512", "-2e-512"]
    weeks = fields["weekly_returns"]
    assert [w["return_fraction"] for w in weeks] == ["1e-772", "-2e-772"]
    big, small = Fraction(10**260), Fraction(1, 10**512)
    assert Fraction(D(weeks[0]["ending_balance"])) == big + small
    assert Fraction(D(weeks[1]["ending_balance"])) == big - small
    assert Fraction(D(fields["equity"]["points"][-1]["balance"])) == big - small
    assert fields["weekly_sharpe"]["sample_variance"] == "4.5e-1544"


@pytest.mark.parametrize(
    "overrides",
    [
        {"coverage": ()},
        {"coverage": (WeekCoverage(_cut(1) + TICK, False),)},
        {"trades": (_trade(START, "1"),)},
        {"trades": (_trade(_cut(1) + TICK, "1"),)},
        {"trades": (_trade(_cut(1), "1"), _trade(_cut(1).astimezone(OFFSET), "2"))},
        {"trades": (_trade(_cut(1), "1"), _trade(_cut(1) - TICK, "2"))},
        {"currency": "usd"},
        {"opening": D("Infinity")},
        {"risk_free": D("sNaN")},
        {"periods": True},
    ],
    ids=(
        "empty",
        "irregular-cut",
        "at-start",
        "after-end",
        "duplicate",
        "reversed",
        "currency",
        "infinite-opening",
        "invalid-rate",
        "boolean-annualization",
    ),
)
def test_builder_does_not_sanitize_invalid_fixtures_into_a_report(overrides):
    with pytest.raises(ValueError):
        _build(**({"coverage": _coverage(False)} | overrides))


def test_bounded_maximum_artifact_and_rejects_overflow_on_either_dimension():
    coverage = _coverage(*(True,) * 256)
    tape = tuple(_trade(START + i * TICK, "0") for i in range(1, 1026))
    fields = _decode(_build(coverage, tape[:-1]))
    assert len(fields["weekly_returns"]) == 256
    assert len(fields["trade_log"]) == 1024
    assert len(fields["equity"]["points"]) == 1025
    assert fields["payoff"]["zero_count"] == 1024
    assert fields["weekly_sharpe"]["status"] == "ZERO_VARIANCE"
    assert fields["weekly_sharpe"]["sample_variance"] == "0"
    for excessive_coverage, excessive_tape in (
        (_coverage(*(False,) * 257), ()),
        (coverage, tape),
    ):
        with pytest.raises(ValueError):
            _build(excessive_coverage, excessive_tape)

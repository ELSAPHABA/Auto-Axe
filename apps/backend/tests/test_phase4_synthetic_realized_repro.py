"""Independent contracts for the disclosed fixture ID and local artifact comparison."""

import io
import json
import socket
from collections.abc import Iterator, Sequence
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal, Inexact, localcontext
from hashlib import sha256
from typing import TypedDict, overload

import pytest

from autoaxe.domain.realized_equity import RealizedTrade
from autoaxe.domain.synthetic_realized_artifact import build_synthetic_realized_artifact
from autoaxe.domain.synthetic_realized_repro import (
    MAX_EXPECTED_ARTIFACT_BYTES,
    SyntheticRealizedRepro,
    build_synthetic_realized_repro,
    verify_synthetic_realized_repro,
)
from autoaxe.domain.weekly_realized_returns import WeekCoverage

START = datetime(2026, 10, 25, 12, tzinfo=UTC)
WEEK = timedelta(days=7)
TICK = timedelta(microseconds=1)
OFFSET = timezone(timedelta(hours=5, minutes=45))
D = Decimal


class _Fixture(TypedDict):
    start_at: datetime
    opening_balance: Decimal
    currency: str
    coverage: Sequence[WeekCoverage]
    trades: Sequence[RealizedTrade]
    weekly_risk_free: Decimal
    periods_per_year: int


def _cut(i: int) -> datetime:
    return START + WEEK * i


def _coverage(*complete: bool) -> tuple[WeekCoverage, ...]:
    return tuple(WeekCoverage(_cut(i), known) for i, known in enumerate(complete, 1))


def _trade(at: datetime, value: str) -> RealizedTrade:
    return RealizedTrade(at, "USD", D(value))


def _fixture(coverage: Sequence[WeekCoverage], trades: Sequence[RealizedTrade] = ()) -> _Fixture:
    return {
        "start_at": START,
        "opening_balance": D(100),
        "currency": "USD",
        "coverage": coverage,
        "trades": trades,
        "weekly_risk_free": D(".01"),
        "periods_per_year": 25,
    }


def _verify(expected: SyntheticRealizedRepro, fixture: _Fixture) -> SyntheticRealizedRepro:
    return verify_synthetic_realized_repro(
        expected_artifact_bytes=expected.artifact.canonical_json,
        expected_input_sha256=expected.effective_input_sha256,
        **fixture,
    )


def _independent_wire(fields) -> bytes:
    return json.dumps(fields, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )


def test_disclosed_input_v1_golden_binds_ordered_coverage_visible_closes_and_policy():
    first = _trade(START + TICK, "2.500")
    hidden = _trade(_cut(2), "1e260")
    last = _trade(_cut(3), "-0.50")
    fixture = _fixture(_coverage(True, False, True), (first, hidden, last))
    fixture.update(weekly_risk_free=D("-0.0200"), periods_per_year=52)
    golden = {
        "format_version": "synthetic-realized-effective-input-v1",
        "start_at": "2026-10-25T12:00:00.000000Z",
        "currency": "USD",
        "opening_balance": "100",
        "coverage": [
            {"end_at": "2026-11-01T12:00:00.000000Z", "complete": True},
            {"end_at": "2026-11-08T12:00:00.000000Z", "complete": False},
            {"end_at": "2026-11-15T12:00:00.000000Z", "complete": True},
        ],
        "trades": [
            {"closed_at": "2026-10-25T12:00:00.000001Z", "net": "2.5"},
            {"closed_at": "2026-11-15T12:00:00.000000Z", "net": "-0.5"},
        ],
        "weekly_risk_free": "-0.02",
        "periods_per_year": 52,
    }
    preimage = _independent_wire(golden)
    assert len(preimage) == 498
    independently_pinned = "6f681d5eb639688b8c874c0555d5482d5e836d701cc4026e8dac5d9af0b15673"
    assert sha256(preimage).hexdigest() == independently_pinned

    result = build_synthetic_realized_repro(**fixture)
    assert result.effective_input_sha256 == independently_pinned
    assert result.artifact == build_synthetic_realized_artifact(**fixture)
    assert result.artifact.sha256 == sha256(result.artifact.canonical_json).hexdigest()
    assert result.artifact.sha256 != result.effective_input_sha256
    body = json.loads(result.artifact.canonical_json)
    assert body["format_version"] == "synthetic-realized-report-v1"
    assert "effective_input_sha256" not in body
    assert body["trade_log"] == golden["trades"]
    assert _verify(result, fixture) == result


def test_unchanged_s26_idle_artifact_wire_golden_and_independent_input_golden():
    fixture = _fixture(_coverage(True))
    result = build_synthetic_realized_repro(**fixture)
    assert result.artifact == build_synthetic_realized_artifact(**fixture)
    assert len(result.artifact.canonical_json) == 1517
    assert (
        result.artifact.sha256 == "3a5f986432ae796f64f4a446b46442c32127fc7036f6327603a60ee7e6266574"
    )
    assert result.effective_input_sha256 == (
        "67ff4ebc35f086f31ec0ff6662cca65be30f8becdbecf4b1404bafa9aabc41e3"
    )
    with pytest.raises(FrozenInstanceError):
        result.effective_input_sha256 = "0" * 64


def test_economic_date_aliases_and_changing_hidden_fragments_preserve_both_results():
    before, after, final = _trade(_cut(1), "5"), _trade(_cut(2) + TICK, "-4"), _trade(_cut(4), "0")
    fixture = _fixture(_coverage(True, False, True, True), (before, after, final))
    expected = build_synthetic_realized_repro(**fixture)
    aliases = tuple(
        WeekCoverage(w.end_at.astimezone(OFFSET), w.complete) for w in fixture["coverage"]
    )
    equivalent = dict(fixture)
    equivalent.update(
        start_at=START.astimezone(OFFSET),
        opening_balance=D("1.000e2"),
        weekly_risk_free=D("0.010000"),
        coverage=aliases,
        trades=(
            _trade(before.closed_at.astimezone(OFFSET), "500e-2"),
            _trade(_cut(1) + TICK, "1e-512"),
            _trade(_cut(2), "-1e260"),
            _trade(after.closed_at.astimezone(OFFSET), "-4.0000"),
            _trade(final.closed_at.astimezone(OFFSET), "-0e-512"),
        ),
    )
    assert build_synthetic_realized_repro(**equivalent) == expected
    assert _verify(expected, equivalent) == expected
    equivalent["trades"] = (before, _trade(_cut(2) - TICK, "83.125"), after, final)
    assert build_synthetic_realized_repro(**equivalent) == expected
    assert _verify(expected, equivalent) == expected


@pytest.mark.parametrize(
    "changed",
    [
        {"trades": (_trade(_cut(1) - TICK, "5"), _trade(_cut(3), "0"))},
        {"trades": (_trade(_cut(1), "5.0000000000000000000000000000000001"), _trade(_cut(3), "0"))},
        {"coverage": _coverage(True, True, True)},
        {"opening_balance": D(101)},
        {"weekly_risk_free": D(".02")},
        {"periods_per_year": 52},
    ],
    ids=("exact-close-time", "visible-cash-digit", "coverage", "opening", "weekly-rate", "periods"),
)
def test_visible_evidence_and_policy_changes_are_not_equivalent(changed):
    fixture = _fixture(_coverage(True, False, True), (_trade(_cut(1), "5"), _trade(_cut(3), "0")))
    original = build_synthetic_realized_repro(**fixture)
    alternate_fixture = fixture | changed
    revised = build_synthetic_realized_repro(**alternate_fixture)
    assert original.artifact.canonical_json != revised.artifact.canonical_json
    assert original.effective_input_sha256 != revised.effective_input_sha256
    assert revised.artifact == build_synthetic_realized_artifact(**alternate_fixture)
    with pytest.raises(ValueError):
        _verify(original, alternate_fixture)
    assert _verify(revised, alternate_fixture) == revised


def test_exact_comparison_requires_both_bytes_and_effective_identity_separately():
    fixture = _fixture(_coverage(True))
    baseline = build_synthetic_realized_repro(**fixture)
    alternate = build_synthetic_realized_repro(**(fixture | {"currency": "EUR"}))
    payload = baseline.artifact.canonical_json
    for actual_bytes, input_id in (
        (payload, alternate.effective_input_sha256),
        (payload, baseline.artifact.sha256),
        (alternate.artifact.canonical_json, baseline.effective_input_sha256),
        (b" " + payload, baseline.effective_input_sha256),
        (b"{}", baseline.effective_input_sha256),
        (b"\xff", baseline.effective_input_sha256),
    ):
        with pytest.raises(ValueError):
            verify_synthetic_realized_repro(
                expected_artifact_bytes=actual_bytes,
                expected_input_sha256=input_id,
                **fixture,
            )
    # Wrong evidence and old expected bytes each reject even if internally well-formed.
    assert _verify(baseline, fixture) == baseline


def test_expected_bytes_are_not_decoded_or_used_as_inputs_and_comparison_does_no_io(monkeypatch):
    fixture = _fixture(_coverage(True))
    original = build_synthetic_realized_repro(**fixture)
    local_bytes = original.artifact.canonical_json
    real_loads = json.loads

    def check_fresh_internal_bytes(value, *args, **kwargs):
        # An implementation may decode its freshly produced S26 bytes,
        # but may never decode either caller-provided byte buffer.
        assert value == local_bytes and value is not local_bytes
        return real_loads(value, *args, **kwargs)

    def unexpected_io(*args, **kwargs):
        pytest.fail("local reproducibility comparison attempted I/O")

    with localcontext() as caller, monkeypatch.context() as check:
        caller.prec, caller.rounding, caller.Emin, caller.Emax = 2, ROUND_DOWN, -3, 3
        caller.flags[Inexact] = caller.traps[Inexact] = True
        flags = dict(caller.flags)
        check.setattr(json, "loads", check_fresh_internal_bytes)
        check.setattr("builtins.open", unexpected_io)
        check.setattr(io, "open", unexpected_io)
        check.setattr(socket.socket, "connect", unexpected_io)
        assert _verify(original, fixture) == original
        with pytest.raises(ValueError):
            _verify(
                replace(original, artifact=replace(original.artifact, canonical_json=b"\xff")),
                fixture,
            )
        assert dict(caller.flags) == flags
        assert (caller.prec, caller.rounding, caller.Emin, caller.Emax) == (2, ROUND_DOWN, -3, 3)
        assert caller.traps[Inexact]


class _ReadOnce[T](Sequence[T]):
    def __init__(self, items: tuple[T, ...]) -> None:
        self.items = items
        self.iterations = 0

    @overload
    def __getitem__(self, index: int) -> T: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[T]: ...

    def __getitem__(self, index: int | slice) -> T | Sequence[T]:
        return self.items[index]

    def __len__(self) -> int:
        return len(self.items)

    def __iter__(self) -> Iterator[T]:
        self.iterations += 1
        assert self.iterations == 1, "caller sequence was read twice"
        return iter(self.items)


def test_one_raw_snapshot_drives_both_outputs_in_build_and_verify():
    expected = build_synthetic_realized_repro(**_fixture(_coverage(True), (_trade(_cut(1), "1"),)))
    for compare in (False, True):
        coverage = _ReadOnce(_coverage(True))
        tape = _ReadOnce((_trade(_cut(1), "1"),))
        fixture = _fixture(coverage, tape)
        result = (
            _verify(expected, fixture) if compare else build_synthetic_realized_repro(**fixture)
        )
        assert result == expected
        assert coverage.iterations == tape.iterations == 1


class _NonNativeBytes(bytes):
    pass


class _NonNativeText(str):
    pass


@pytest.mark.parametrize(
    ("payload", "input_id"),
    [
        (b"", "a" * 64),
        ("{}", "a" * 64),
        (bytearray(b"{}"), "a" * 64),
        (memoryview(b"{}"), "a" * 64),
        (_NonNativeBytes(b"{}"), "a" * 64),
        (b"{}", "A" * 64),
        (b"{}", "g" * 64),
        (b"{}", "a" * 63),
        (b"{}", "a" * 65),
        (b"{}", b"a" * 64),
        (b"{}", _NonNativeText("a" * 64)),
        (b"{}", "a" * 64 + "\n"),
    ],
    ids=(
        "empty",
        "text-payload",
        "bytearray",
        "view",
        "subclass-bytes",
        "uppercase",
        "not-hex",
        "short-id",
        "long-id",
        "id-bytes",
        "subclass-id",
        "newline-id",
    ),
)
def test_invalid_expected_types_and_identity_are_rejected_before_raw_sequences(payload, input_id):
    coverage, tape = _ReadOnce(_coverage(True)), _ReadOnce((_trade(_cut(1), "1"),))
    with pytest.raises(ValueError):
        verify_synthetic_realized_repro(
            expected_artifact_bytes=payload,
            expected_input_sha256=input_id,
            **_fixture(coverage, tape),
        )
    assert coverage.iterations == tape.iterations == 0


def test_expected_bytes_maximum_admission_is_inclusive_and_checked_before_rebuild():
    assert MAX_EXPECTED_ARTIFACT_BYTES == 3 * 1024 * 1024
    for byte_count, iterations in (
        (MAX_EXPECTED_ARTIFACT_BYTES + 1, 0),
        (MAX_EXPECTED_ARTIFACT_BYTES, 1),
    ):
        coverage, tape = _ReadOnce(_coverage(True)), _ReadOnce((_trade(_cut(1), "1"),))
        with pytest.raises(ValueError):
            verify_synthetic_realized_repro(
                expected_artifact_bytes=b"x" * byte_count,
                expected_input_sha256="a" * 64,
                **_fixture(coverage, tape),
            )
        assert coverage.iterations == tape.iterations == iterations


def test_maximum_bounded_fixture_can_compare_exactly_and_hidden_invalid_inputs_still_fail():
    coverage = _coverage(*(True,) * 256)
    tape = tuple(_trade(START + i * TICK, "1e-512") for i in range(1, 1025))
    fixture = _fixture(coverage, tape)
    fixture["opening_balance"] = D("1e260")
    result = build_synthetic_realized_repro(**fixture)
    assert 0 < len(result.artifact.canonical_json) <= MAX_EXPECTED_ARTIFACT_BYTES
    assert _verify(result, fixture) == result
    invalid = _fixture(_coverage(False), (_trade(_cut(1), "1"), _trade(_cut(1), "2")))
    good = build_synthetic_realized_repro(**_fixture(_coverage(False)))
    with pytest.raises(ValueError):
        _verify(good, invalid)

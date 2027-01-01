"""S76: independently pinned complete ledger cohort to actual S25/S26 report."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal, Inexact, localcontext
from fractions import Fraction
from hashlib import sha256

import pytest
from test_phase4_pit_fixture import ACTUAL
from test_phase4_synthetic_condition_ledger import quote

from autoaxe.domain.realized_equity import RealizedTrade
from autoaxe.domain.synthetic_condition_ledger import build_synthetic_condition_ledger
from autoaxe.domain.synthetic_ledger_realized_report import (
    LedgerCohortMember,
    build_synthetic_ledger_realized_report,
)
from autoaxe.domain.synthetic_realized_artifact import build_synthetic_realized_artifact
from autoaxe.domain.synthetic_split_exit_ledger import build_synthetic_split_exit_ledger
from autoaxe.domain.weekly_realized_returns import WeekCoverage

START = datetime(2026, 11, 6, 15, tzinfo=UTC)
WEEK = timedelta(days=7)
STEP = timedelta(seconds=10)
US = timedelta(microseconds=1)
OFFSET = timezone(timedelta(hours=5, minutes=45))
OPENING = Decimal("1000")
RF = Decimal("0.001")
PERIODS = 52


def _end(n):
    return START + n * WEEK


def coverage(*complete):
    return tuple(WeekCoverage(_end(i), flag) for i, flag in enumerate(complete, 1))


def _schedule(at, count=3):
    return tuple(at + i * STEP for i in range(count))


def _signal(at, value="11"):
    return replace(
        ACTUAL, scheduled_at=at, released_at=at, first_seen_at=at, available_at=at, actual=value
    )


def _receipt(schedule, signals, prices, through=None):
    method = (
        build_synthetic_condition_ledger
        if len(schedule) == 3
        else build_synthetic_split_exit_ledger
    )
    return method(
        schedule=schedule,
        signals=signals,
        prices=prices,
        **({} if through is None else {"through": through}),
    )


def member(schedule, prices=("100", "101.08"), actual="11"):
    signals = () if actual is None else (_signal(schedule[0], actual),)
    tape = tuple(
        quote(cut, val, f"mid-{i}")
        for i, (cut, val) in enumerate(zip(schedule[1:], prices, strict=True))
        if val is not None
    )
    ledger = _receipt(schedule, signals, tape)
    return LedgerCohortMember(schedule, signals, tape, ledger.sha256)


DEFAULT_COVERAGE = coverage(True, True, True, True, True)


def build(
    members,
    *,
    weeks=DEFAULT_COVERAGE,
    start=START,
    opening=OPENING,
    rf=RF,
    periods=PERIODS,
):
    return build_synthetic_ledger_realized_report(
        members=members,
        start_at=start,
        opening_balance=opening,
        coverage=weeks,
        weekly_risk_free=rf,
        periods_per_year=periods,
    )


def _expected(weeks, trades=(), *, start=START, opening=OPENING, rf=RF, periods=PERIODS):
    return build_synthetic_realized_artifact(
        start_at=start,
        opening_balance=opening,
        currency="USD",
        coverage=weeks,
        trades=trades,
        weekly_risk_free=rf,
        periods_per_year=periods,
    )


def decode(report):
    assert type(report.canonical_json) is bytes
    assert report.sha256 == sha256(report.canonical_json).hexdigest()
    line = json.loads(report.canonical_json)
    assert report.canonical_json == json.dumps(
        line, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    assert line["format_version"] == "synthetic-ledger-realized-report-v1"
    assert (
        line["scope"] == "HYPOTHETICAL_SYNTHETIC_REPLAY" and line["external_order_allowed"] is False
    )
    assert line["currency"] == "USD"
    assert (
        line["artifact_sha256"]
        == sha256(report.artifact.canonical_json).hexdigest()
        == report.artifact.sha256
    )
    artifact = json.loads(report.artifact.canonical_json)
    assert artifact["format_version"] == "synthetic-realized-report-v1"
    assert artifact["currency"] == "USD"
    return line, artifact


def _cashflow_trade(when, net):
    return RealizedTrade(when, "USD", Decimal(net))


def _assert_lineage(line, members, supplied, effective, statuses, affected):
    assert datetime.fromisoformat(line["start_at"]) == START
    assert len(line["members"]) == len(members)
    for row, request, status, ends in zip(
        line["members"], members, statuses, affected, strict=True
    ):
        fmt = (
            "synthetic-one-shot-ledger-v1"
            if len(request.schedule) == 3
            else "synthetic-split-exit-ledger-v1"
        )
        assert row["format_version"] == fmt
        assert tuple(datetime.fromisoformat(t) for t in row["schedule"]) == request.schedule
        assert row["sha256"] == request.trusted_sha256 and row["status"] == status
        assert tuple(datetime.fromisoformat(t) for t in row["incomplete_week_ends"]) == tuple(
            _end(i) for i in ends
        )
    assert [
        (datetime.fromisoformat(row["end_at"]), row["supplied_complete"], row["effective_complete"])
        for row in line["coverage"]
    ] == [(_end(i), a, b) for i, (a, b) in enumerate(zip(supplied, effective, strict=True), 1)]


def test_one_aggregate_trade_per_closed_ledger_including_exact_week_boundary_and_zero():
    first = member(_schedule(START + US))
    zero = member(_schedule(_end(1) - 2 * STEP), ("100", "100.08"))
    split = member(
        (_end(2) - 2 * STEP, _end(2) - STEP, _end(2), _end(2) + US), ("100", "99", "102.15")
    )
    loss = member(_schedule(_end(3) - 3 * STEP, 4), ("100", "100", "99.15"))
    no_signal = member(_schedule(_end(4) - 2 * STEP), ("100", "1000"), actual="9")
    members = (first, zero, split, loss, no_signal)
    report = build(members)
    trades = (
        _cashflow_trade(first.schedule[-1], "1"),
        _cashflow_trade(zero.schedule[-1], "0"),
        _cashflow_trade(split.schedule[-1], "1"),
        _cashflow_trade(loss.schedule[-1], "-1"),
    )
    assert report.artifact == _expected(coverage(True, True, True, True, True), trades)
    line, artifact = decode(report)
    _assert_lineage(line, members, [True] * 5, [True] * 5, ["CLOSED"] * 4 + ["NO_SIGNAL"], [()] * 5)
    assert artifact["status"] == "COMPLETE" and artifact["gaps"] == []
    assert len(artifact["trade_log"]) == 4
    assert [
        (datetime.fromisoformat(t["closed_at"]), Decimal(t["net"])) for t in artifact["trade_log"]
    ] == [(t.closed_at, t.net) for t in trades]
    assert [r["trade_count"] for r in artifact["weekly_returns"]] == [2, 0, 2, 0, 0]
    assert [r["net"] for r in artifact["weekly_returns"]] == ["1", "0", "0", "0", "0"]
    assert [r["status"] for r in artifact["close_activity"]["weeks"]] == [
        "ACTIVE",
        "CONFIRMED_IDLE",
        "ACTIVE",
        "CONFIRMED_IDLE",
        "CONFIRMED_IDLE",
    ]
    assert [r["balance"] for r in artifact["equity"]["points"]] == [
        "1000",
        "1001",
        "1001",
        "1002",
        "1001",
    ]
    assert (
        artifact["payoff"]["win_count"],
        artifact["payoff"]["loss_count"],
        artifact["payoff"]["zero_count"],
    ) == (2, 1, 1)
    assert artifact["payoff"]["net"] == "1"


@pytest.mark.parametrize(
    "count,actual,prices,status",
    [
        (3, None, ("100", "101"), "INDETERMINATE"),
        (3, "11", (None, "101"), "ENTRY_UNFILLED"),
        (3, "11", ("100", None), "OPEN_UNVALUED"),
        (4, None, ("100", "101", "102"), "INDETERMINATE"),
        (4, "11", (None, "101", "102"), "ENTRY_UNFILLED"),
        (4, "11", ("100", None, None), "OPEN_UNVALUED"),
        (4, "11", ("100", "101", None), "PARTIALLY_CLOSED"),
        (4, "11", ("100", None, "102"), "PARTIALLY_CLOSED"),
        (3, "9", ("100", "101"), "NO_SIGNAL"),
        (4, "9", ("100", "101", "102"), "NO_SIGNAL"),
    ],
)
def test_unresolved_cross_week_span_includes_empty_intermediate_week_and_never_restores_balance(
    count, actual, prices, status
):
    # No cut inside week 2 except its opening boundary, which belongs to week 1.
    # The entire unresolved span intersects week 2 and must still downgrade it.
    decision = _end(1)
    schedule = (
        (decision, _end(2) + US, _end(3))
        if count == 3
        else (decision, _end(2) + US, _end(3) - US, _end(3))
    )
    before = member(_schedule(decision - 4 * STEP))
    candidate = member(schedule, prices, actual)
    after = member(_schedule(_end(3) + US), ("100", "103.08"))
    members = (before, candidate, after)
    supplied = (True, True, True, True, False)
    effective = (
        (True, True, True, True, False)
        if status == "NO_SIGNAL"
        else (False, False, False, True, False)
    )
    touched = () if status == "NO_SIGNAL" else (1, 2, 3)
    report = build(members, weeks=coverage(*supplied))
    trades = (_cashflow_trade(before.schedule[-1], "1"), _cashflow_trade(after.schedule[-1], "3"))
    assert report.artifact == _expected(coverage(*effective), trades)
    line, artifact = decode(report)
    _assert_lineage(
        line, members, supplied, effective, ["CLOSED", status, "CLOSED"], [(), touched, ()]
    )
    assert artifact["equity"] is None and artifact["payoff"] is None
    assert artifact["weekly_sharpe"]["status"] == "INCOMPLETE_COVERAGE"
    assert artifact["weekly_returns"][-1]["trade_count"] is None  # independent false never promoted
    assert artifact["close_activity"]["weeks"][-1]["status"] == "UNKNOWN"
    if status != "NO_SIGNAL":
        assert [row["net"] for row in artifact["weekly_returns"]] == [None, None, None, "3", None]
        assert artifact["trade_log"] == [
            {"closed_at": artifact["trade_log"][0]["closed_at"], "net": "3"}
        ]
        for row in artifact["weekly_returns"]:
            assert row["opening_balance"] is row["ending_balance"] is row["return_fraction"] is None
        assert [r["status"] for r in artifact["close_activity"]["weeks"]] == ["UNKNOWN"] * 3 + [
            "ACTIVE",
            "UNKNOWN",
        ]
    else:
        assert [row["net"] for row in artifact["weekly_returns"]] == ["1", "0", "0", "3", None]
        assert artifact["weekly_returns"][3]["ending_balance"] == "1004"


@pytest.mark.parametrize("position,days", [(-1, (1, 2, 3)), (0, (1, 2, 3)), (1, (2, 3))])
def test_left_exclusive_right_inclusive_coverage_at_exact_microsecond(position, days):
    first = _end(1) + position * US
    # Three cuts, last exactly at a later cutoff; no effect in the following bucket.
    unresolved = member((first, first + STEP, _end(3)), (None, "100"))
    report = build((unresolved,))
    line, _ = decode(report)
    flags = tuple(i not in days for i in range(1, 6))
    _assert_lineage(line, (unresolved,), [True] * 5, flags, ["ENTRY_UNFILLED"], [days])
    assert report.artifact == _expected(coverage(*flags))


def test_requested_false_week_never_becomes_known_even_for_no_signal_or_closed_ledger():
    no_signal = member(_schedule(START + US), actual="0")
    closed = member(_schedule(_end(1) + US))
    report = build((no_signal, closed), weeks=coverage(False, False, True))
    line, artifact = decode(report)
    _assert_lineage(
        line,
        (no_signal, closed),
        (False, False, True),
        (False, False, True),
        ("NO_SIGNAL", "CLOSED"),
        ((), ()),
    )
    assert (
        artifact["trade_log"] == []
    )  # S25 hides supplied closed results in explicitly incomplete weeks
    assert artifact["weekly_returns"][2]["trade_count"] == 0
    assert artifact["weekly_returns"][2]["net"] == "0"
    assert artifact["weekly_returns"][2]["opening_balance"] is None
    assert artifact["close_activity"]["weeks"][2]["status"] == "CONFIRMED_IDLE"


def test_overlapping_gap_members_same_week_union_without_duplicate_gaps_and_later_confirmed_close():
    a = member(_schedule(START + US), (None, "101"))
    b = member(_schedule(START + 4 * STEP, 4), ("100", None, "102"))
    c = member(_schedule(_end(1) + US))
    requested = (True, True, False)
    report = build((a, b, c), weeks=coverage(*requested))
    line, artifact = decode(report)
    _assert_lineage(
        line,
        (a, b, c),
        requested,
        (False, True, False),
        ("ENTRY_UNFILLED", "PARTIALLY_CLOSED", "CLOSED"),
        ((1,), (1,), ()),
    )
    assert len(artifact["gaps"]) == 2
    assert artifact["weekly_returns"][1]["net"] == "1"
    assert artifact["weekly_returns"][1]["opening_balance"] is None


def test_equal_artifact_does_not_make_different_pinned_source_evidence_interchangeable():
    first = member(_schedule(START + US), actual="8")
    second = member(first.schedule, actual="9")
    assert first.trusted_sha256 != second.trusted_sha256
    a, b = build((first,)), build((second,))
    assert a.artifact == b.artifact and a.sha256 != b.sha256
    assert decode(a)[0]["members"][0]["sha256"] == first.trusted_sha256
    assert decode(b)[0]["members"][0]["sha256"] == second.trusted_sha256
    with pytest.raises(ValueError):
        build((replace(second, trusted_sha256=first.trusted_sha256),))
    # Changing supplied complete->incomplete under an already forced gap
    # does not alter S26 effective outputs, but binds the actual assertion.
    unknown = member(_schedule(START + US), actual=None)
    c = build((unknown,), weeks=coverage(True, True))
    d = build((unknown,), weeks=coverage(False, True))
    assert c.artifact == d.artifact and c.sha256 != d.sha256


def test_exact_pins_are_recomputed_from_raw_inputs_not_supplied_json_or_status():
    valid = member(_schedule(START + US, 4), ("100", "101", "102"))
    prefix = _receipt(valid.schedule, valid.signals, valid.prices, through=3)
    ledger = _receipt(valid.schedule, valid.signals, valid.prices)
    raw = json.loads(ledger.canonical_json)
    raw["cost"]["net"] = "999999"
    forged_pin = sha256(json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    for invalid in (
        replace(valid, trusted_sha256=prefix.sha256),
        replace(valid, trusted_sha256=forged_pin),
        replace(valid, signals=(_signal(valid.schedule[0], "12"),)),
        replace(valid, prices=(replace(valid.prices[0], ref="altered"), *valid.prices[1:])),
        replace(valid, schedule=(*valid.schedule[:-1], valid.schedule[-1] + US)),
        replace(valid, prices=valid.prices[:-1]),
        ledger,
        _cashflow_trade(valid.schedule[-1], "1"),
        {"schedule": valid.schedule, "trusted_sha256": valid.trusted_sha256},
    ):
        with pytest.raises(ValueError):
            build((invalid,))


@pytest.mark.parametrize("pin", ["", "A" * 64, "z" * 64, "0" * 63, "0" * 65, "0" * 64, None])
def test_external_pin_strict_lowercase_sha_and_exact_recomputation(pin):
    valid = member(_schedule(START + US))
    with pytest.raises(ValueError):
        build((replace(valid, trusted_sha256=pin),))


@pytest.mark.parametrize("delta", [-1, 0])
def test_order_must_be_strictly_nonoverlapping_even_if_no_signal_and_equal_close_start(delta):
    a = member(_schedule(START + US), actual="0")
    b = member(_schedule(a.schedule[-1] + delta * US))
    with pytest.raises(ValueError):
        build((a, b))
    with pytest.raises(ValueError):
        build((b, a))
    with pytest.raises(ValueError):
        build((a, a))
    adjacent = member(_schedule(a.schedule[-1] + US))
    assert decode(build((a, adjacent)))[1]["trade_log"][0]["net"] == "1"


def test_every_cut_in_report_span_not_merely_last_close():
    lower = member(_schedule(START - US))
    same_start = member(_schedule(START))
    upper = member(_schedule(_end(1) - STEP))
    for row in (lower, same_start, upper):
        with pytest.raises(ValueError):
            build((row,), weeks=coverage(True))
    boundary = member(_schedule(_end(1) - 2 * STEP))
    report = build((boundary,), weeks=coverage(True))
    assert decode(report)[1]["weekly_returns"][0]["trade_count"] == 1


@pytest.mark.parametrize(
    "invalid",
    [
        (),
        (WeekCoverage(_end(2), True),),
        (WeekCoverage(_end(1), True), WeekCoverage(_end(1), False)),
        (WeekCoverage(_end(1), True), WeekCoverage(_end(2) + US, True)),
        (WeekCoverage(_end(2), True), WeekCoverage(_end(1), True)),
        [WeekCoverage(_end(1), True)],
        (object(),),
    ],
)
def test_explicit_exact_consecutive_utc_coverage_only(invalid):
    with pytest.raises(ValueError):
        build((member(_schedule(START + US)),), weeks=invalid)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"start": START.replace(tzinfo=None)},
        {"opening": Decimal("0")},
        {"opening": 1000},
        {"opening": Decimal("NaN")},
        {"rf": Decimal("2")},
        {"rf": 0},
        {"periods": True},
        {"periods": 0},
        {"periods": 367},
    ],
)
def test_s25_policy_constraints_retained(kwargs):
    with pytest.raises(ValueError):
        build((member(_schedule(START + US)),), **kwargs)


def test_same_utc_instants_permuted_tapes_and_decimal_spellings_preserve_both_hashes():
    valid = member(_schedule(START + US, 4), ("100.00", "101.0", "102.000"))
    changed = replace(
        valid,
        schedule=tuple(t.astimezone(OFFSET) for t in valid.schedule),
        signals=tuple(
            replace(
                s,
                scheduled_at=s.scheduled_at.astimezone(OFFSET),
                released_at=s.released_at.astimezone(OFFSET),
                first_seen_at=s.first_seen_at.astimezone(OFFSET),
                available_at=s.available_at.astimezone(OFFSET),
            )
            for s in valid.signals[::-1]
        ),
        prices=tuple(replace(p, price=Decimal(str(p.price) + "00")) for p in valid.prices[::-1]),
    )
    weeks = tuple(
        WeekCoverage(w.end_at.astimezone(OFFSET), w.complete)
        for w in coverage(True, False, True, True, True)
    )
    expected = build((valid,), weeks=weeks)
    assert (
        build(
            (changed,),
            weeks=weeks,
            start=START.astimezone(OFFSET),
            opening=Decimal("1000.000"),
            rf=Decimal("0.00100"),
        )
        == expected
    )


@pytest.mark.parametrize("reverse", (False, True), ids=("huge-loss", "huge-gain"))
def test_mixed_scale_ledger_net_longer_than_128_chars_reaches_realized_artifact_exactly(reverse):
    large, small = Decimal("1E100"), Decimal("0." + "3" * 110)
    values = (small, large, large) if reverse else (large, small, small)
    fixture = member(_schedule(START + US, 4), tuple(str(v) for v in values))
    supplied = coverage(True)
    baseline = build((fixture,), weeks=supplied)
    with localcontext() as ctx:
        ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax = 3, ROUND_DOWN, -9, 9
        ctx.traps[Inexact] = True
        ctx.clear_flags()
        saved = ctx.flags.copy(), ctx.traps.copy()
        assert build((fixture,), weeks=supplied) == baseline
        assert (ctx.flags, ctx.traps) == saved
    _, artifact = decode(baseline)
    expected = (
        Fraction(values[1]) + Fraction(values[2]) - 2 * Fraction(values[0]) - Fraction(15, 100)
    )
    assert Fraction(artifact["trade_log"][0]["net"]) == expected
    assert Fraction(artifact["weekly_returns"][0]["net"]) == expected
    assert Fraction(artifact["equity"]["points"][-1]["balance"]) == expected + Fraction(OPENING)
    assert Fraction(artifact["payoff"]["net"]) == expected


def test_cohort_and_week_limits_are_inclusive_and_reject_one_past():
    members = tuple(member(_schedule(START + US + i * 4 * STEP)) for i in range(33))
    many = build(members[:32], weeks=coverage(*([True] * 256)))
    line, artifact = decode(many)
    assert len(line["members"]) == 32 and len(line["coverage"]) == 256
    assert len(artifact["trade_log"]) == 32
    assert artifact["weekly_returns"][0]["net"] == "32"
    for invalid in ((), members, list(members[:1])):
        with pytest.raises(ValueError):
            build(invalid)
    with pytest.raises(ValueError):
        build(members[:1], weeks=coverage(*([True] * 257)))


def test_aggregate_raw_tape_budget_inclusive_without_counting_only_used_rows():
    base = tuple(member(_schedule(START + US + i * 4 * STEP)) for i in range(5))
    large = []
    for m in base[:4]:
        signal = replace(m.signals[0], source_id="outside-scope")
        mark = replace(m.prices[0], series_id="outside-scope")
        large.append(
            replace(
                m,
                signals=(*m.signals, *((signal,) * (1024 - len(m.signals)))),
                prices=(*m.prices, *((mark,) * (1024 - len(m.prices)))),
            )
        )
    assert build(tuple(large)) == build(base[:4])
    with pytest.raises(ValueError):
        build((*large, base[4]))
    for invalid in (
        replace(base[0], prices=base[0].prices * 513),
        replace(base[0], signals=base[0].signals * 1025),
        replace(base[0], prices=list(base[0].prices)),
        replace(base[0], signals=list(base[0].signals)),
        replace(base[0], schedule=list(base[0].schedule)),
    ):
        with pytest.raises(ValueError):
            build((invalid,))


def test_unresolved_decision_at_exact_early_close_downgrades_already_incomplete_week():
    close = datetime(2026, 11, 27, 18, tzinfo=UTC)
    next_open = datetime(2026, 11, 30, 14, 30, tzinfo=UTC)
    candidate = member((close, close + US, next_open), ("100", "200"))
    prior = _receipt(candidate.schedule, candidate.signals, candidate.prices)
    assert json.loads(prior.canonical_json)["decision_truth"] == "UNEVALUATED"
    flags = (True, True, True, False, True)
    report = build((candidate,), weeks=coverage(*flags))
    line, artifact = decode(report)
    _assert_lineage(line, (candidate,), flags, flags, ("INDETERMINATE",), ((4,),))
    assert artifact["trade_log"] == [] and artifact["weekly_returns"][3]["trade_count"] is None
    assert artifact["weekly_returns"][4]["opening_balance"] is None


@pytest.mark.parametrize("kind", ("short", "long", "reordered", "equal", "naive"))
def test_malformed_member_schedule_rejected_even_under_incomplete_coverage(kind):
    row = member(_schedule(START + US))
    a, b, c = row.schedule
    altered = {
        "short": (a, b),
        "long": (a, b, c, c + STEP, c + 2 * STEP),
        "reordered": (a, c, b),
        "equal": (a, b, b),
        "naive": (a, b, c.replace(tzinfo=None)),
    }[kind]
    with pytest.raises(ValueError):
        build((replace(row, schedule=altered),), weeks=coverage(False))


def test_all_members_preflight_and_8193_row_limit_fail_before_any_replay(monkeypatch):
    from autoaxe.domain import synthetic_ledger_realized_report as module

    rows = tuple(member(_schedule(START + US + n * 4 * STEP)) for n in range(4))
    oversized = tuple(
        replace(row, signals=row.signals * 1024, prices=row.prices * 512) for row in rows
    )
    # Exact raw budget counts repeated evidence regardless of whether it would
    # be admitted by the source graph. One more unused row exceeds the cap.
    assert sum(len(row.signals) + len(row.prices) for row in oversized) == 8192
    fifth = member(_schedule(rows[-1].schedule[-1] + US), (None, None), actual=None)
    fifth = replace(fifth, prices=(quote(fifth.schedule[-1], "100", "unused"),))

    def forbidden(*args, **kwargs):
        pytest.fail("preflight error invoked ledger builder before validation")

    monkeypatch.setattr(module, "build_synthetic_condition_ledger", forbidden)
    with pytest.raises(ValueError):
        build((*oversized, fifth))
    with pytest.raises(ValueError):
        build((rows[0], replace(rows[1], schedule=rows[0].schedule)))

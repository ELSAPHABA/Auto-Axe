"""S73: fixed synthetic signal, exact next cuts, independently accounted hypothetical fills."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal, Inexact, localcontext
from fractions import Fraction
from hashlib import sha256

import pytest
from test_phase4_pit_fixture import ACTUAL, RELEASE, SCHEDULE

from autoaxe.domain.synthetic_condition_ledger import (
    build_synthetic_condition_ledger,
    resume_synthetic_condition_ledger,
)
from autoaxe.domain.weekly_research import PriceFix

TICK = timedelta(microseconds=1)
STEP = timedelta(seconds=10)
CUTS = (RELEASE, RELEASE + STEP, RELEASE + 2 * STEP)
OFFSET = timezone(timedelta(hours=9))


def quote(at, price, name="mid", revision=1, **fields):
    return replace(
        PriceFix(
            series_id="fixture-midpoint",
            ref=name,
            revision=revision,
            event_at=at,
            available_at=at,
            ingested_at=at,
            price=Decimal(price),
            currency="USD",
            adjustment="raw",
            generation="fixture-v1",
            final=True,
        ),
        **fields,
    )


ENTRY = quote(CUTS[1], "100.27", "entry-mark")
EXIT = quote(CUTS[2], "103.44", "exit-mark")
PRICES = (ENTRY, EXIT)
SIGNALS = (SCHEDULE, ACTUAL)


def build(*, through=3, signals=SIGNALS, prices=PRICES, schedule=CUTS):
    return build_synthetic_condition_ledger(
        schedule=schedule, signals=signals, prices=prices, through=through
    )


def resume(prefix, *, pin=None, through=3, signals=SIGNALS, prices=PRICES, schedule=CUTS):
    return resume_synthetic_condition_ledger(
        prefix,
        trusted_sha256=prefix.sha256 if pin is None else pin,
        schedule=schedule,
        signals=signals,
        prices=prices,
        through=through,
    )


def decode(receipt):
    data = json.loads(receipt.canonical_json)
    canonical = json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    assert receipt.canonical_json == canonical
    assert sha256(canonical.encode()).hexdigest() == receipt.sha256
    return data


def test_first_decision_then_exact_entry_then_exact_exit_and_independent_cashflow():
    prefixes = tuple(build(through=n) for n in (1, 2, 3))
    assert [p.completed_cuts for p in prefixes] == [1, 2, 3]
    assert [p.checkpoint.cutoffs for p in prefixes] == [CUTS[:1], CUTS[:2], CUTS]
    decision, entry, closed = map(decode, prefixes)
    assert [s["status"] for s in (decision, entry, closed)] == ["WAIT_ENTRY", "WAIT_EXIT", "CLOSED"]
    assert all(s["decision_truth"] == "TRUE" for s in (decision, entry, closed))
    assert [len(s["fills"]) for s in (decision, entry, closed)] == [0, 1, 2]
    assert decision["cost"] is None and entry["cost"] is None
    assert closed["fills"][:1] == entry["fills"]
    cost = {key: Decimal(value) for key, value in closed["cost"].items()}
    assert cost["reference_gross"] == Decimal("3.17")
    assert cost["spread_cost"] == Decimal("0.04")
    assert cost["slippage_cost"] == Decimal("0.02")
    assert cost["execution_gross"] == Decimal("3.11")
    assert cost["fee_cost"] == Decimal("0.02")
    assert cost["total_cost"] == Decimal("0.08")
    # Raw cashflows: buy 100.30 and fee .01, sell 103.41 less fee .01.
    assert cost["net"] == Decimal("-100.31") + Decimal("103.40")
    assert cost["net"] == cost["execution_gross"] - cost["fee_cost"]
    assert cost["net"] == cost["reference_gross"] - cost["total_cost"]


@pytest.mark.parametrize(
    ("delta", "net"),
    [("-0.01", "-0.09"), ("0", "-0.08"), ("0.08", "0"), ("0.09", "0.01")],
)
def test_known_negative_zero_and_positive_are_not_missing(delta, net):
    exit_price = replace(EXIT, price=ENTRY.price + Decimal(delta))
    closed = decode(build(prices=(ENTRY, exit_price)))
    assert closed["status"] == "CLOSED"
    assert Decimal(closed["cost"]["net"]) == Decimal(net)
    for prices, status in (((), "ENTRY_UNFILLED"), ((ENTRY,), "OPEN_UNVALUED")):
        missing = decode(build(prices=prices))
        assert missing["status"] == status and missing["cost"] is None


@pytest.mark.parametrize(
    ("signals", "truth", "status"),
    [
        ((), "UNKNOWN", "INDETERMINATE"),
        ((SCHEDULE,), "UNKNOWN", "INDETERMINATE"),
        ((replace(ACTUAL, actual="9.9999"),), "FALSE", "NO_SIGNAL"),
        ((replace(ACTUAL, actual=None),), "UNKNOWN", "INDETERMINATE"),
        ((replace(ACTUAL, source_id="fixture-other"),), "UNKNOWN", "INDETERMINATE"),
        ((replace(ACTUAL, event_key="fixture-other"),), "UNKNOWN", "INDETERMINATE"),
        ((replace(ACTUAL, available_at=RELEASE + TICK),), "UNKNOWN", "INDETERMINATE"),
        ((replace(ACTUAL, released_at=RELEASE + TICK),), "UNKNOWN", "INDETERMINATE"),
    ],
)
def test_no_signal_and_unavailable_signal_never_generate_any_leg(signals, truth, status):
    for horizon in (1, 2, 3):
        data = decode(build(signals=signals, through=horizon))
        assert data["decision_truth"] == truth and data["status"] == status
        assert not data["fills"] and data["cost"] is None


def test_signal_frozen_only_at_decision_no_later_reselection_even_if_truth_reverses():
    lower = replace(ACTUAL, actual="2", revision=3, released_at=CUTS[1], available_at=CUTS[1])
    later_true = replace(lower, actual="90")
    closed = decode(build(signals=(ACTUAL, lower)))
    unfilled = decode(build(signals=(replace(ACTUAL, actual="2"), later_true)))
    assert closed["status"] == "CLOSED" and len(closed["fills"]) == 2
    assert unfilled["status"] == "NO_SIGNAL" and unfilled["fills"] == []


@pytest.mark.parametrize("leg", [1, 2], ids=["entry", "exit"])
@pytest.mark.parametrize("field", ["available_at", "ingested_at"])
def test_each_price_known_clock_one_tick_late_never_fills_historical_leg(leg, field):
    row = PRICES[leg - 1]
    late = replace(row, **{field: CUTS[leg] + TICK})
    prices = (late, EXIT) if leg == 1 else (ENTRY, late)
    data = decode(build(prices=prices))
    assert data["status"] == ("ENTRY_UNFILLED" if leg == 1 else "OPEN_UNVALUED")
    assert len(data["fills"]) == leg - 1
    assert data["cost"] is None


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_late_higher_revision_cannot_replace_lower_known_exact_price(clock):
    correction = replace(ENTRY, revision=2, ref="later", price=Decimal("500"))
    correction = replace(correction, **{clock: CUTS[1] + TICK})
    assert build(prices=(correction, EXIT, ENTRY)).canonical_json == build().canonical_json
    timely = replace(correction, **{clock: CUTS[1]})
    changed = decode(build(prices=(timely, EXIT, ENTRY)))
    assert changed["status"] == "CLOSED"
    assert Decimal(changed["cost"]["net"]) == Decimal("-396.64")


@pytest.mark.parametrize(
    ("field", "value"),
    [("final", False), ("currency", "EUR"), ("adjustment", "adjusted"), ("generation", "v2")],
)
def test_highest_visible_ineligible_revision_suppresses_old_valid_fix(field, value):
    wrong = replace(ENTRY, revision=4, ref="newer", **{field: value})
    for prices in ((wrong, ENTRY, EXIT), (EXIT, ENTRY, wrong)):
        obj = decode(build(prices=prices))
        assert obj["status"] == "ENTRY_UNFILLED"
        assert obj["cost"] is None and not obj["fills"]


def test_wrong_instrument_or_nearby_quotes_are_not_used_as_an_exact_mark():
    alternatives = (
        quote(CUTS[1] - TICK, "99", "before"),
        quote(CUTS[1] + TICK, "101", "after"),
        replace(ENTRY, series_id="other-fixture"),
        EXIT,
    )
    data = decode(build(prices=alternatives))
    assert data["status"] == "ENTRY_UNFILLED" and not data["fills"]


def test_conflicting_visible_price_is_rejected_not_resolved_by_tape_order():
    conflicting = replace(EXIT, ref="different", price=Decimal("1"))
    for prices in ((ENTRY, conflicting, EXIT), (EXIT, ENTRY, conflicting)):
        assert build(prices=prices, through=2) == build(through=2)
        with pytest.raises(ValueError):
            build(prices=prices)
    assert build(prices=(EXIT, ENTRY, EXIT, ENTRY)) == build()


def test_unobserved_time_price_mutations_do_not_rewrite_a_decision_or_buy_prefix():
    alternate_entry = replace(ENTRY, ref="alternative-buy", price=Decimal("543.21"))
    alternate_exit = replace(EXIT, ref="alternative-sell", price=Decimal("1000"))
    alternate_signal = replace(
        ACTUAL, actual="999", revision=4, released_at=CUTS[2], available_at=CUTS[2]
    )
    first = build(through=1)
    assert first == build(through=1, prices=(alternate_entry, alternate_exit))
    assert first == build(through=1, prices=(), signals=(*SIGNALS, alternate_signal))
    assert "alternative-buy" not in first.canonical_json
    second = build(through=2)
    assert second == build(
        through=2, prices=(ENTRY, alternate_exit), signals=(*SIGNALS, alternate_signal)
    )
    assert second == build(through=2, prices=(ENTRY,))
    assert resume(
        second, prices=(ENTRY, alternate_exit), signals=(*SIGNALS, alternate_signal)
    ) == build(prices=(ENTRY, alternate_exit), signals=(*SIGNALS, alternate_signal))


@pytest.mark.parametrize("pivot,limit", [(1, 2), (1, 3), (2, 3)])
@pytest.mark.parametrize(
    "signals,prices",
    [
        (SIGNALS, PRICES),
        (SIGNALS, (ENTRY,)),
        (SIGNALS, (EXIT,)),
        ((SCHEDULE,), PRICES),
        ((replace(ACTUAL, actual="2"),), PRICES),
    ],
)
def test_verified_resume_matches_continuous_over_all_pivots_and_states(
    pivot, limit, signals, prices
):
    prefix = build(through=pivot, signals=signals, prices=prices)
    continuous = build(through=limit, signals=signals, prices=prices)
    continued = resume(prefix, through=limit, signals=signals, prices=prices)
    assert continued == continuous
    assert decode(continued) == decode(continuous)


def test_exact_prefix_bytes_and_independent_pin_required_for_resume():
    first = build(through=2)
    other = build(through=2, prices=(replace(ENTRY, ref="changed-entry"), EXIT))
    assert first.sha256 != other.sha256
    with pytest.raises(ValueError):
        resume(first, pin=other.sha256)
    with pytest.raises(ValueError):
        resume(first, prices=(replace(ENTRY, ref="changed-entry"), EXIT))
    data = decode(first)
    data["fills"] = []
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"))
    fabricated = replace(first, canonical_json=raw, sha256=sha256(raw.encode()).hexdigest())
    with pytest.raises(ValueError):
        resume(fabricated)
    with pytest.raises(ValueError):
        resume(replace(first, checkpoint=replace(first.checkpoint, canonical_json="{}")))


def test_prior_signal_visible_metadata_change_invalidates_even_same_truth_and_cashflow():
    prefix = build(through=1)
    rewritten = replace(ACTUAL, actual="12")
    assert decode(build(signals=(SCHEDULE, rewritten)))["cost"] == decode(build())["cost"]
    with pytest.raises(ValueError):
        resume(prefix, signals=(SCHEDULE, rewritten))


@pytest.mark.parametrize("horizon", [0, 4, True, 1.0, -1])
def test_through_requires_bounded_native_integer(horizon):
    with pytest.raises(ValueError):
        build(through=horizon)


@pytest.mark.parametrize(
    "invalid",
    [
        (),
        CUTS[:2],
        CUTS + (CUTS[2] + TICK,),
        (CUTS[0], CUTS[0], CUTS[2]),
        (CUTS[0], CUTS[2], CUTS[1]),
        (CUTS[0].replace(tzinfo=None), CUTS[1], CUTS[2]),
        (CUTS[0], CUTS[1].astimezone(OFFSET), CUTS[1]),
    ],
)
def test_schedule_must_pin_all_three_ordered_aware_cuts_before_evaluation(invalid):
    with pytest.raises(ValueError):
        build(schedule=invalid, through=1)


@pytest.mark.parametrize("pivot,limit", [(1, 1), (2, 1), (2, 2), (3, 3)])
def test_resume_must_strictly_advance(pivot, limit):
    with pytest.raises(ValueError):
        resume(build(through=pivot), through=limit)


@pytest.mark.parametrize(
    "key,records", [("prices", (ENTRY,) * 1025), ("signals", (ACTUAL,) * 1025)]
)
def test_both_input_limits_apply_to_prefixes_too(key, records):
    with pytest.raises(ValueError):
        build(**{key: records}, through=1)


def test_timezone_decimal_spelling_and_input_order_do_not_change_canonical_outputs():
    first = build()
    shifted = tuple(t.astimezone(OFFSET) for t in CUTS)
    entry = replace(ENTRY, price=Decimal("100.2700000"))
    exit_ = replace(EXIT, price=Decimal("1.0344E2"))
    assert build(prices=(exit_, entry), signals=SIGNALS[::-1], schedule=shifted) == first


@pytest.mark.parametrize("sticky", [True, False])
def test_exact_decimal_cost_is_independent_of_hostile_caller_context_and_flags(sticky):
    a = replace(ENTRY, price=Decimal("12345678901234567890.0000000000023456"))
    b = replace(EXIT, price=Decimal("12345678901234567890.0800000000023457"))
    expected = build(prices=(a, b))
    assert Decimal(decode(expected)["cost"]["net"]) == Decimal("0.0000000000000001")
    with localcontext() as ambient:
        ambient.prec, ambient.rounding, ambient.Emin, ambient.Emax = 3, ROUND_DOWN, -9, 9
        ambient.traps[Inexact] = True
        ambient.clear_flags()
        ambient.flags[Inexact] = sticky
        flags, traps = ambient.flags.copy(), ambient.traps.copy()
        assert build(prices=(b, a)) == expected
        assert resume(build(prices=(a,), through=2), prices=(b, a)) == expected
        assert ambient.flags == flags and ambient.traps == traps


def test_nontrading_decision_cut_does_not_engage_the_simulator():
    closed_at = datetime(2026, 11, 27, 18, tzinfo=UTC)  # XNYS early close.
    cuts = (closed_at, closed_at + STEP, closed_at + 2 * STEP)
    event = replace(ACTUAL, released_at=closed_at, available_at=closed_at)
    data = decode(build(schedule=cuts, signals=(event,), prices=()))
    assert data["status"] == "INDETERMINATE" and data["decision_truth"] == "UNEVALUATED"
    assert data["cost"] is None and not data["fills"]


@pytest.mark.parametrize(
    "actual,expected",
    [("9.99999999", "FALSE"), ("10", "TRUE"), ("10.00000001", "TRUE")],
)
def test_fixed_gte_threshold_includes_exact_equality(actual, expected):
    body = decode(build(signals=(replace(ACTUAL, actual=actual),), through=1))
    assert body["decision_truth"] == expected
    assert body["status"] == ("WAIT_ENTRY" if expected == "TRUE" else "NO_SIGNAL")


def test_fixed_unit_midpoint_legs_reconcile_to_ledger_at_exact_prespecified_utc_cuts():
    buy, sell = decode(build())["fills"]
    for leg, source, when, side, execution in (
        (buy, ENTRY, CUTS[1], "BUY", "100.30"),
        (sell, EXIT, CUTS[2], "SELL", "103.41"),
    ):
        assert (
            leg["side"] == side and leg["ref"] == source.ref and leg["revision"] == source.revision
        )
        assert datetime.fromisoformat(leg["reference_at"]) == when
        assert datetime.fromisoformat(leg["filled_at"]) == when
        assert Decimal(leg["reference_price"]) == source.price
        assert Decimal(leg["execution_price"]) == Decimal(execution)
        assert (Decimal(leg["quantity"]), Decimal(leg["half_spread"]), Decimal(leg["fee"])) == (
            Decimal(1),
            Decimal("0.02"),
            Decimal("0.01"),
        )


@pytest.mark.parametrize("mid", ["0.001", "0.02", "0.02999999", "0.03"])
def test_positive_price_must_cover_two_sided_friction_to_admit_a_leg(mid):
    first = decode(build(prices=(replace(ENTRY, price=Decimal(mid)), EXIT)))
    second = decode(build(prices=(ENTRY, replace(EXIT, price=Decimal(mid)))))
    assert first["status"] == "ENTRY_UNFILLED" and first["cost"] is None
    assert second["status"] == "OPEN_UNVALUED" and second["cost"] is None


def test_exact_market_close_excludes_even_a_timely_price_on_entry_and_exit():
    close = datetime(2026, 11, 27, 18, tzinfo=UTC)
    decision = close - 2 * STEP
    signal = replace(ACTUAL, released_at=decision, available_at=decision)
    for entry, end, expected, count in (
        (close, close + TICK, "ENTRY_UNFILLED", 0),
        (close - TICK, close, "OPEN_UNVALUED", 1),
        (close - 2 * TICK, close - TICK, "CLOSED", 2),
    ):
        data = decode(
            build(
                schedule=(decision, entry, end),
                signals=(signal,),
                prices=(quote(entry, "100", "A"), quote(end, "101", "B")),
            )
        )
        assert data["status"] == expected and len(data["fills"]) == count
        assert (data["cost"] is None) == (count != 2)


@pytest.mark.parametrize(
    ("field", "value"),
    [("revision", True), ("revision", 2.0), ("revision", 2**53), ("final", 1), ("final", "true")],
)
def test_visible_matching_fix_requires_native_types(field, value):
    malformed = replace(ENTRY, **{field: value})
    with pytest.raises(ValueError):
        build(prices=(malformed, EXIT))


def test_selected_revisions_in_two_legs_are_independent_and_stable_under_permutation():
    enter = replace(ENTRY, ref="buy-v3", revision=3, price=Decimal("80"))
    sale = replace(EXIT, ref="sell-v2", revision=2, price=Decimal("81.15"))
    first = build(prices=(enter, EXIT, ENTRY, sale))
    second = build(prices=(sale, ENTRY, enter, EXIT, sale))
    assert second == first
    report = decode(first)
    assert [(row["ref"], row["revision"]) for row in report["fills"]] == [
        ("buy-v3", 3),
        ("sell-v2", 2),
    ]
    assert Decimal(report["cost"]["net"]) == Decimal("1.07")


def test_changed_declared_future_cut_breaks_trusted_prefix_even_with_same_decision_truth():
    altered = (CUTS[0], CUTS[1] + TICK, CUTS[2])
    prefix = build(through=1)
    with pytest.raises(ValueError):
        resume(prefix, schedule=altered)


def test_all_prefix_receipts_use_actual_inert_two_node_graph_and_disable_external_orders():
    for n in (1, 2, 3):
        receipt = build(through=n)
        obj = decode(receipt)
        assert obj["format_version"] == "synthetic-one-shot-ledger-v1"
        assert obj["scope"] == "HYPOTHETICAL_SYNTHETIC_REPLAY"
        assert obj["external_order_allowed"] is False
        assert obj["checkpoint_sha256"] == receipt.checkpoint.sha256
        cp = json.loads(receipt.checkpoint.canonical_json)
        assert cp["format_version"] == "workflow-replay-checkpoint-v1"
        assert {(k["node_id"], k["node_type"]) for k in cp["graph"]["nodes"]} == {
            ("signal", "indicator"),
            ("out", "condition_result"),
        }
        assert cp["state"]["evaluation_seq"] == n
        assert cp["state"]["stopped"] is False
        for key in ("pending", "emitted", "children", "refresh_attempted", "action_activations"):
            assert not cp["state"].get(key)
        assert "account_id" not in obj and "order_id" not in obj


def test_future_revision_conflict_never_materializes_in_earlier_prefix():
    future = replace(ACTUAL, revision=50, actual="12", released_at=CUTS[2], available_at=CUTS[2])
    altered = replace(future, actual="13")
    price_conflict = replace(EXIT, ref="other", price=Decimal("90"))
    for n in (1, 2):
        assert build(through=n) == build(
            signals=(*SIGNALS, future, altered), prices=(*PRICES, price_conflict), through=n
        )
    with pytest.raises(ValueError):
        build(signals=(*SIGNALS, future, altered))
    with pytest.raises(ValueError):
        build(prices=(*PRICES, price_conflict))


def test_upper_input_bounds_are_inclusive_but_not_a_license_to_use_future_rows():
    future = replace(ACTUAL, revision=3, released_at=CUTS[2] + STEP, available_at=CUTS[2] + STEP)
    outside = quote(CUTS[2] + STEP, "100", "unavailable")
    assert (
        build(
            signals=(*SIGNALS, *((future,) * (1024 - len(SIGNALS)))),
            prices=(*PRICES, *((outside,) * (1024 - len(PRICES)))),
        )
        == build()
    )


@pytest.mark.parametrize(
    "failed,reason",
    [
        (replace(ENTRY, final=False), "not_final"),
        (replace(ENTRY, adjustment="split-adjusted"), "price_basis_mismatch"),
        (replace(ENTRY, price=Decimal("0.025")), "unsupported_two_sided_midpoint"),
    ],
)
def test_visible_but_unusable_mark_retains_its_own_fact_and_reason_on_receipt(failed, reason):
    rejected = replace(failed, revision=7, ref="declined-v7")
    prefix = build(through=2, prices=(ENTRY, rejected, EXIT))
    obj = decode(prefix)
    assert obj["reason"] == reason
    assert obj["status"] == "ENTRY_UNFILLED" and obj["cost"] is None
    assert len(obj["selected_midpoints"]) == 1
    assert obj["selected_midpoints"][0]["ref"] == "declined-v7"
    assert obj["selected_midpoints"][0]["revision"] == 7
    assert obj["fills"] == []
    changed = replace(rejected, ref="different-identity")
    with pytest.raises(ValueError):
        resume(prefix, prices=(ENTRY, changed, EXIT))


def test_missing_exact_entry_is_not_a_repeat_at_the_exit_cut():
    assert decode(build(prices=(EXIT,)))["reason"] == "no_exact_visible_midpoint"
    assert decode(build(prices=(EXIT,)))["selected_midpoints"] == []
    close = datetime(2026, 11, 27, 18, tzinfo=UTC)
    after_session = (CUTS[0], close, close + STEP)
    duplicated_at_close = (
        quote(close, "87", "one"),
        quote(close, "88", "two"),
        quote(close + STEP, "91"),
    )
    result = decode(build(schedule=after_session, prices=duplicated_at_close))
    assert result["reason"] == "outside_regular_session" and not result["selected_midpoints"]


def test_unfinalized_exit_preserves_bought_leg_without_guessing_net():
    sale_not_final = replace(EXIT, final=False)
    data = decode(build(prices=(ENTRY, sale_not_final)))
    assert data["status"] == "OPEN_UNVALUED" and data["reason"] == "not_final"
    assert [(f["side"], f["ref"]) for f in data["fills"]] == [("BUY", "entry-mark")]
    assert [(f["side"], f["ref"]) for f in data["selected_midpoints"]] == [
        ("BUY", "entry-mark"),
        ("SELL", "exit-mark"),
    ]
    assert data["cost"] is None


@pytest.mark.parametrize("bad", ["", "A" * 64, "z" * 64, "0" * 63, None])
def test_malformed_external_prefix_pin_not_accepted(bad):
    with pytest.raises(ValueError):
        resume_synthetic_condition_ledger(
            build(through=2), trusted_sha256=bad, schedule=CUTS, signals=SIGNALS, prices=PRICES
        )


@pytest.mark.parametrize("reverse", [False, True], ids=["large-loss", "large-gain"])
def test_bounded_admitted_fill_pair_can_have_a_longer_exact_derived_net(reverse):
    # Input bound applies to each mark/fill individually, not its derived P&L:
    # these opposite decimal scales require more than 128 characters together.
    a, b = Decimal("1E100"), Decimal("0." + "3" * 110)
    buy = replace(ENTRY, price=b if reverse else a)
    sell = replace(EXIT, price=a if reverse else b)
    prices = (buy, sell)
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.traps[Inexact] = True
        closed = build(prices=prices)
        assert closed == resume(build(through=2, prices=(buy,)), prices=prices)
    data = decode(closed)
    assert data["status"] == "CLOSED" and len(data["fills"]) == 2
    raw = data["cost"]
    assert len(raw["net"]) > 128
    gross = Fraction(sell.price) - Fraction(buy.price)
    expected = {
        "reference_gross": gross,
        "execution_gross": gross - Fraction(6, 100),
        "fee_cost": Fraction(2, 100),
        "spread_cost": Fraction(4, 100),
        "slippage_cost": Fraction(2, 100),
        "total_cost": Fraction(8, 100),
        "net": gross - Fraction(8, 100),
    }
    assert {k: Fraction(v) for k, v in raw.items()} == expected


@pytest.mark.parametrize("leg", [1, 2], ids=["entry", "exit"])
def test_midpoint_admitted_but_adverse_fill_above_s18_input_precision_is_unfilled(leg):
    enormous = replace(PRICES[leg - 1], price=Decimal("1e128"))
    tape = (enormous, EXIT) if leg == 1 else (ENTRY, enormous)
    prefix = build(prices=tape, through=2)
    closed = build(prices=tape)
    assert resume(prefix, prices=tape) == closed
    data = decode(closed)
    assert data["status"] == ("ENTRY_UNFILLED" if leg == 1 else "OPEN_UNVALUED")
    assert data["reason"] == "unsupported_fill_precision"
    assert len(data["fills"]) == leg - 1
    assert data["cost"] is None

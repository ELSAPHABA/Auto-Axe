"""S75: four-cut synthetic split-exit ledger, fixed quantity and exact residual."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal, Inexact, localcontext
from fractions import Fraction
from hashlib import sha256
from itertools import product

import pytest
from test_phase4_pit_fixture import ACTUAL, RELEASE, SCHEDULE
from test_phase4_synthetic_condition_ledger import build as build_s73
from test_phase4_synthetic_condition_ledger import quote

from autoaxe.domain.round_trip_cost import SyntheticFill
from autoaxe.domain.split_exit_cost import account_split_exit
from autoaxe.domain.synthetic_split_exit_ledger import (
    build_synthetic_split_exit_ledger,
    resume_synthetic_split_exit_ledger,
)
from autoaxe.domain.workflow_core import Graph
from autoaxe.domain.workflow_replay import build_workflow_replay_checkpoint

US = timedelta(microseconds=1)
STEP = timedelta(seconds=10)
OFFSET = timezone(timedelta(hours=5, minutes=45))
CUTS = tuple(RELEASE + n * STEP for n in range(4))
ROWS = (
    quote(CUTS[1], "100.27", "entry"),
    quote(CUTS[2], "103.44", "exit-one"),
    quote(CUTS[3], "102.10", "exit-two"),
)
SIGNALS = (SCHEDULE, ACTUAL)
SLOTS = ("ENTRY", "EXIT_1", "EXIT_2")
MASKS = tuple(product((False, True), repeat=3))
PIVOTS = tuple((left, right) for left in range(1, 4) for right in range(left + 1, 5))


def build(*, through=4, schedule=CUTS, signals=SIGNALS, prices=ROWS):
    return build_synthetic_split_exit_ledger(
        schedule=schedule, signals=signals, prices=prices, through=through
    )


def resume(prefix, *, through=4, schedule=CUTS, signals=SIGNALS, prices=ROWS, pin=None):
    return resume_synthetic_split_exit_ledger(
        prefix,
        trusted_sha256=prefix.sha256 if pin is None else pin,
        schedule=schedule,
        signals=signals,
        prices=prices,
        through=through,
    )


def decode(receipt):
    body = json.loads(receipt.canonical_json)
    canonical = json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    assert receipt.canonical_json == canonical
    assert receipt.sha256 == sha256(canonical.encode("utf-8")).hexdigest()
    assert (
        receipt.checkpoint.sha256
        == sha256(receipt.checkpoint.canonical_json.encode("utf-8")).hexdigest()
    )
    assert body["checkpoint_sha256"] == receipt.checkpoint.sha256
    assert body["completed_cuts"] == receipt.completed_cuts
    assert body["external_order_allowed"] is False
    return body


def _tape(mask):
    return tuple(row for row, present in zip(ROWS, mask, strict=True) if present)


def _cashflow(rows):
    buy, first, second = (Fraction(r.price) for r in rows)
    gross = first + second - 2 * buy
    return {
        "reference_gross": gross,
        "execution_gross": gross - Fraction(12, 100),
        "spread_cost": Fraction(8, 100),
        "slippage_cost": Fraction(4, 100),
        "fee_cost": Fraction(3, 100),
        "total_cost": Fraction(15, 100),
        "net": gross - Fraction(15, 100),
    }


def _assert_cost(cost, rows):
    assert {name: Fraction(value) for name, value in cost.items()} == _cashflow(rows)


@pytest.mark.parametrize("mask", MASKS, ids=lambda mask: "".join("1" if x else "0" for x in mask))
@pytest.mark.parametrize("horizon", [1, 2, 3, 4])
def test_all_presence_combinations_have_exact_slot_quantity_status_and_residual(mask, horizon):
    observed = decode(build(prices=_tape(mask), through=horizon))
    assert observed["decision_truth"] == "TRUE"
    attempted = () if horizon == 1 else (0,) if not mask[0] else tuple(range(horizon - 1))
    filled = tuple(i for i in attempted if mask[i])
    residual = 0 if 0 not in filled else 2 - sum(i > 0 for i in filled)
    if horizon == 1:
        expected = "WAIT_ENTRY"
    elif not mask[0]:
        expected = "ENTRY_UNFILLED"
    elif residual == 0:
        expected = "CLOSED"
    elif residual == 1:
        expected = "PARTIALLY_CLOSED"
    else:
        expected = "OPEN_UNVALUED" if horizon == 4 else "WAIT_EXIT"
    assert observed["status"] == expected
    assert observed["remaining_quantity"] == str(residual)
    assert observed["attempts"] == [
        {
            "leg": SLOTS[i],
            "cut": observed["schedule"][i + 1],
            "side": "BUY" if i == 0 else "SELL",
            "quantity": "2" if i == 0 else "1",
            "status": "FILLED" if mask[i] else "UNFILLED",
            "reason": None if mask[i] else "no_exact_visible_midpoint",
        }
        for i in attempted
    ]
    assert [item["leg"] for item in observed["fills"]] == [SLOTS[i] for i in filled]
    assert [item["leg"] for item in observed["selected_midpoints"]] == [SLOTS[i] for i in filled]
    for item, i in zip(observed["fills"], filled, strict=True):
        q, side = (2, "BUY") if i == 0 else (1, "SELL")
        assert item["side"] == side and item["ref"] == ROWS[i].ref
        assert item["revision"] == ROWS[i].revision
        assert item["reference_at"] == item["filled_at"] == observed["schedule"][i + 1]
        assert datetime.fromisoformat(item["filled_at"]) == CUTS[i + 1]
        assert Fraction(item["quantity"]) == q
        assert Fraction(item["reference_price"]) == Fraction(ROWS[i].price)
        friction = Fraction(3 if i == 0 else -3, 100)
        assert Fraction(item["execution_price"]) == Fraction(ROWS[i].price) + friction
        assert item["half_spread"] == "0.02" and item["fee"] == "0.01"
    if expected == "CLOSED":
        _assert_cost(observed["cost"], ROWS)
    else:
        assert observed["cost"] is None


@pytest.mark.parametrize("mask", MASKS)
@pytest.mark.parametrize("pivot,horizon", PIVOTS)
def test_every_verified_split_equals_continuous_with_independent_missing_legs(mask, pivot, horizon):
    tape = _tape(mask)
    prior_visible = tuple(row for row in tape if row.event_at <= CUTS[pivot - 1])
    prefix = build(prices=prior_visible, through=pivot)
    assert prefix == build(prices=tape, through=pivot)
    alias = tuple(cut.astimezone(OFFSET) for cut in CUTS)
    canonical = build(prices=tape, through=horizon)
    assert (
        resume(prefix, prices=tape[::-1], schedule=alias, signals=SIGNALS[::-1], through=horizon)
        == canonical
    )
    assert decode(canonical)["completed_cuts"] == horizon


@pytest.mark.parametrize(
    "signal,truth,status",
    [
        ((), "UNKNOWN", "INDETERMINATE"),
        ((SCHEDULE,), "UNKNOWN", "INDETERMINATE"),
        ((replace(ACTUAL, actual="9.99999"),), "FALSE", "NO_SIGNAL"),
        ((replace(ACTUAL, source_id="elsewhere"),), "UNKNOWN", "INDETERMINATE"),
        ((replace(ACTUAL, available_at=RELEASE + US),), "UNKNOWN", "INDETERMINATE"),
        ((replace(ACTUAL, released_at=RELEASE + US),), "UNKNOWN", "INDETERMINATE"),
    ],
)
def test_not_definitely_true_never_reads_even_conflicting_midpoints_or_executes(
    signal, truth, status
):
    conflict = (*ROWS, *(replace(row, ref="conflict-" + row.ref) for row in ROWS))
    for n in (1, 2, 3, 4):
        receipt = build(signals=signal, prices=conflict, through=n)
        observed = decode(receipt)
        assert observed["status"] == status and observed["decision_truth"] == truth
        assert observed["attempts"] == observed["fills"] == observed["selected_midpoints"] == []
        assert observed["remaining_quantity"] == "0" and observed["cost"] is None
        if n > 1:
            assert (
                resume(build(signals=signal, through=1), signals=signal, prices=conflict, through=n)
                == receipt
            )


def test_decision_only_first_cut_and_absent_entry_never_read_exits():
    low = replace(ACTUAL, actual="1")
    later_true = replace(ACTUAL, revision=3, released_at=CUTS[1], available_at=CUTS[1])
    later_false = replace(later_true, actual="1")
    assert decode(build(signals=(low, later_true)))["status"] == "NO_SIGNAL"
    assert decode(build(signals=(replace(ACTUAL, actual="10"), later_false)))["status"] == "CLOSED"
    exit_conflict = (ROWS[1], replace(ROWS[1], ref="conflicting-exit"), ROWS[2])
    no_entry = build(prices=exit_conflict)
    assert no_entry == build(prices=())
    assert decode(no_entry)["status"] == "ENTRY_UNFILLED"
    with pytest.raises(ValueError):
        build(prices=(ROWS[0], *exit_conflict))


@pytest.mark.parametrize("slot", range(3), ids=SLOTS)
@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_exact_both_known_clocks_and_no_later_retry_for_each_slot(slot, clock):
    row = ROWS[slot]
    late = replace(row, **{clock: row.event_at + US})
    missing = tuple(late if i == slot else candidate for i, candidate in enumerate(ROWS))
    expected = _tape(tuple(i != slot for i in range(3)))
    assert build(prices=missing) == build(prices=expected)
    late_high = replace(late, ref="late-revision", revision=7, price=Decimal("50"))
    assert build(prices=(*ROWS, late_high)) == build()
    known_high = replace(late_high, **{clock: row.event_at})
    report = decode(build(prices=(*ROWS, known_high)))
    assert report["fills"][slot]["ref"] == "late-revision"
    assert report["fills"][slot]["revision"] == 7
    _assert_cost(report["cost"], tuple(known_high if i == slot else r for i, r in enumerate(ROWS)))


@pytest.mark.parametrize("slot", range(3), ids=SLOTS)
@pytest.mark.parametrize(
    "fields,reason",
    [
        ({"final": False}, "not_final"),
        ({"currency": "EUR"}, "price_basis_mismatch"),
        ({"adjustment": "adjusted"}, "price_basis_mismatch"),
        ({"generation": "v2"}, "price_basis_mismatch"),
        ({"price": Decimal("0.03")}, "unsupported_two_sided_midpoint"),
        ({"price": Decimal("1e128")}, "unsupported_fill_precision"),
    ],
)
def test_newest_visible_ineligible_mark_never_falls_back_and_preserves_its_reason(
    slot, fields, reason
):
    newer = replace(ROWS[slot], ref="newer-unusable", revision=8, **fields)
    data = decode(build(prices=(*ROWS, newer)))
    assert data["attempts"][slot]["reason"] == reason
    assert data["attempts"][slot]["status"] == "UNFILLED"
    assert data["selected_midpoints"][slot]["ref"] == "newer-unusable"
    assert data["selected_midpoints"][slot]["revision"] == 8
    assert data["cost"] is None
    if slot == 0:
        assert (
            len(data["attempts"]) == 1 and not data["fills"] and data["remaining_quantity"] == "0"
        )
    else:
        assert len(data["attempts"]) == 3 and len(data["fills"]) == 2
        assert data["remaining_quantity"] == "1"
        assert [item["leg"] for item in data["fills"]] == [SLOTS[i] for i in range(3) if i != slot]
    assert build(prices=(newer, *ROWS[::-1])) == build(prices=(*ROWS, newer))
    prefix = build(prices=(*ROWS, newer), through=slot + 2)
    if slot < 2:
        with pytest.raises(ValueError):
            resume(prefix, prices=(*ROWS, replace(newer, ref="rewritten-reason")))


@pytest.mark.parametrize("slot", range(3), ids=SLOTS)
def test_wrong_series_and_nearby_marks_are_not_substitutes_for_a_slot(slot):
    row = ROWS[slot]
    alternatives = (
        replace(row, series_id="other-midpoint"),
        quote(row.event_at - US, "90", "before"),
        quote(row.event_at + US, "91", "after"),
    )
    absent = tuple(r for i, r in enumerate(ROWS) if i != slot)
    assert build(prices=(*absent, *alternatives)) == build(prices=absent)


@pytest.mark.parametrize("slot", range(3), ids=SLOTS)
def test_conflicting_same_revision_not_used_before_its_exact_attempt_and_duplicates_are_idempotent(
    slot,
):
    conflict = replace(ROWS[slot], ref="different", price=Decimal("80"))
    prefix = build(through=slot + 1)
    assert build(prices=(*ROWS, conflict), through=slot + 1) == prefix
    with pytest.raises(ValueError):
        build(prices=(*ROWS, conflict))
    with pytest.raises(ValueError):
        resume(prefix, prices=(*ROWS, conflict))
    assert build(prices=(*ROWS[::-1], ROWS[slot])) == build()


def test_first_exit_miss_does_not_prevent_second_and_conflict_at_second_is_not_suppressed():
    no_first = (ROWS[0], ROWS[2])
    middle = build(prices=no_first, through=3)
    result = decode(resume(middle, prices=no_first))
    assert result["remaining_quantity"] == "1" and result["cost"] is None
    assert [(r["leg"], r["quantity"]) for r in result["fills"]] == [("ENTRY", "2"), ("EXIT_2", "1")]
    conflicting = replace(ROWS[2], ref="conflicting-second")
    with pytest.raises(ValueError):
        resume(middle, prices=(*no_first, conflicting))
    # A late first-cut correction does not alter the already completed missed slot.
    correction = replace(ROWS[1], available_at=CUTS[3], ingested_at=CUTS[3])
    assert resume(middle, prices=(*no_first, correction)) == build(prices=no_first)


def test_actual_checkpoint_not_synthesized_and_old_receipt_bytes_are_unchanged():
    # Exact pre-change S73 hashes obtained directly on clean 9cb72bd.
    expected_s73 = (
        "33563fdec95f63c05ccab8a64a642efdea002992618d3642e3df6507ef01f3e0",
        "d5d3c8a4df9ce7598d23597b1dfacc57dbb3b48fbad993aa20ebfa7caa15267a",
        "04c18cdcf750d7a7438002a5caac41caed841becf2894205ba335d434abd75af",
    )
    changed = replace(ACTUAL, actual="2", revision=3, released_at=CUTS[2], available_at=CUTS[2])
    signals = (*SIGNALS, changed)
    for n in (1, 2, 3, 4):
        ledger = build(through=n, signals=signals)
        body = decode(ledger)
        assert body["format_version"] == "synthetic-split-exit-ledger-v1"
        assert body["scope"] == "HYPOTHETICAL_SYNTHETIC_REPLAY"
        assert body["policy"]["entry_quantity"] == "2" and body["policy"]["exit_quantity"] == "1"
        assert body["policy"]["fee_per_leg"] == "0.01"
        assert "account_id" not in body and "order_id" not in body
        cp = json.loads(ledger.checkpoint.canonical_json)
        assert cp["format_version"] == "workflow-replay-checkpoint-v1"
        assert {(x["node_id"], x["node_type"]) for x in cp["graph"]["nodes"]} == {
            ("signal", "indicator"),
            ("out", "condition_result"),
        }
        assert cp["state"]["evaluation_seq"] == n and cp["scope"]["series_id"] == "fixture-signal"
        assert cp["state"]["stopped"] is False
        for key in ("pending", "emitted", "children", "refresh_attempted", "action_activations"):
            assert not cp["state"].get(key)
        independent = build_workflow_replay_checkpoint(
            Graph.model_validate(cp["graph"]), rows=signals, cutoffs=CUTS[:n], **cp["scope"]
        )
        assert independent == ledger.checkpoint
        if n <= 3:
            assert build_s73(through=n).sha256 == expected_s73[n - 1]
            assert build(through=n).checkpoint == build_s73(through=n).checkpoint


def test_real_s19_cashflows_match_exact_rational_oracle_without_prorating_entry_fee():
    body = decode(build())
    _assert_cost(body["cost"], ROWS)
    complete = tuple(
        SyntheticFill(
            instrument_id="fixture-midpoint",
            currency="USD",
            side=leg["side"],
            reference_at=datetime.fromisoformat(leg["reference_at"]),
            filled_at=datetime.fromisoformat(leg["filled_at"]),
            quantity=Decimal(leg["quantity"]),
            reference_price=Decimal(leg["reference_price"]),
            execution_price=Decimal(leg["execution_price"]),
            half_spread=Decimal(leg["half_spread"]),
            fee=Decimal(leg["fee"]),
        )
        for leg in body["fills"]
    )
    accounted = account_split_exit(complete[0], complete[1:])
    assert {k: Decimal(v) for k, v in body["cost"].items()} == {
        k: getattr(accounted, k) for k in _cashflow(ROWS)
    }
    assert body["cost"]["net"] == "4.85"


@pytest.mark.parametrize("last,net", [("100.14", "-0.01"), ("100.15", "0"), ("100.16", "0.01")])
def test_true_zero_is_known_only_on_complete_position(last, net):
    tape = (
        replace(ROWS[0], price=Decimal("100")),
        replace(ROWS[1], price=Decimal("100")),
        replace(ROWS[2], price=Decimal(last)),
    )
    result = decode(build(prices=tape))
    assert result["status"] == "CLOSED" and result["cost"]["net"] == net
    assert decode(build(prices=tape[:2]))["cost"] is None
    assert decode(build(prices=(tape[0], tape[2])))["cost"] is None


@pytest.mark.parametrize("reverse", [False, True], ids=("huge-loss", "huge-gain"))
def test_exact_mixed_scale_derived_cost_exceeds_input_bound_without_rounding(reverse):
    large, small = Decimal("1E100"), Decimal("0." + "3" * 110)
    tape = tuple(
        replace(
            row, price=(small if reverse else large) if i == 0 else (large if reverse else small)
        )
        for i, row in enumerate(ROWS)
    )
    baseline = build(prices=tape)
    for sticky in (False, True):
        with localcontext() as ctx:
            ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax = 3, ROUND_DOWN, -9, 9
            ctx.traps[Inexact] = True
            ctx.clear_flags()
            ctx.flags[Inexact] = sticky
            flags, traps = ctx.flags.copy(), ctx.traps.copy()
            assert build(prices=tape[::-1]) == baseline
            assert resume(build(prices=tape, through=3), prices=tape) == baseline
            assert ctx.flags == flags and ctx.traps == traps
    cost = decode(baseline)["cost"]
    assert len(cost["net"]) > 128
    _assert_cost(cost, tape)


def test_future_only_payload_and_conflict_cannot_change_earlier_prefix():
    delayed = replace(ACTUAL, actual="12", revision=50, released_at=CUTS[3], available_at=CUTS[3])
    conflict = replace(delayed, actual="13")
    variants = (*SIGNALS, delayed, conflict)
    late_price = replace(ROWS[2], ref="conflict-exit2", price=Decimal("99"))
    for n in (1, 2, 3):
        assert build(through=n) == build(through=n, signals=variants, prices=(*ROWS, late_price))
    with pytest.raises(ValueError):
        build(signals=variants)
    with pytest.raises(ValueError):
        build(prices=(*ROWS, late_price))


def test_changed_schedule_prior_facts_or_self_repinned_tampering_rejected():
    prefix = build(through=3)
    body = decode(prefix)
    new_schedule = (*CUTS[:3], CUTS[3] + US)
    with pytest.raises(ValueError):
        resume(prefix, schedule=new_schedule)
    with pytest.raises(ValueError):
        resume(prefix, prices=(ROWS[0], replace(ROWS[1], ref="rewritten"), ROWS[2]))
    with pytest.raises(ValueError):
        resume(prefix, signals=(SCHEDULE, replace(ACTUAL, actual="12")))
    with pytest.raises(ValueError):
        resume(prefix, pin="0" * 64)
    body["remaining_quantity"] = "0"
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"))
    fabricated = replace(prefix, canonical_json=raw, sha256=sha256(raw.encode()).hexdigest())
    with pytest.raises(ValueError):
        resume(fabricated)
    with pytest.raises(ValueError):
        resume(replace(prefix, checkpoint=replace(prefix.checkpoint, canonical_json="{}")))


@pytest.mark.parametrize(
    "bad",
    [
        (),
        CUTS[:3],
        (*CUTS, CUTS[-1] + US),
        (CUTS[0], CUTS[1], CUTS[2], CUTS[2]),
        (CUTS[0], CUTS[1], CUTS[2], CUTS[3].replace(tzinfo=None)),
        list(CUTS),
    ],
)
def test_full_schedule_must_be_four_strictly_ordered_aware_tuple_cuts_even_for_prefix(bad):
    with pytest.raises(ValueError):
        build(schedule=bad, through=1)


@pytest.mark.parametrize("bad", [0, -1, 5, True, 1.0])
def test_through_requires_bounded_native_int(bad):
    with pytest.raises(ValueError):
        build(through=bad)


@pytest.mark.parametrize("source", ["signals", "prices"])
def test_bounded_tape_count_even_when_rows_future_and_unused(source):
    future_signal = replace(
        ACTUAL, revision=3, released_at=CUTS[3] + STEP, available_at=CUTS[3] + STEP
    )
    future_price = quote(CUTS[3] + STEP, "100", "future")
    initial, extra = (SIGNALS, future_signal) if source == "signals" else (ROWS, future_price)
    assert build(**{source: (*initial, *((extra,) * (1024 - len(initial))))}) == build()
    with pytest.raises(ValueError):
        build(through=1, **{source: (extra,) * 1025})


def test_first_exit_exact_early_close_unfilled_but_next_regular_open_can_sell_only_one():
    close = datetime(2026, 11, 27, 18, tzinfo=UTC)
    next_open = datetime(2026, 11, 30, 14, 30, tzinfo=UTC)
    cuts = (CUTS[0], close - US, close, next_open)
    rows = tuple(quote(cut, "100", slot) for cut, slot in zip(cuts[1:], SLOTS, strict=True))
    closed = decode(build(schedule=cuts, prices=rows))
    assert [(item["leg"], item["status"], item["reason"]) for item in closed["attempts"]] == [
        ("ENTRY", "FILLED", None),
        ("EXIT_1", "UNFILLED", "outside_regular_session"),
        ("EXIT_2", "FILLED", None),
    ]
    assert (
        closed["status"] == "PARTIALLY_CLOSED"
        and closed["remaining_quantity"] == "1"
        and closed["cost"] is None
    )
    assert [item["leg"] for item in closed["selected_midpoints"]] == ["ENTRY", "EXIT_2"]
    assert resume(
        build(schedule=cuts, prices=rows, through=3), schedule=cuts, prices=rows
    ) == build(schedule=cuts, prices=rows)


@pytest.mark.parametrize("slot", range(3), ids=SLOTS)
@pytest.mark.parametrize(
    "field,value",
    [("revision", True), ("revision", 2.0), ("revision", 2**53), ("final", 1), ("final", "true")],
)
def test_matching_visible_quote_requires_native_types_only_if_attempted(slot, field, value):
    malformed = replace(ROWS[slot], **{field: value})
    tape = tuple(malformed if i == slot else row for i, row in enumerate(ROWS))
    assert build(through=slot + 1, prices=tape) == build(through=slot + 1)
    with pytest.raises(ValueError):
        build(prices=tape)


@pytest.mark.parametrize(
    "pivot,horizon", [(1, 1), (2, 1), (2, 2), (3, 3), (4, 4), (1, 5), (1, True), (1, 2.0)]
)
def test_resume_requires_a_nonempty_strictly_advanced_native_int_suffix(pivot, horizon):
    with pytest.raises(ValueError):
        resume(build(through=pivot), through=horizon)


@pytest.mark.parametrize("pin", ["", "A" * 64, "g" * 64, "0" * 63, "0" * 65])
def test_resume_rejects_malformed_external_pin(pin):
    with pytest.raises(ValueError):
        resume(build(through=3), pin=pin)


def test_s73_receipts_cannot_be_reinterpreted_as_s75_prefixes():
    old = build_s73(through=2)
    with pytest.raises(ValueError):
        resume(old)


@pytest.mark.parametrize("closed_slot", (0, 2), ids=("entry", "second-exit"))
def test_exact_early_close_midpoint_is_not_read_even_when_conflicting(closed_slot):
    close = datetime(2026, 11, 27, 18, tzinfo=UTC)
    next_open = datetime(2026, 11, 30, 14, 30, tzinfo=UTC)
    cuts = (
        (CUTS[0], close, next_open, next_open + US)
        if closed_slot == 0
        else (CUTS[0], close - 2 * US, close - US, close)
    )
    rows = tuple(quote(cut, "100", slot) for cut, slot in zip(cuts[1:], SLOTS, strict=True))
    conflict = replace(rows[closed_slot], ref="contradictory-outside-session")
    ledger = build(schedule=cuts, prices=(*rows, conflict))
    assert ledger == build(schedule=cuts, prices=rows)
    body = decode(ledger)
    assert body["attempts"][closed_slot]["reason"] == "outside_regular_session"
    assert body["cost"] is None
    assert body["remaining_quantity"] == ("0" if closed_slot == 0 else "1")

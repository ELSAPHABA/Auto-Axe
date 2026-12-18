"""Durable ordinary early close of a twenty-session cycle with a retained fixture budget."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from test_workflow_core import graph_data
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner
from test_workflow_stop_refresh_race_db import mode_rows, source_refs

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import (
    XNYS_VERSION,
    Cycle,
    bounds,
    in_regular_session,
    new_cycle,
)
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RefreshAck, RunState, fresh

RUN_ID = "s230-ordinary-cycle"
START = datetime(2026, 11, 27, 15, tzinfo=UTC)
DAYS = 20


def definition():
    graph = graph_data()
    graph["workflow_id"] = "s230-ordinary-budget"
    graph["name"] = "S230 final reviewed session and run-wide fixture budget"
    graph["reset_policy"] = {"business_days": DAYS, "calendar_version": XNYS_VERSION}
    graph["execution_policy"] = "repeat_per_cycle"
    graph["risk"]["max_intents"] = 1
    return Graph.model_validate(graph)


def calendar_edges():
    dates = (START.date() + timedelta(days=offset) for offset in range(32))
    sessions = [(day, session) for day in dates if (session := bounds(day, XNYS_VERSION))]
    first_open = datetime(2026, 11, 27, 14, 30, tzinfo=UTC)
    prior_close = datetime(2026, 12, 23, 21, tzinfo=UTC)
    close = datetime(2026, 12, 24, 18, tzinfo=UTC)
    reopening = datetime(2026, 12, 28, 14, 30, tzinfo=UTC)
    next_close = datetime(2027, 1, 26, 21, tzinfo=UTC)
    assert sessions[0] == (date(2026, 11, 27), (first_open, START.replace(hour=18)))
    assert sessions[18][0] == prior_close.date() and sessions[18][1][1] == prior_close
    assert sessions[19][0] == close.date() and sessions[19][1][1] == close
    assert sessions[20][0] == reopening.date() and sessions[20][1][0] == reopening
    assert all(bounds(date(2026, 12, day), XNYS_VERSION) is None for day in (25, 26, 27))
    first_cycle = Cycle(first_open=first_open, last_close=close)
    next_cycle = Cycle(first_open=reopening, last_close=next_close)
    assert new_cycle(START, DAYS, XNYS_VERSION) == first_cycle
    assert new_cycle(close, DAYS, XNYS_VERSION) == next_cycle
    return prior_close, first_cycle, next_cycle


def frame(seq, at, *, evidence=True):
    return Evaluation(
        event_id=f"s230-e{seq}",
        evaluation_at=at,
        observations=tuple(
            Observation(
                series_id=series,
                observation_id=f"s230-{series}-{seq}",
                unit=unit,
                value=value,
                source_event_at=at,
                available_at=at,
                quality="fixture",
            )
            for series, unit, value in (
                ("signal", "index", "11"),
                ("halt", "index", "0"),
                ("price", "USD", "100"),
            )
            if evidence
        ),
    )


def read_mode(dsn):
    with psycopg.connect(dsn) as conn:
        rows = mode_rows(conn, RUN_ID)
        rows["intent_binding"] = conn.execute(
            "SELECT intent_id,reset_epoch,activation_id,action_ordinal,payload_hash "
            "FROM workflow.intents WHERE run_id=%s",
            (RUN_ID,),
        ).fetchall()
    return rows


def detail_of(client, path, saved, evaluated):
    response = client.get(path + "/detail")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    detail = response.json()
    assert (detail["definition"], detail["state"], detail["latest"]) == (
        saved,
        evaluated["state"],
        evaluated,
    )
    assert detail["clock"]["status"] == "manual" and not detail["committed_enrolled"]
    return detail


def assert_transition(graph, cycles, inputs, results):
    old, new = (c.model_dump(mode="json") for c in cycles)
    assert [step["state"]["cycle"] for step in results] == [old, old, old, old, new, new]
    assert [step["state"]["reset_epoch"] for step in results] == [0, 0, 0, 0, 1, 1]
    assert [step["source_quality_ok"] for step in results] == [True, True, False, True, False, True]
    [intent] = results[1]["new_intents"]
    assert [len(step["new_intents"]) for step in results] == [0, 1, 0, 0, 0, 0]
    assert [len(step["refresh_requests"]) for step in results] == [1, 0, 0, 0, 0, 0]
    for i, (raw, result) in enumerate(zip(inputs, results, strict=True), 1):
        state = result["state"]
        assert (state["run_id"], state["evaluation_seq"], state["evaluation_at"]) == (
            RUN_ID,
            i,
            raw["evaluation_at"],
        )
        assert not state["stopped"] and state["stop_reason"] is None
        assert state["emitted"] == ([intent] if i >= 2 else [])

    e1, done, nominal_close, just_before, reset, reopen = results
    [generation] = e1["refresh_requests"]
    assert [r["nodes"]["intent"]["reason"] for r in results] == [
        "refresh_requested",
        "dry_run_intent",
        "outside_regular_session",
        "intent_already_emitted",
        "outside_regular_session",
        "risk_or_quality",
    ]
    assert e1["state"]["pending"] == {"intent": generation}
    assert all(not result["state"]["pending"] for result in results[1:])
    for off_hours in (nominal_close, reset):
        assert len(off_hours["nodes"]) == len(graph.nodes)
        assert all(
            (r["raw"], r["effective"], r["reason"], r["input_refs"])
            == ("UNEVALUATED", "UNEVALUATED", "outside_regular_session", [])
            for r in off_hours["nodes"].values()
        )
    # The 19th close suppresses evaluation but has not cleared in-cycle evidence.
    assert nominal_close["state"]["memory"] == done["state"]["memory"]
    assert nominal_close["state"]["watermarks"] == done["state"]["watermarks"]
    assert nominal_close["state"]["refresh_attempted"] == ["intent"]
    before = just_before["state"]
    assert before["memory"] and len(before["watermarks"]) == 3
    assert before["refresh_attempted"] == ["intent"]
    assert just_before["nodes"]["intent"]["effective"] == "SKIPPED"
    # On the exact 20th close, present raw inputs are audit-only.
    assert not any(
        reset["state"].get(key)
        for key in ("memory", "watermarks", "refresh_attempted", "children", "action_activations")
    )
    assert reset["state"]["emitted"] == done["state"]["emitted"]
    assert reopen["nodes"]["c"]["effective"] == "TRUE"
    assert reopen["nodes"]["c"]["input_refs"] == ["s230-signal-6"]
    assert reopen["nodes"]["stop-c"]["effective"] == reopen["nodes"]["stop"]["effective"] == "FALSE"
    blocked = reopen["nodes"]["intent"]
    assert (blocked["raw"], blocked["effective"], blocked["input_refs"]) == (
        "UNKNOWN",
        "UNKNOWN",
        ["s230-signal-6"],
    )
    assert not reopen["state"]["refresh_attempted"]
    assert reopen["state"]["watermarks"] == {
        canonical_sha256(["series", sample["series_id"]]): [
            sample["source_event_at"],
            sample["observation_id"],
        ]
        for sample in inputs[5]["observations"]
    }
    # Isolate the max-intents check from the other gates behind the same reason.
    price = Observation.model_validate(inputs[5]["observations"][2])
    assert price.series_id == "price" and price.value == intent["price"] == "100"
    assert fresh(price, cycles[1].first_open, "USD", graph.risk.price_freshness_seconds)
    config = next(n.config for n in graph.nodes if n.node_type == "intent")
    assert intent["instrument_id"] == config.instrument_id in graph.risk.instrument_ids
    assert (
        0
        < Decimal(config.quantity)
        == Decimal(intent["quantity"])
        <= Decimal(graph.risk.max_quantity)
    )
    assert (
        2 * Decimal(intent["notional_usd"]) == Decimal("400") < Decimal(graph.risk.max_notional_usd)
    )
    assert graph.execution_policy == "repeat_per_cycle" and graph.risk.max_intents == 1
    return intent


@pytest.mark.integration
def test_ordinary_twentieth_session_reset_preserves_run_wide_fixture_budget(sequence_owner):
    owner, app, dry = sequence_owner
    previous, first_cycle, following = calendar_edges()
    close = first_cycle.last_close
    before_close = close - timedelta(milliseconds=1)
    reopening = following.first_open
    assert not in_regular_session(previous, XNYS_VERSION)
    assert not in_regular_session(close, XNYS_VERSION)
    assert all(in_regular_session(t, XNYS_VERSION) for t in (START, before_close, reopening))

    graph = definition()
    wire = graph.model_dump(mode="json")
    saved = {"data": wire, "approval_hash": graph.approval_hash()}
    response = owner.put(
        ROOT + "/workflows/" + graph.workflow_id, json={"expected_version": 0, "definition": wire}
    )
    assert (response.status_code, response.json()) == (200, saved)
    path = ROOT + "/dry-runs/" + RUN_ID
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN_ID,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": saved["approval_hash"],
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=RUN_ID).model_dump(mode="json"),
    )

    first = frame(1, START).model_dump(mode="json")
    accepted = owner.post(path + "/evaluate", json=first)
    assert accepted.status_code == 200, accepted.json()
    result = accepted.json()
    [request] = result["refresh_requests"]
    generation = request["generation"]
    assert generation == canonical_sha256([RUN_ID, 0, "intent", first["event_id"]])
    assert request["dependencies"] == ["halt", "price", "signal"]
    follow = frame(2, START + timedelta(seconds=1))
    asked = {"status": "completed", "event": follow.model_dump(mode="json")}
    refresh_path = path + "/refresh/" + generation
    response = owner.post(refresh_path, json=asked)
    assert response.status_code == 200, response.json()
    completed = response.json()
    [intent] = completed["new_intents"]
    assert intent["mode"] == "DRY_RUN" and intent["external_order_allowed"] is False
    assert intent["reset_epoch"] == 0 and intent["refresh_generation"] == generation
    assert intent["observation_id"] == "s230-price-2"
    assert intent["intent_id"] == canonical_sha256(
        ["DRY_RUN", graph.workflow_id, 1, RUN_ID, saved["approval_hash"], 0, "intent", 0]
    )
    follow_raw = follow.model_copy(
        update={"refresh": RefreshAck(generation=generation, status="completed")}
    ).model_dump(mode="json")
    old = read_mode(dry)
    assert old["generations"] == [
        (generation, "intent", request, 1, "completed", 2, "dry_run_intent")
    ]
    [receipt] = old["snapshots"]
    assert receipt[:4] == (
        generation,
        follow.event_id,
        canonical_sha256(follow_raw),
        follow_raw,
    )
    assert receipt[4] is not None
    assert old["intents"] == [(intent["intent_id"], "intent", 2, intent)]
    assert old["intent_binding"] == [(intent["intent_id"], 0, None, None, None)]
    detail_of(owner, path, saved, completed)
    inputs = [first, follow_raw]
    results = [result, completed]
    for event in (frame(3, previous, evidence=False), frame(4, before_close), frame(5, close)):
        raw = event.model_dump(mode="json")
        response = owner.post(path + "/evaluate", json=raw)
        assert response.status_code == 200, response.json()
        results.append(response.json())
        inputs.append(raw)
    # Independently committed reset visible before the first next-session submission.
    reset = results[-1]
    detail_of(owner, path, saved, reset)
    durable_reset = read_mode(dry)
    assert durable_reset["run"] == [(reset["state"], 5, False)]
    assert durable_reset["evaluations"][:2] == old["evaluations"]
    assert durable_reset["evaluations"][-1][4] == reset
    assert len(inputs[-1]["observations"]) == 3
    assert durable_reset["references"] == source_refs(*inputs)
    assert all(
        durable_reset[k] == old[k]
        for k in ("intents", "intent_binding", "generations", "snapshots")
    )

    raw = frame(6, reopening).model_dump(mode="json")
    response = owner.post(path + "/evaluate", json=raw)
    assert response.status_code == 200, response.json()
    last = response.json()
    inputs.append(raw)
    results.append(last)
    assert assert_transition(graph, (first_cycle, following), inputs, results) == intent
    detail = detail_of(owner, path, saved, last)
    history = owner.get(path + "/evaluations").json()
    assert history == {"data": results, "next_cursor": None}
    durable = read_mode(dry)
    assert durable["run"] == [(last["state"], 6, False)]
    assert durable["evaluations"][:5] == durable_reset["evaluations"]
    assert [row[:5] for row in durable["evaluations"]] == [
        (raw_input["event_id"], i, canonical_sha256(raw_input), raw_input, output)
        for i, (raw_input, output) in enumerate(zip(inputs, results, strict=True), 1)
    ]
    assert all(row[5] is not None for row in durable["evaluations"])
    assert durable["references"] == source_refs(*inputs) and len(durable["references"]) == 15
    assert all(
        durable[k] == old[k] for k in ("intents", "intent_binding", "generations", "snapshots")
    )
    assert durable["stop_audit"] == [] and durable["other_effects"] == (0, 0, 0, 0)
    audit = sequence_ledger(app, dry)
    payload = {"graph": wire, "groups": [], "children": []}
    assert audit[:3] == (
        [(graph.workflow_id, OWNER, 1)],
        [(graph.workflow_id, 1, saved["approval_hash"], wire)],
        [(RUN_ID, OWNER, graph.workflow_id, 1, "imported", payload, canonical_sha256(payload))],
    )

    for i, (raw_input, output) in enumerate(zip(inputs, results, strict=True)):
        replay = (
            owner.post(refresh_path, json=asked)
            if i == 1
            else owner.post(path + "/evaluate", json=raw_input)
        )
        assert (replay.status_code, replay.json()) == (200, output)
    other = {
        **raw,
        "observations": [{**raw["observations"][0], "value": "12"}, *raw["observations"][1:]],
    }
    refusal = owner.post(path + "/evaluate", json=other)
    assert refusal.status_code == 409
    assert refusal.json()["error"]["message"] == "event idempotency payload mismatch"
    assert detail_of(owner, path, saved, last) == detail
    assert owner.get(path + "/evaluations").json() == history
    assert read_mode(dry) == durable and sequence_ledger(app, dry) == audit

"""A continuously invoked child's own cycle resets without clearing the parent's hold."""

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_member_quorum_db import group_and_clock_ledgers
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, Cycle, bounds, in_regular_session
from autoaxe.domain.workflow_core import (
    Evaluation,
    EvaluationResult,
    Graph,
    NodeResult,
    Observation,
    RunState,
    Truth,
    evaluate,
)

MON_OPEN = datetime(2026, 11, 30, 14, 30, tzinfo=UTC)
MON_CLOSE = datetime(2026, 11, 30, 21, tzinfo=UTC)
TUE_OPEN = datetime(2026, 12, 1, 14, 30, tzinfo=UTC)
TUE_CLOSE = datetime(2026, 12, 1, 21, tzinfo=UTC)
FRI_CLOSE = datetime(2026, 12, 4, 21, tzinfo=UTC)
SERIES = "s270-shared-original"
RUN = "s270-parent-cycle"


def definitions():
    def signal():
        return node(
            "signal",
            "indicator",
            series_id=SERIES,
            unit="index",
            operator="GTE",
            threshold="10",
            trigger="level",
            freshness_seconds=30,
        )

    child = Graph.model_validate(
        {
            "workflow_id": "s270-child",
            "workflow_version": 1,
            "name": "S270 one-session child",
            "reset_policy": {"calendar_version": XNYS_VERSION, "business_days": 1},
            "nodes": [signal(), node("hold", "latch", hits=1), node("out", "condition_result")],
            "edges": [edge("signal", "hold"), edge("hold", "out")],
        }
    )
    parent = Graph.model_validate(
        {
            "workflow_id": "s270-parent",
            "workflow_version": 1,
            "name": "S270 five-session parent",
            "reset_policy": {"calendar_version": XNYS_VERSION, "business_days": 5},
            "nodes": [
                signal(),
                node("hold", "latch", hits=1),
                node(
                    "call",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                ),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [
                edge("signal", "hold"),
                edge("hold", "both"),
                edge("call", "both"),
                edge("both", "out"),
            ],
        }
    )
    return child, parent


@pytest.mark.integration
def test_ordinary_continuously_invoked_child_resets_own_cycle_only(sequence_owner):
    owner, app, mode = sequence_owner
    child, parent = definitions()
    records, versions = {}, []
    for graph in (child, parent):
        data = graph.model_dump(mode="json")
        record = {"data": data, "approval_hash": graph.approval_hash()}
        address = ROOT + "/workflows/" + graph.workflow_id
        saved = owner.put(address, json={"expected_version": 0, "definition": data})
        assert (saved.status_code, saved.json()) == (200, record)
        records[address] = record
        versions.append((graph.workflow_id, 1, record["approval_hash"], data))
    parent_record = records[ROOT + "/workflows/" + parent.workflow_id]
    pin = {"graph": parent_record["data"], "children": [versions[0][3]], "groups": []}
    digest = canonical_sha256(pin)

    def references():
        with psycopg.connect(app) as conn:
            return conn.execute(
                "SELECT workflow_id,workflow_version,child_id,child_version "
                "FROM control.workflow_references"
            ).fetchall()

    expected_link = [(parent.workflow_id, 1, child.workflow_id, 1)]
    assert references() == expected_link
    path = ROOT + "/dry-runs/" + RUN
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": parent.workflow_id,
            "workflow_version": 1,
            "approval_hash": parent_record["approval_hash"],
        },
    )
    prior = RunState(run_id=RUN)
    assert (started.status_code, started.json()) == (200, prior.model_dump(mode="json"))

    assert bounds(MON_OPEN.date(), XNYS_VERSION) == (MON_OPEN, MON_CLOSE)
    assert bounds(TUE_OPEN.date(), XNYS_VERSION) == (TUE_OPEN, TUE_CLOSE)
    assert bounds(FRI_CLOSE.date(), XNYS_VERSION)[1] == FRI_CLOSE
    parent_cycle = Cycle(first_open=MON_OPEN, last_close=FRI_CLOSE)
    child_cycles = (
        Cycle(first_open=MON_OPEN, last_close=MON_CLOSE),
        Cycle(first_open=TUE_OPEN, last_close=TUE_CLOSE),
    )
    steps = (
        (MON_CLOSE - timedelta(seconds=2), "11", Truth.TRUE, 0),
        (TUE_OPEN, "9", Truth.FALSE, 1),
        (TUE_OPEN + timedelta(seconds=1), "11", Truth.TRUE, 1),
    )
    child_id = canonical_sha256([RUN, "call"])
    mark = canonical_sha256(["series", SERIES])
    rows, results, commits, audit = [], [], [], []
    for seq, (at, value, truth, child_epoch) in enumerate(steps, 1):
        assert in_regular_session(at, XNYS_VERSION)
        low = seq == 2
        ref = f"s270-original-{seq}"
        current = (ref,)
        evidence = canonical_sha256(current)
        observation = Observation(
            series_id=SERIES,
            observation_id=ref,
            unit="index",
            value=value,
            source_event_at=at,
            available_at=at,
            quality="fixture",
        )
        event = Evaluation(event_id=f"s270-e{seq}", evaluation_at=at, observations=(observation,))
        raw = event.model_dump(mode="json")
        response = owner.post(path + "/evaluate", json=raw)
        assert (response.status_code, response.headers["cache-control"]) == (200, "no-store")
        result = response.json()
        actual = EvaluationResult.model_validate(result)
        state = actual.state
        assert (state.run_id, state.evaluation_seq, state.evaluation_at, state.reset_epoch) == (
            RUN,
            seq,
            at,
            0,
        )
        assert state.cycle == parent_cycle and set(state.children) == {"call"}
        inner = state.children["call"]
        assert (inner.run_id, inner.evaluation_seq, inner.evaluation_at, inner.reset_epoch) == (
            child_id,
            seq,
            at,
            child_epoch,
        )
        assert inner.cycle == child_cycles[child_epoch] and not inner.children
        for checkpoint in (state, inner):
            assert checkpoint.watermarks == {mark: (at, ref)}
            assert not any(
                (
                    checkpoint.stopped,
                    checkpoint.pending,
                    checkpoint.emitted,
                    checkpoint.refresh_attempted,
                    checkpoint.action_activations,
                )
            )
            assert set(checkpoint.memory) == {"signal", "hold"}
            signal = checkpoint.memory["signal"]
            assert (signal.last_ref, signal.last_raw, signal.last_value) == (
                evidence,
                truth,
                value,
            )
        assert state.memory["signal"].baseline == "11"
        assert inner.memory["signal"].baseline == ("9" if child_epoch else "11")
        root_hold, child_hold = (checkpoint.memory["hold"] for checkpoint in (state, inner))
        assert (root_hold.hits, root_hold.armed, root_hold.expires, root_hold.last_ref) == (
            1,
            low,
            None,
            canonical_sha256(["s270-original-1"]) if low else evidence,
        )
        assert (child_hold.hits, child_hold.armed, child_hold.expires, child_hold.last_ref) == (
            int(not low),
            low,
            None,
            None if low else evidence,
        )
        assert actual.source_quality_ok and not actual.new_intents and not actual.refresh_requests
        expected_signal = NodeResult(
            raw=truth, effective=truth, reason="evaluated", value=value, input_refs=current
        )
        expected_end = NodeResult(
            raw=truth, effective=truth, reason="condition_result", input_refs=current
        )
        assert actual.nodes == {
            "signal": expected_signal,
            "hold": NodeResult(
                raw=truth, effective=Truth.TRUE, reason="latched", hits=1, input_refs=current
            ),
            "call": expected_end.model_copy(update={"reason": "child:condition_result"}),
            "both": NodeResult(raw=truth, effective=truth, reason="logic", input_refs=current),
            "out": expected_end,
        }

        # Reconstruct finer child-node evidence from the exact pinned parent pre-state;
        # the actual database stores one root result with its nested checkpoint.
        trace = {}
        reconstructed = evaluate(
            parent, prior, event, workflows={(child.workflow_id, 1): child}, invocation_trace=trace
        )
        assert reconstructed == actual and set(trace) == {("call",)}
        nested = trace[("call",)]
        assert nested.state == inner and nested.source_quality_ok
        assert nested.nodes == {
            "signal": expected_signal,
            "hold": NodeResult(
                raw=truth, effective=truth, reason="latched", hits=int(not low), input_refs=current
            ),
            "out": expected_end,
        }

        results.append(result)
        rows.append((RUN, event.event_id, seq, canonical_sha256(raw), raw, result))
        audit.append((RUN, ref, canonical_sha256(raw["observations"][0])))
        durable = sequence_ledger(app, mode)
        assert durable == (
            [(child.workflow_id, OWNER, 1), (parent.workflow_id, OWNER, 1)],
            versions,
            [(RUN, OWNER, parent.workflow_id, 1, "imported", pin, digest)],
            [(RUN, OWNER, parent.workflow_id, 1, digest, pin, result["state"], seq, False)],
            rows,
            audit,
            (0, 0, 0, 0, 0),
        )
        aux = group_and_clock_ledgers(app, mode)
        assert aux[:4] == ([], [], [], (0, 0)) and aux[5] == (0, 0, 0)
        assert aux[4][:-1] == commits and len(aux[4]) == seq
        assert aux[4][-1][:3] == rows[-1][:3] and aux[4][-1][3] is not None
        commits, prior = aux[4], state

    for address, expected in records.items():
        pinned = owner.get(address, params={"version": 1})
        assert (pinned.status_code, pinned.json()) == (200, expected)
    detail = owner.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        parent_record,
        results[-1]["state"],
        results[-1],
    )
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    history = owner.get(path + "/evaluations")
    assert (history.status_code, history.headers["cache-control"], history.json()) == (
        200,
        "no-store",
        {"data": results, "next_cursor": None},
    )
    for _, _, _, _, body, result in rows:
        replay = owner.post(path + "/evaluate", json=body)
        assert (replay.status_code, replay.headers["cache-control"], replay.json()) == (
            200,
            "no-store",
            result,
        )
    assert owner.get(path + "/detail").content == detail.content
    assert owner.get(path + "/evaluations").content == history.content
    assert references() == expected_link
    assert sequence_ledger(app, mode) == durable and group_and_clock_ledgers(app, mode) == aux

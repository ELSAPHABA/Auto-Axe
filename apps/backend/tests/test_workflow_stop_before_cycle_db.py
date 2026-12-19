"""A later ordinary cycle rolls only an active peer, not an operator-stopped run."""

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from test_workflow_browser import typed_roundtrip_rows
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_retirement_release_browser import assert_disposable
from test_workflow_sequence_db import sequence_owner as sequence_owner
from test_workflow_stop_evaluate_race_db import assert_error, assert_row
from test_workflow_stop_refresh_race_db import mode_rows, source_refs

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, Cycle, bounds, in_regular_session
from autoaxe.domain.workflow_core import (
    Evaluation,
    EvaluationResult,
    Graph,
    Memory,
    NodeResult,
    Observation,
    RunState,
    Truth,
    fresh,
)

ACTIVE = "s291-active"
STOPPED = "s291-stopped"
FRIDAY = Cycle(
    first_open=datetime(2026, 11, 27, 14, 30, tzinfo=UTC),
    last_close=datetime(2026, 11, 27, 18, tzinfo=UTC),
)
MONDAY = Cycle(
    first_open=datetime(2026, 11, 30, 14, 30, tzinfo=UTC),
    last_close=datetime(2026, 11, 30, 21, tzinfo=UTC),
)
SERIES = "s291-fixture-signal"
TTL = 20


def definition():
    return Graph.model_validate(
        {
            "workflow_id": "s291-reset-only-condition",
            "workflow_version": 1,
            "name": "S291 same pin across an ordinary Stop and cycle",
            "reset_policy": {"business_days": 1, "calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "signal",
                    "indicator",
                    series_id=SERIES,
                    unit="index",
                    operator="GTE",
                    threshold="10",
                    trigger="level",
                    freshness_seconds=TTL,
                ),
                node("hold", "latch", hits=1),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "hold"), edge("hold", "out")],
        }
    )


def event(seq, at, value):
    observation = Observation(
        series_id=SERIES,
        observation_id=f"s291-original-{seq}",
        unit="index",
        value=value,
        source_event_at=at,
        available_at=at,
        quality="fixture",
    )
    assert in_regular_session(at, XNYS_VERSION) and fresh(observation, at, "index", TTL)
    return Evaluation(event_id=f"s291-e{seq}", evaluation_at=at, observations=(observation,))


def exact_step(run_id, frame, seq, *, truth, cycle):
    [sample] = frame.observations
    proof = (sample.observation_id,)
    evidence = canonical_sha256(proof)
    high = truth is Truth.TRUE
    state = RunState(
        run_id=run_id,
        evaluation_seq=seq,
        evaluation_at=frame.evaluation_at,
        reset_epoch=seq - 1,
        cycle=cycle,
        memory={
            "signal": Memory(
                last_ref=evidence,
                last_raw=truth,
                last_value=sample.value,
                baseline=sample.value,
                extreme=sample.value,
            ),
            "hold": Memory(hits=int(high), armed=not high, last_ref=evidence if high else None),
        },
        watermarks={
            canonical_sha256(["series", SERIES]): (sample.source_event_at, sample.observation_id)
        },
    )
    return EvaluationResult(
        state=state,
        nodes={
            "signal": NodeResult(
                raw=truth, effective=truth, reason="evaluated", input_refs=proof, value=sample.value
            ),
            "hold": NodeResult(
                raw=truth, effective=truth, reason="latched", input_refs=proof, hits=int(high)
            ),
            "out": NodeResult(
                raw=truth, effective=truth, reason="condition_result", input_refs=proof
            ),
        },
        new_intents=(),
        refresh_requests=(),
        source_quality_ok=True,
    ).model_dump(mode="json")


def read_200(reply):
    assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
    return reply.json()


def assert_runs(actual, original, expected):
    after = {row["run_id"]: row for row in actual}
    assert len(after) == len(actual) == len(expected)
    assert after == {
        run_id: {
            **original[run_id],
            "state": state,
            "evaluation_seq": state["evaluation_seq"],
            "stopped": state["stopped"],
        }
        for run_id, state in expected.items()
    }


@pytest.mark.integration
def test_ordinary_operator_stop_blocks_new_cycle_while_active_peer_resets_latch(sequence_owner):
    owner, app, mode = sequence_owner
    assert_disposable(app, mode)
    for cycle in (FRIDAY, MONDAY):
        assert bounds(cycle.first_open.date(), XNYS_VERSION) == (
            cycle.first_open,
            cycle.last_close,
        )
    assert not in_regular_session(FRIDAY.last_close, XNYS_VERSION)
    assert all(
        bounds(FRIDAY.first_open.date() + timedelta(days=days), XNYS_VERSION) is None
        for days in (1, 2)
    )
    e1 = event(1, FRIDAY.last_close - timedelta(milliseconds=1), "11")
    e2 = event(2, MONDAY.first_open, "9")
    wire1, wire2 = (frame.model_dump(mode="json") for frame in (e1, e2))

    graph = definition()
    data, approval = graph.model_dump(mode="json"), graph.approval_hash()
    assert data["nodes"][1]["config"] == {"hits": 1, "expires_seconds": None}
    record = {"data": data, "approval_hash": approval}
    definition_path = ROOT + "/workflows/" + graph.workflow_id
    assert (
        read_200(owner.put(definition_path, json={"expected_version": 0, "definition": data}))
        == record
    )
    pin = {"graph": data, "children": [], "groups": []}
    digest = canonical_sha256(pin)
    paths, first = {}, {}
    for run_id in (ACTIVE, STOPPED):
        path = ROOT + "/dry-runs/" + run_id
        paths[run_id] = path
        started = owner.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "approval_hash": approval,
            },
        )
        assert read_200(started) == RunState(run_id=run_id).model_dump(mode="json")
        first[run_id] = read_200(owner.post(path + "/evaluate", json=wire1))
        assert first[run_id] == exact_step(run_id, e1, 1, truth=Truth.TRUE, cycle=FRIDAY)

    app_before, mode_before = typed_roundtrip_rows(app, mode)
    assert set(key for key, rows in app_before.items() if rows) == {
        "workflows",
        "workflow_versions",
        "run_imports",
    }
    assert {
        row["run_id"]: (row["owner_ref"], row["status"], row["payload_hash"], row["payload"])
        for row in app_before["run_imports"]
    } == {run_id: (OWNER, "imported", digest, pin) for run_id in paths}
    original = {row["run_id"]: row for row in mode_before["runs"]}
    assert set(original) == set(paths) and len(mode_before["runs"]) == 2
    assert all(
        (row["owner_ref"], row["payload_hash"], row["definition"]) == (OWNER, digest, pin)
        for row in original.values()
    )
    early_states = {run_id: result["state"] for run_id, result in first.items()}
    assert_runs(mode_before["runs"], original, early_states)
    assert not any(
        rows
        for table, rows in mode_before.items()
        if table not in {"runs", "evaluations", "observation_refs"}
    )

    with psycopg.connect(mode, autocommit=True) as reader:
        assert reader.execute(
            "SELECT current_setting('server_version_num')::int/10000"
        ).fetchone() == (17,)
        before = {run_id: mode_rows(reader, run_id) for run_id in paths}
        for run_id, rows in before.items():
            assert rows["run"] == [(early_states[run_id], 1, False)]
            [original_eval] = rows["evaluations"]
            assert_row(original_eval, wire1, 1, first[run_id])
            assert rows["references"] == source_refs(wire1)
            assert not rows["stop_audit"] and rows["other_effects"] == (0, 0, 0, 0)

        # Request ordering only: Stop's database timestamp is not the synthetic Friday cut.
        stop = owner.post(paths[STOPPED] + "/stop")
        assert stop.request.method == "POST" and stop.request.content == b""
        terminal = {**early_states[STOPPED], "stopped": True, "stop_reason": "operator"}
        assert read_200(stop) == terminal
        stop_app, after_stop = typed_roundtrip_rows(app, mode)
        assert stop_app == app_before
        assert_runs(after_stop["runs"], original, {**early_states, STOPPED: terminal})
        [audit] = after_stop["stop_audit"]
        audit_at = datetime.fromisoformat(audit["created_at"])
        assert (audit["run_id"], audit["reason"]) == (STOPPED, "operator")
        assert audit_at.tzinfo is not None
        assert after_stop == {**mode_before, "runs": after_stop["runs"], "stop_audit": [audit]}
        stopped_rows = {
            **before[STOPPED],
            "run": [(terminal, 1, True)],
            "stop_audit": [("operator", audit_at)],
        }
        assert mode_rows(reader, STOPPED) == stopped_rows
        assert mode_rows(reader, ACTIVE) == before[ACTIVE]

        refused = owner.post(paths[STOPPED] + "/evaluate", json=wire2)
        assert_error(refused)
        assert refused.headers["x-request-id"] != stop.headers["x-request-id"]
        assert typed_roundtrip_rows(app, mode) == (app_before, after_stop)
        assert mode_rows(reader, STOPPED) == stopped_rows
        assert mode_rows(reader, ACTIVE) == before[ACTIVE]

        accepted = owner.post(paths[ACTIVE] + "/evaluate", json=wire2)
        assert accepted.request.content == refused.request.content
        second = read_200(accepted)
        assert second == exact_step(ACTIVE, e2, 2, truth=Truth.FALSE, cycle=MONDAY)
        later = mode_rows(reader, ACTIVE)
        active_old, new = later["evaluations"]
        assert [active_old] == before[ACTIVE]["evaluations"]
        assert_row(new, wire2, 2, second)
        assert later == {
            **before[ACTIVE],
            "run": [(second["state"], 2, False)],
            "evaluations": [active_old, new],
            "references": source_refs(wire1, wire2),
        }
        assert mode_rows(reader, STOPPED) == stopped_rows

    final_app, final_mode = typed_roundtrip_rows(app, mode)
    assert final_app == app_before
    assert_runs(final_mode["runs"], original, {ACTIVE: second["state"], STOPPED: terminal})
    changed = {"runs": final_mode["runs"]}
    for table in ("evaluations", "observation_refs"):
        assert len(mode_before[table]) == 2 and len(final_mode[table]) == 3
        assert all(entry in final_mode[table] for entry in mode_before[table])
        changed[table] = final_mode[table]
    assert final_mode == {**after_stop, **changed}

    assert read_200(owner.post(paths[STOPPED] + "/evaluate", json=wire1)) == first[STOPPED]
    assert read_200(owner.get(definition_path, params={"version": 1})) == record
    for run_id in paths:
        path = paths[run_id]
        expected = [first[run_id]] if run_id == STOPPED else [first[run_id], second]
        current = terminal if run_id == STOPPED else second["state"]
        view = read_200(owner.get(path + "/detail"))
        assert (view["definition"], view["state"], view["latest"]) == (
            record,
            current,
            expected[-1],
        )
        assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
        assert read_200(owner.get(path + "/evaluations")) == {"data": expected, "next_cursor": None}
    assert typed_roundtrip_rows(app, mode) == (final_app, final_mode)
    print(
        "S291 exact Fri17:59:59.999Z both #1/epoch0/hit1, no close frame; "
        "same Mon14:30Z E2 wire: stopped 409 retains Friday #1/epoch0/hit1+one audit, "
        "active 200 #2/epoch1/hit0 known FALSE; 3 scoped refs/results, exact old E1 replay."
    )

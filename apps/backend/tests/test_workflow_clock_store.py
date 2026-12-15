"""The fixture clock must use exact imported child definitions at every deadline."""

from datetime import timedelta
from unittest.mock import Mock

from test_workflow_core import NOW, child_graph, edge, node
from test_workflow_registry_integrity import connection

from autoaxe.domain.workflow_core import EvaluationResult, Graph, RunState
from autoaxe.infrastructure import workflow_store as store


def imported():
    child = child_graph()
    root = Graph.model_validate(
        {
            **child.model_dump(mode="json"),
            "workflow_id": "parent",
            "nodes": [
                node(
                    "sub",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=child.workflow_version,
                    approval_hash=child.approval_hash(),
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("sub", "out")],
        }
    )
    payload = store.Imported(graph=root, groups=(), children=(child,))
    return payload, {(child.workflow_id, child.workflow_version): child}


def test_enrollment_schedules_with_imported_workflow_pins(monkeypatch):
    payload, workflows = imported()
    state = RunState(run_id="run")
    due = NOW + timedelta(seconds=1)
    monkeypatch.setattr(store, "_run", Mock(return_value=(payload, state)))
    monkeypatch.setattr(store, "require_fixture_lane", Mock())
    monkeypatch.setattr(store, "_inbox_guard", Mock())
    monkeypatch.setattr(store, "advance", Mock())
    monkeypatch.setattr(store, "db_now", Mock(return_value=NOW))
    deadline = Mock(return_value=due)
    monkeypatch.setattr(store, "next_due", deadline)
    monkeypatch.setattr(
        store, "clock_status", Mock(return_value=store.ClockStatus(status="active"))
    )
    conn = connection(None, None)

    store.enable_clock(conn, "owner", state.run_id, "digest", 1)

    deadline.assert_called_once_with(state, payload.graph, workflows=workflows)
    assert conn.execute.call_args.args[1] == (state.run_id, 1, due)


def test_worker_transition_and_reschedule_use_same_imported_workflow_pins(monkeypatch):
    payload, workflows = imported()
    state = RunState(run_id="run")
    lease = store.ClockLease(
        run_id=state.run_id,
        owner="owner",
        digest="a" * 64,
        auth_version=1,
        fence=1,
        worker="worker",
        due=NOW,
    )
    next_state = state.model_copy(update={"evaluation_at": NOW, "evaluation_seq": 1})
    result = EvaluationResult(state=next_state, nodes={}, refresh_requests=(), new_intents=())
    due = NOW + timedelta(seconds=1)
    monkeypatch.setattr(store, "_run", Mock(return_value=(payload, state)))
    monkeypatch.setattr(store, "db_now", Mock(return_value=NOW))
    monkeypatch.setattr(store, "_pending_integrity", Mock())
    transition = Mock(return_value=result)
    monkeypatch.setattr(store, "clock_transition", transition)
    deadline = Mock(return_value=due)
    monkeypatch.setattr(store, "next_due", deadline)
    monkeypatch.setattr(store, "_persist_result", Mock())
    monkeypatch.setattr(
        store, "clock_status", Mock(return_value=store.ClockStatus(status="active"))
    )
    conn = connection(("active", 1, 1, "worker", NOW, NOW + timedelta(seconds=30)), None)

    store.consume_clock(conn, lease, authorized=True)

    transition.assert_called_once_with(payload.graph, state, NOW, workflows=workflows)
    deadline.assert_called_once_with(next_state, payload.graph, workflows=workflows)
    assert conn.execute.call_args.args[1] == ("active", due, None, True, NOW, state.run_id)

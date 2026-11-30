"""Clock cannot promote mixed conditions or reuse invalidated continuity."""

from datetime import timedelta

from test_workflow_core import edge, node
from test_workflow_intraday_market import NOW
from test_workflow_mixed_preview import definitions, event, mixed_graph, policy

from autoaxe.domain import workflow_mixed_clock as clock
from autoaxe.domain.workflow_calendar import XNYS_VERSION, new_cycle
from autoaxe.domain.workflow_core import Graph, Memory, RunState, Truth, evaluate


def test_mixed_clock_timers_and_latch_without_achievements():
    gs = definitions()
    p = policy()
    raw = mixed_graph(gs, p, trigger="cross_up").model_dump(mode="json")
    raw["nodes"].extend(
        [
            node("wait", "wait", seconds=2),
            node("timeout", "timeout", seconds=4),
            node("cooldown", "cooldown", seconds=5),
        ]
    )
    raw["edges"] = [e for e in raw["edges"] if e["target_node_id"] != "out"] + [
        edge("latch", "wait"),
        edge("wait", "timeout"),
        edge("timeout", "cooldown"),
        edge("cooldown", "out"),
    ]
    graph = Graph.model_validate(raw)
    state = RunState(
        run_id="mixed-clock",
        evaluation_seq=5,
        evaluation_at=NOW,
        cycle=new_cycle(NOW, 1, XNYS_VERSION),
        memory={
            "relative": Memory(last_value="2", last_ref="a" * 64),
            "latch": Memory(hits=2, armed=False, expires=NOW + timedelta(seconds=3)),
            "wait": Memory(since=NOW, last_raw=Truth.TRUE),
            "timeout": Memory(since=NOW, last_raw=Truth.TRUE),
            "cooldown": Memory(since=NOW, last_raw=Truth.TRUE),
        },
    )
    assert not clock.needed(graph, state, NOW + timedelta(seconds=1), invalidate=False)
    wait = clock.transition(graph, state, NOW + timedelta(seconds=2), invalidate=False)
    assert wait.nodes["wait"].reason == "mixed_clock_wait_due_requires_event"
    assert wait.state.memory["wait"].since == NOW
    latch = clock.transition(graph, wait.state, NOW + timedelta(seconds=3), invalidate=False)
    assert latch.nodes["latch"].reason == "mixed_clock_latch_expired"
    assert latch.state.memory["latch"] == Memory(armed=False)
    assert latch.state.memory["wait"].since is None
    assert latch.state.memory["relative"] == state.memory["relative"]
    timeout = clock.transition(graph, latch.state, NOW + timedelta(seconds=4), invalidate=False)
    assert timeout.nodes["timeout"].reason == "mixed_clock_timeout_due_requires_event"
    cooldown = clock.transition(graph, timeout.state, NOW + timedelta(seconds=5), invalidate=False)
    assert cooldown.nodes["cooldown"].reason == "mixed_clock_cooldown_due_requires_event"
    lost = clock.transition(graph, cooldown.state, NOW + timedelta(seconds=6), invalidate=True)
    assert not lost.state.memory
    assert not clock.needed(graph, lost.state, NOW + timedelta(seconds=7), invalidate=True)
    assert state.cycle is not None
    reset = clock.transition(graph, lost.state, state.cycle.last_close, invalidate=True)
    assert reset.state.reset_epoch == 1
    assert not reset.state.memory and not reset.state.watermarks
    assert all(n.reason == "clock_reset" for n in reset.nodes.values())
    for result in (wait, latch, timeout, cooldown, lost, reset):
        assert (
            not result.source_quality_ok and not result.new_intents and not result.refresh_requests
        )
        assert all(n.effective != Truth.TRUE and not n.input_refs for n in result.nodes.values())


def test_mixed_clock_gap_requires_new_crossing_history():
    gs = definitions()
    p = policy()
    graph = mixed_graph(gs, p, trigger="cross_up")
    mapping = {(g.group_id, g.version): g for g in gs}
    first = evaluate(
        graph, RunState(run_id="mixed-clock-gap"), event(gs, p, 1, "0", "0"), groups=mapping
    )
    second = evaluate(graph, first.state, event(gs, p, 2, "3", "1"), groups=mapping)
    assert second.nodes["latch"].hits == 1
    gap = clock.transition(graph, second.state, NOW + timedelta(seconds=3), invalidate=True)
    assert gap.state.watermarks == second.state.watermarks
    recovered = evaluate(graph, gap.state, event(gs, p, 4, "3", "1"), groups=mapping)
    assert recovered.nodes["relative"].effective == Truth.UNKNOWN
    assert recovered.nodes["latch"].hits == 0

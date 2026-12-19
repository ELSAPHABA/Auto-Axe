"""A Sequence forgets its stage only when its entire local path is unselected."""

from datetime import UTC, datetime, timedelta

import pytest
from test_workflow_cooldown_reentry_db import node_result
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_member_quorum_db import group_and_clock_ledgers
from test_workflow_retirement_release_browser import assert_disposable
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import (
    Evaluation,
    Graph,
    Memory,
    Observation,
    RunState,
    Truth,
    fresh,
)

RUN = "s288-ordinary"
T = datetime(2026, 11, 27, 15, tzinfo=UTC)
FRESHNESS = 10
INPUTS = (("11", "11", "9"), ("9", "9", "11"), ("11", "9", "11"))


def definition():
    return Graph.model_validate(
        {
            "workflow_id": "s288-sequence-selection",
            "workflow_version": 1,
            "name": "S288 ordinary fully and partly gated Sequences",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *(
                    node(
                        ident,
                        "indicator",
                        series_id=f"s288-{series}",
                        unit="index",
                        trigger="level",
                        operator="GTE",
                        threshold="10",
                        freshness_seconds=FRESHNESS,
                    )
                    for ident, series in (
                        ("guard", "g"),
                        ("a-gated", "a"),
                        ("a-continuous", "a"),
                        ("b-gated", "b"),
                    )
                ),
                node("branch", "branch"),
                node("full", "sequence"),
                node("partial", "sequence"),
                node("full-out", "condition_result"),
                node("partial-out", "condition_result"),
            ],
            "edges": [
                edge("guard", "branch"),
                edge("branch", "a-gated", "true", "activation"),
                edge("branch", "b-gated", "true", "activation"),
                edge("a-gated", "full"),
                edge("a-continuous", "partial"),
                edge("b-gated", "full"),
                edge("b-gated", "partial"),
                edge("full", "full-out"),
                edge("partial", "partial-out"),
            ],
        }
    )


def ref(name, seq):
    return f"s288-{name}-{seq}"


def timeline():
    for seq, (g, a, b) in enumerate(INPUTS, 1):
        source = T + timedelta(seconds=seq - 1)
        available = source + timedelta(milliseconds=50)
        cut = source + timedelta(milliseconds=100)
        assert source < available < cut
        assert all(in_regular_session(at, XNYS_VERSION) for at in (source, available, cut))
        event = Evaluation(
            event_id=f"s288-e{seq}",
            evaluation_at=cut,
            observations=tuple(
                Observation(
                    observation_id=ref(series, seq),
                    series_id=f"s288-{series}",
                    unit="index",
                    value=value,
                    source_event_at=source,
                    available_at=available,
                    quality="fixture",
                )
                for series, value in (("b", b), ("g", g), ("a", a))
            ),
        )
        assert all(fresh(o, cut, "index", FRESHNESS) for o in event.observations)
        yield event


def assert_step(seq, event, result):
    true, false, skipped = Truth.TRUE, Truth.FALSE, Truth.SKIPPED
    g, a, b = (ref(name, seq) for name in ("g", "a", "b"))
    raw = event.model_dump(mode="json")
    state = result["state"]
    assert (
        state["run_id"],
        state["evaluation_seq"],
        state["evaluation_at"],
        state["reset_epoch"],
        state["stopped"],
        state["stop_reason"],
    ) == (RUN, seq, raw["evaluation_at"], 0, False, None)
    assert not any(
        state.get(key)
        for key in ("pending", "emitted", "refresh_attempted", "children", "action_activations")
    )
    assert result["new_intents"] == result["refresh_requests"] == []
    # Admission and source quality are global; node selection and stage consumption are not.
    assert result["source_quality_ok"] is True
    assert state["watermarks"] == {
        canonical_sha256(["series", o["series_id"]]): [o["source_event_at"], o["observation_id"]]
        for o in raw["observations"]
    }
    g_v, a_v, b_v = INPUTS[seq - 1]
    gate = false if seq == 2 else true
    a_truth = true if seq == 1 else false
    b_truth = false if seq == 1 else true
    is_selected = seq != 2
    a_node = node_result(a_truth, a_truth, "evaluated", (a,), a_v)
    b_node = node_result(b_truth, b_truth, "evaluated", (b,), b_v)
    inactive = node_result(skipped, skipped, "inactive")
    local_skip = node_result(skipped, skipped, "unselected_path")
    full_stage = (1, None, 0)[seq - 1]
    partial_stage = (1, 1, 2)[seq - 1]
    partial = true if partial_stage == 2 else false
    current = (a, b)
    partial_current = current if is_selected else (a,)
    assert result["nodes"] == {
        "guard": node_result(gate, gate, "evaluated", (g,), g_v),
        "branch": node_result(gate, gate, "branch", (g,)),
        "a-continuous": a_node,
        "a-gated": a_node if is_selected else inactive,
        "b-gated": b_node if is_selected else inactive,
        "full": (
            node_result(false, false, f"sequence:{full_stage}/2", current)
            if is_selected
            else local_skip
        ),
        "full-out": (
            node_result(false, false, "condition_result", current) if is_selected else local_skip
        ),
        "partial": node_result(partial, partial, f"sequence:{partial_stage}/2", partial_current),
        "partial-out": node_result(partial, partial, "condition_result", partial_current),
    }
    expected_a_key = canonical_sha256([0, [ref("a", 1)]])
    b3_key = canonical_sha256([1, [ref("b", 3)]])
    memory = state["memory"]
    assert set(memory) == {"guard", "a-continuous", "partial"} | (
        {"a-gated", "b-gated", "full"} if is_selected else set()
    )
    if full_stage is not None:
        assert memory["full"] == Memory(
            stage=full_stage, last_ref=expected_a_key if seq == 1 else None
        ).model_dump(mode="json")
    assert memory["partial"] == Memory(
        stage=partial_stage, last_ref=expected_a_key if seq != 3 else b3_key
    ).model_dump(mode="json")
    if seq == 3:
        assert memory["a-gated"]["baseline"] == "9" and memory["b-gated"]["baseline"] == "11"
        assert memory["a-continuous"]["baseline"] == "11"


@pytest.mark.integration
def test_ordinary_sequence_forgets_stage_only_for_fully_unselected_inputs(sequence_owner):
    owner, app, mode = sequence_owner
    assert_disposable(app, mode)
    graph = definition()
    data, approval = graph.model_dump(mode="json"), graph.approval_hash()
    record = {"data": data, "approval_hash": approval}
    definition_path = ROOT + "/workflows/" + graph.workflow_id
    saved = owner.put(definition_path, json={"expected_version": 0, "definition": data})
    assert (saved.status_code, saved.headers["cache-control"], saved.json()) == (
        200,
        "no-store",
        record,
    )
    path = ROOT + "/dry-runs/" + RUN
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": approval,
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=RUN).model_dump(mode="json"),
    )
    pin = {"graph": data, "children": [], "groups": []}
    digest = canonical_sha256(pin)
    originals, outputs, stamps, audit = [], [], [], {}
    for seq, event in enumerate(timeline(), 1):
        raw = event.model_dump(mode="json")
        reply = owner.post(path + "/evaluate", json=raw)
        assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
        result = reply.json()
        assert_step(seq, event, result)
        outputs.append(result)
        state = result["state"]
        originals.append((RUN, event.event_id, seq, canonical_sha256(raw), raw, result))
        for row in raw["observations"]:
            ident = row["observation_id"]
            assert ident not in audit
            audit[ident] = canonical_sha256(row)
        assert len(audit) == seq * 3
        durable = (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, approval, data)],
            [(RUN, OWNER, graph.workflow_id, 1, "imported", pin, digest)],
            [(RUN, OWNER, graph.workflow_id, 1, digest, pin, state, seq, False)],
            originals,
            [(RUN, ident, h) for ident, h in sorted(audit.items())],
            (0, 0, 0, 0, 0),
        )
        assert sequence_ledger(app, mode) == durable
        aux = group_and_clock_ledgers(app, mode)
        assert aux[:4] == ([], [], [], (0, 0)) and aux[5] == (0, 0, 0)
        assert len(aux[4]) == seq and aux[4][:-1] == stamps
        assert aux[4][-1][:3] == originals[-1][:3] and aux[4][-1][3] is not None
        stamps = aux[4]

    pinned = owner.get(definition_path, params={"version": 1})
    detail = owner.get(path + "/detail")
    history = owner.get(path + "/evaluations")
    for reply in (pinned, detail, history):
        assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
    assert pinned.json() == record
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        record,
        outputs[-1]["state"],
        outputs[-1],
    )
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    assert history.json() == {"data": outputs, "next_cursor": None}
    for _, _, _, _, body, stored in originals:
        replay = owner.post(path + "/evaluate", json=body)
        assert (replay.status_code, replay.headers["cache-control"], replay.json()) == (
            200,
            "no-store",
            stored,
        )
    assert owner.get(path + "/detail").content == detail.content
    assert owner.get(path + "/evaluations").content == history.content
    assert sequence_ledger(app, mode) == durable and group_and_clock_ledgers(app, mode) == aux
    print(
        "S288 ordinary clean PG17 Sequence: full=1/2,SKIPPED,0/2 partial=1/2,1/2,2/2; "
        "qualified B2 globally marked and audited but absent from local proofs; "
        f"original evaluations={len(stamps)} raw observations={len(audit)} exact replays=3"
    )

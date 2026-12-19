"""Ordinary Cooldown reselection starts a local timer, not its active sibling."""

from datetime import UTC, datetime, timedelta

import pytest
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_member_quorum_db import group_and_clock_ledgers
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import (
    Evaluation,
    Graph,
    Memory,
    NodeResult,
    Observation,
    RunState,
    Truth,
)

RUN = "s277-ordinary"
T = datetime(2026, 11, 27, 15, tzinfo=UTC)


def definition():
    return Graph.model_validate(
        {
            "workflow_id": "s277-local-cooldown-reentry",
            "workflow_version": 1,
            "name": "S277 condition-only Cooldown selection isolation",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *(
                    node(
                        ident,
                        "indicator",
                        series_id=f"s277-{ident}",
                        unit="index",
                        trigger="level",
                        operator="GTE",
                        threshold="10",
                        freshness_seconds=10,
                    )
                    for ident in ("gate", "signal")
                ),
                node("gated", "cooldown", seconds=5),
                node("always", "cooldown", seconds=5),
                node("gated-out", "condition_result"),
                node("always-out", "condition_result"),
            ],
            "edges": [
                edge("gate", "gated", target_port="activation"),
                edge("signal", "gated"),
                edge("signal", "always"),
                edge("gated", "gated-out"),
                edge("always", "always-out"),
            ],
        }
    )


def observation(ident, label, offset, value):
    stamp = T + timedelta(seconds=offset)
    return Observation(
        series_id=f"s277-{ident}",
        observation_id=f"s277-{label}",
        unit="index",
        value=value,
        source_event_at=stamp,
        available_at=stamp,
        quality="fixture",
    )


def node_result(raw, effective, reason, refs=(), value=None):
    return NodeResult(
        raw=raw, effective=effective, reason=reason, input_refs=refs, value=value
    ).model_dump(mode="json")


@pytest.mark.integration
def test_ordinary_cooldown_reselection_resets_only_gated_timer(sequence_owner):
    owner, app, mode = sequence_owner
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
    pin = {"graph": data, "children": [], "groups": []}
    digest = canonical_sha256(pin)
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

    signal = observation("signal", "P", 0, "11")
    gates = tuple(
        observation("gate", f"G{i + 1}", i, value) for i, value in enumerate(("11", "9", "11"))
    )
    true, false, skipped = Truth.TRUE, Truth.FALSE, Truth.SKIPPED
    # E4 resubmits both current originals without another gate or signal transition.
    steps = (
        (gates[0], true, true, 0, 2),
        (gates[1], false, skipped, None, 3),
        (gates[2], true, true, 2, 4),
        (gates[2], true, false, 2, 4),
    )
    originals, outputs, commits = [], [], []
    audit = set()
    p_proof = (signal.observation_id,)
    p_raw = signal.model_dump(mode="json")
    for seq, (gate, gate_truth, gated, anchor, count) in enumerate(steps, 1):
        cut = T + timedelta(seconds=seq - 1)
        assert all(in_regular_session(at, XNYS_VERSION) for at in (T, gate.source_event_at, cut))
        assert all(
            row.source_event_at == row.available_at <= cut
            and cut - row.source_event_at < timedelta(seconds=5)
            for row in (signal, gate)
        )
        event = Evaluation(event_id=f"s277-e{seq}", evaluation_at=cut, observations=(gate, signal))
        raw = event.model_dump(mode="json")
        assert raw["observations"][1] == p_raw
        if seq == 4:
            assert raw["observations"] == originals[-1][4]["observations"]

        response = owner.post(path + "/evaluate", json=raw)
        assert (response.status_code, response.headers["cache-control"]) == (200, "no-store")
        result = response.json()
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
            state.get(k)
            for k in ("pending", "emitted", "refresh_attempted", "children", "action_activations")
        )
        assert result["new_intents"] == result["refresh_requests"] == []
        assert result["source_quality_ok"] is True

        active = gated is not skipped
        always = true if seq == 1 else false
        gated_proof = p_proof if active else ()
        assert result["nodes"] == {
            "gate": node_result(
                gate_truth,
                gate_truth,
                "same_observation" if seq == 4 else "evaluated",
                (gate.observation_id,),
                gate.value,
            ),
            "signal": node_result(
                true, true, "evaluated" if seq == 1 else "same_observation", p_proof, "11"
            ),
            "gated": node_result(
                true if active else skipped,
                gated,
                "cooldown" if active else "inactive",
                gated_proof,
            ),
            "gated-out": node_result(
                gated, gated, "condition_result" if active else "unselected_path", gated_proof
            ),
            "always": node_result(true, always, "cooldown", p_proof),
            "always-out": node_result(always, always, "condition_result", p_proof),
        }
        memories = state["memory"]
        assert set(memories) == (
            {"signal", "gate", "always", "gated"} if active else {"signal", "gate", "always"}
        )
        assert memories["always"] == Memory(since=T, last_raw=true).model_dump(mode="json")
        if anchor is not None:
            assert memories["gated"] == Memory(
                since=T + timedelta(seconds=anchor), last_raw=true
            ).model_dump(mode="json")
        for ident, source, truth in (("gate", gate, gate_truth), ("signal", signal, true)):
            assert memories[ident] == Memory(
                last_ref=canonical_sha256([source.observation_id]),
                last_raw=truth,
                last_value=source.value,
                baseline="11",
                extreme="11",
            ).model_dump(mode="json")
        assert state["watermarks"] == {
            canonical_sha256(["series", item["series_id"]]): [
                item["source_event_at"],
                item["observation_id"],
            ]
            for item in raw["observations"]
        }

        audit.update(
            (RUN, item["observation_id"], canonical_sha256(item)) for item in raw["observations"]
        )
        assert len(audit) == count
        assert {row for row in audit if row[1] == signal.observation_id} == {
            (RUN, signal.observation_id, canonical_sha256(p_raw))
        }
        outputs.append(result)
        originals.append((RUN, event.event_id, seq, canonical_sha256(raw), raw, result))
        durable = (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, approval, data)],
            [(RUN, OWNER, graph.workflow_id, 1, "imported", pin, digest)],
            [(RUN, OWNER, graph.workflow_id, 1, digest, pin, state, seq, False)],
            originals,
            sorted(audit),
            (0, 0, 0, 0, 0),
        )
        assert sequence_ledger(app, mode) == durable
        aux = group_and_clock_ledgers(app, mode)
        assert aux[:4] == ([], [], [], (0, 0)) and aux[5] == (0, 0, 0)
        assert len(aux[4]) == seq and aux[4][:-1] == commits
        assert aux[4][-1][:3] == originals[-1][:3] and aux[4][-1][3] is not None
        commits = aux[4]

    pinned = owner.get(definition_path, params={"version": 1})
    assert (pinned.status_code, pinned.headers["cache-control"], pinned.json()) == (
        200,
        "no-store",
        record,
    )
    detail = owner.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        record,
        outputs[-1]["state"],
        outputs[-1],
    )
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    history = owner.get(path + "/evaluations")
    assert (history.status_code, history.headers["cache-control"], history.json()) == (
        200,
        "no-store",
        {"data": outputs, "next_cursor": None},
    )
    for _, _, _, _, body, result in originals:
        replay = owner.post(path + "/evaluate", json=body)
        assert (replay.status_code, replay.headers["cache-control"], replay.json()) == (
            200,
            "no-store",
            result,
        )
    assert owner.get(path + "/detail").content == detail.content
    assert owner.get(path + "/evaluations").content == history.content
    assert sequence_ledger(app, mode) == durable and group_and_clock_ledgers(app, mode) == aux

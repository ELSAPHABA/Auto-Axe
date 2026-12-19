"""An equal-time scalar identity is audited separately from per-series admission."""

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

T = datetime(2026, 11, 27, 15, tzinfo=UTC)
RUN = "s279-ordinary"
TTL = 5
ALIAS = "s279-a1-alias"


def definition():
    return Graph.model_validate(
        {
            "workflow_id": "s279-scalar-equal-time",
            "workflow_version": 1,
            "name": "S279 ordinary equal-time scalar admission",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *(
                    node(
                        ident,
                        "indicator",
                        series_id=f"s279-{ident}",
                        unit="index",
                        trigger="level",
                        operator="GTE",
                        threshold="10",
                        freshness_seconds=TTL,
                    )
                    for ident in ("a", "b")
                ),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("b", "both"), edge("a", "both"), edge("both", "out")],
        }
    )


def matched_inputs():
    def sample(ident, seq, value):
        stamp = T + timedelta(seconds=seq - 1)
        return Observation(
            series_id=f"s279-{ident}",
            observation_id=f"s279-{ident}{seq}",
            unit="index",
            value=value,
            source_event_at=stamp,
            available_at=stamp,
            quality="fixture",
        )

    a1 = sample("a", 1, "11")
    control = tuple(
        Evaluation(
            event_id=f"s279-e{seq}",
            evaluation_at=T + timedelta(seconds=seq - 1),
            observations=(a, sample("b", seq, "11")),
        )
        for seq, a in enumerate((a1, a1, sample("a", 3, "9")), 1)
    )
    alias = Observation.model_validate({**a1.model_dump(mode="json"), "observation_id": ALIAS})
    tied = (
        control[0],
        control[1].model_copy(update={"observations": (alias, control[1].observations[1])}),
        control[2],
    )
    return tuple(tuple(event.model_dump(mode="json") for event in lane) for lane in (control, tied))


def result_node(truth, reason, refs=(), value=None):
    return NodeResult(
        raw=truth, effective=truth, reason=reason, input_refs=refs, value=value
    ).model_dump(mode="json")


@pytest.mark.integration
@pytest.mark.parametrize("tied", [False, True], ids=["same-original", "equal-time-alias"])
def test_ordinary_equal_time_scalar_alias_is_audited_without_replacing_its_mark(
    sequence_owner, tied
):
    owner, app, mode = sequence_owner
    graph = definition()
    data, approval = graph.model_dump(mode="json"), graph.approval_hash()
    record = {"data": data, "approval_hash": approval}
    definition_path = ROOT + "/workflows/" + graph.workflow_id
    assert sequence_ledger(app, mode) == ([], [], [], [], [], [], (0, 0, 0, 0, 0))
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

    control, alternate = matched_inputs()
    original_a = control[0]["observations"][0]
    assert control[1]["observations"][0] == original_a
    assert control[0] == alternate[0] and control[2] == alternate[2]
    assert alternate[1] == {
        **control[1],
        "observations": [
            {**original_a, "observation_id": ALIAS},
            control[1]["observations"][1],
        ],
    }
    outputs, originals, commits = [], [], []
    audit = set()
    audit_counts = (2, 4, 6) if tied else (2, 3, 5)
    for seq, body in enumerate(alternate if tied else control, 1):
        event = Evaluation.model_validate(body)
        cut = event.evaluation_at
        assert in_regular_session(cut, XNYS_VERSION)
        for source in event.observations:
            assert in_regular_session(source.source_event_at, XNYS_VERSION)
            assert source.source_event_at == source.available_at <= cut
            assert cut - source.source_event_at < timedelta(seconds=TTL)

        reply = owner.post(path + "/evaluate", json=body)
        assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
        result = reply.json()
        state = result["state"]
        a, b = body["observations"]
        assert (a["series_id"], b["series_id"]) == ("s279-a", "s279-b")
        rejected = tied and seq == 2
        outcome = Truth.UNKNOWN if rejected else Truth.FALSE if seq == 3 else Truth.TRUE
        a_proof = () if rejected else (a["observation_id"],)
        b_proof = (b["observation_id"],)
        proof = (*b_proof, *a_proof)
        assert (
            state["run_id"],
            state["evaluation_seq"],
            state["evaluation_at"],
            state["reset_epoch"],
            state["stopped"],
            state["stop_reason"],
        ) == (RUN, seq, body["evaluation_at"], 0, False, None)
        assert not any(
            state.get(k)
            for k in ("pending", "emitted", "refresh_attempted", "children", "action_activations")
        )
        assert result["new_intents"] == result["refresh_requests"] == []
        assert result["source_quality_ok"] is (not rejected)
        assert result["nodes"] == {
            "a": result_node(
                outcome,
                "invalid_input" if rejected else "same_observation" if seq == 2 else "evaluated",
                a_proof,
                None if rejected else a["value"],
            ),
            "b": result_node(Truth.TRUE, "evaluated", b_proof, b["value"]),
            "both": result_node(outcome, "logic", proof),
            "out": result_node(outcome, "condition_result", proof),
        }
        a_mark = original_a if rejected else a
        assert state["watermarks"] == {
            canonical_sha256(["series", raw["series_id"]]): [
                raw["source_event_at"],
                raw["observation_id"],
            ]
            for raw in (a_mark, b)
        }
        # The rejected A does not carry a prior value/condition proof into this evaluation.
        baseline = "9" if tied and seq == 3 else "11"
        memory_a = (
            Memory()
            if rejected
            else Memory(
                last_ref=canonical_sha256(a_proof),
                last_raw=outcome,
                last_value=a["value"],
                baseline=baseline,
                extreme=baseline,
            )
        )
        assert state["memory"] == {
            "a": memory_a.model_dump(mode="json"),
            "b": Memory(
                last_ref=canonical_sha256(b_proof),
                last_raw=Truth.TRUE,
                last_value="11",
                baseline="11",
                extreme="11",
            ).model_dump(mode="json"),
        }
        if not tied and seq == 2:
            assert state["memory"]["a"] == outputs[-1]["state"]["memory"]["a"]

        audit.update(
            (RUN, raw["observation_id"], canonical_sha256(raw)) for raw in body["observations"]
        )
        assert len(audit) == audit_counts[seq - 1]
        if tied and seq >= 2:
            assert (RUN, ALIAS, canonical_sha256(alternate[1]["observations"][0])) in audit

        outputs.append(result)
        originals.append((RUN, event.event_id, seq, canonical_sha256(body), body, result))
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
    for _, _, _, _, request, result in originals:
        replay = owner.post(path + "/evaluate", json=request)
        assert (replay.status_code, replay.headers["cache-control"], replay.json()) == (
            200,
            "no-store",
            result,
        )
    assert owner.get(path + "/detail").content == detail.content
    assert owner.get(path + "/evaluations").content == history.content
    assert sequence_ledger(app, mode) == durable and group_and_clock_ledgers(app, mode) == aux

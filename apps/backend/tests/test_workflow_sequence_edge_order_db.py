"""A pinned Sequence follows the saved incoming edge order, not current wire order."""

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

RUN = "s275-ordinary"
T = datetime(2026, 11, 27, 15, tzinfo=UTC)
FRESHNESS = 10
EXPECTED = {
    "AB": ((1, (0, "a", 1)), (2, (1, "b", 2)), (2, (1, "b", 2))),
    "BA": ((0, None), (1, (0, "b", 2)), (2, (1, "a", 3))),
}


def definitions():
    first = {**edge("a", "sequence"), "edge_id": "z-stage-a"}
    second = {**edge("b", "sequence"), "edge_id": "a-stage-b"}
    terminal = edge("sequence", "out")
    data = {
        "workflow_id": "s275-edge-order",
        "workflow_version": 1,
        "name": "S275 same fixture, ordered incoming Sequence edges",
        "reset_policy": {"calendar_version": XNYS_VERSION},
        "nodes": [
            node(
                ident,
                "indicator",
                series_id=f"s275-series-{ident}",
                unit="index",
                trigger="level",
                operator="GTE",
                threshold="10",
                freshness_seconds=FRESHNESS,
            )
            for ident in ("a", "b")
        ]
        + [node("sequence", "sequence"), node("out", "condition_result")],
        "presentation": {"a": {"x": 551, "y": 150}, "b": {"x": 147, "y": 220}},
    }
    return (
        Graph.model_validate({**data, "edges": [first, terminal, second]}),
        Graph.model_validate({**data, "edges": [second, terminal, first]}),
    )


def ref(ident, seq):
    return f"s275-{ident}-{seq}"


def timeline():
    for seq, (a, b) in enumerate((("11", "9"), ("9", "11"), ("11", "9")), 1):
        source = T + timedelta(seconds=seq - 1)
        available = source + timedelta(milliseconds=50)
        cut = source + timedelta(milliseconds=100)
        assert source < available < cut and cut - source < timedelta(seconds=FRESHNESS)
        assert all(in_regular_session(t, XNYS_VERSION) for t in (source, available, cut))
        yield Evaluation(
            event_id=f"s275-e{seq}",
            evaluation_at=cut,
            # Keep request samples in B,A order in both isolated fixture runs.
            observations=tuple(
                Observation(
                    series_id=f"s275-series-{ident}",
                    observation_id=ref(ident, seq),
                    unit="index",
                    value=value,
                    source_event_at=source,
                    available_at=available,
                    quality="fixture",
                )
                for ident, value in (("b", b), ("a", a))
            ),
        )


@pytest.mark.integration
@pytest.mark.parametrize("order", ["AB", "BA"])
def test_ordinary_sequence_uses_saved_incoming_edge_order(sequence_owner, order):
    owner, app, mode = sequence_owner
    ab, ba = definitions()
    assert ab.model_dump(mode="json", exclude={"edges"}) == ba.model_dump(
        mode="json", exclude={"edges"}
    )
    assert ab.edges == tuple(reversed(ba.edges))
    assert ab.edges[1] == ba.edges[1]
    assert ab.order() == ba.order()
    assert ab.approval_hash() != ba.approval_hash()
    graph = ab if order == "AB" else ba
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
    originals, outputs, commits, audit = [], [], [], []
    for seq, (event, (stage, consumed)) in enumerate(
        zip(timeline(), EXPECTED[order], strict=True), 1
    ):
        raw = event.model_dump(mode="json")
        assert [row["observation_id"] for row in raw["observations"]] == [
            ref("b", seq),
            ref("a", seq),
        ]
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
        assert result["refresh_requests"] == result["new_intents"] == []
        assert result["source_quality_ok"] is True

        current = {row["series_id"].rsplit("-", 1)[1]: row for row in raw["observations"]}
        expected_signals = {}
        for ident, original in current.items():
            side = Truth.TRUE if original["value"] == "11" else Truth.FALSE
            expected_signals[ident] = NodeResult(
                raw=side,
                effective=side,
                reason="evaluated",
                input_refs=(ref(ident, seq),),
                value=original["value"],
            ).model_dump(mode="json")
        outcome = Truth.TRUE if stage == 2 else Truth.FALSE
        # Both healthy current observations are shown, even when one is FALSE.
        projected = tuple(ref(ident, seq) for ident in order.lower())
        assert result["nodes"] == {
            **expected_signals,
            "sequence": NodeResult(
                raw=outcome,
                effective=outcome,
                reason=f"sequence:{stage}/2",
                input_refs=projected,
            ).model_dump(mode="json"),
            "out": NodeResult(
                raw=outcome, effective=outcome, reason="condition_result", input_refs=projected
            ).model_dump(mode="json"),
        }
        stage_key = (
            None if consumed is None else canonical_sha256([consumed[0], [ref(*consumed[1:])]])
        )
        memory = state["memory"]["sequence"]
        assert memory == Memory(stage=stage, last_ref=stage_key).model_dump(mode="json")
        if order == "AB" and seq == 3:
            assert memory == outputs[-1]["state"]["memory"]["sequence"]
            assert (
                result["nodes"]["sequence"]["input_refs"]
                != outputs[-1]["nodes"]["sequence"]["input_refs"]
            )
        assert state["watermarks"] == {
            canonical_sha256(["series", row["series_id"]]): [
                row["source_event_at"],
                row["observation_id"],
            ]
            for row in raw["observations"]
        }
        for row in raw["observations"]:
            audit.append((RUN, row["observation_id"], canonical_sha256(row)))
        assert len({key for _, key, _ in audit}) == 2 * seq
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

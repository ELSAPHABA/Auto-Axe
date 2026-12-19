"""Ordinary evaluation keeps concurrent direct and nested pins to distinct leaf versions."""

from datetime import UTC, datetime, timedelta

import psycopg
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
    EvaluationResult,
    Graph,
    NodeResult,
    Observation,
    RunState,
    Truth,
)

LEAF = "s281-leaf"
WRAPPER = "s281-wrapper"
PARENT = "s281-root"
RUN = "s281-mixed-version-pins"
SERIES = "s281-shared-original"
T = datetime(2026, 11, 27, 15, tzinfo=UTC)


def definitions():
    common = {"workflow_version": 1, "reset_policy": {"calendar_version": XNYS_VERSION}}

    def leaf(version, threshold):
        return Graph.model_validate(
            {
                **common,
                "workflow_id": LEAF,
                "workflow_version": version,
                "name": "S281 reusable leaf",
                "nodes": [
                    node(
                        "signal",
                        "indicator",
                        series_id=SERIES,
                        unit="index",
                        operator="GTE",
                        threshold=threshold,
                        trigger="level",
                        freshness_seconds=15,
                    ),
                    node("out", "condition_result"),
                ],
                "edges": [edge("signal", "out")],
            }
        )

    def call(name, target):
        return node(
            name,
            "workflow_condition",
            workflow_id=target.workflow_id,
            workflow_version=target.workflow_version,
            approval_hash=target.approval_hash(),
        )

    leaf1, leaf2, leaf3 = leaf(1, "10"), leaf(2, "12"), leaf(3, "20")
    wrapper = Graph.model_validate(
        {
            **common,
            "workflow_id": WRAPPER,
            "name": "S281 wrapper with exact leaf v2",
            "nodes": [call("inner", leaf2), node("out", "condition_result")],
            "edges": [edge("inner", "out")],
        }
    )
    parent = Graph.model_validate(
        {
            **common,
            "workflow_id": PARENT,
            "name": "S281 paired paths",
            # The wrapper is encountered first; storage sorts the closure by named identity.
            "nodes": [
                call("via", wrapper),
                call("direct", leaf1),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("direct", "both"), edge("via", "both"), edge("both", "out")],
        }
    )
    return leaf1, leaf2, leaf3, wrapper, parent


def workflow_links(app):
    with psycopg.connect(app) as conn:
        return conn.execute(
            "SELECT workflow_id,workflow_version,child_id,child_version "
            "FROM control.workflow_references "
            "ORDER BY workflow_id,workflow_version,child_id,child_version"
        ).fetchall()


def assert_receipt(response, body):
    assert (response.status_code, response.headers["cache-control"], response.json()) == (
        200,
        "no-store",
        body,
    )


@pytest.mark.integration
def test_ordinary_direct_and_transitive_pins_keep_distinct_leaf_versions(sequence_owner):
    owner, app, mode = sequence_owner
    graphs = definitions()
    works = ROOT + "/workflows/"
    records, versions = {}, []
    for graph in graphs:
        id_, version = graph.workflow_id, graph.workflow_version
        data, approval = graph.model_dump(mode="json"), graph.approval_hash()
        record = {"data": data, "approval_hash": approval}
        assert_receipt(
            owner.put(works + id_, json={"expected_version": version - 1, "definition": data}),
            record,
        )
        records[id_, version] = record
        versions.append((id_, version, approval, data))

    assert_receipt(owner.get(works + LEAF), records[LEAF, 3])
    assert len({records[LEAF, version]["approval_hash"] for version in (1, 2, 3)}) == 3
    expected_links = [(PARENT, 1, LEAF, 1), (PARENT, 1, WRAPPER, 1), (WRAPPER, 1, LEAF, 2)]
    assert workflow_links(app) == expected_links

    parent_record = records[PARENT, 1]
    pin = {
        "graph": parent_record["data"],
        "children": [records[key]["data"] for key in ((LEAF, 1), (LEAF, 2), (WRAPPER, 1))],
        "groups": [],
    }
    digest = canonical_sha256(pin)
    root_run = ROOT + "/dry-runs/" + RUN
    initial = RunState(run_id=RUN).model_dump(mode="json")
    assert_receipt(
        owner.post(
            ROOT + "/dry-runs",
            json={
                "run_id": RUN,
                "workflow_id": PARENT,
                "workflow_version": 1,
                "approval_hash": parent_record["approval_hash"],
            },
        ),
        initial,
    )
    app_rows = (
        [(LEAF, OWNER, 3), (PARENT, OWNER, 1), (WRAPPER, OWNER, 1)],
        sorted(versions),
        [(RUN, OWNER, PARENT, 1, "imported", pin, digest)],
    )
    rows, refs, results, commits = [], [], [], []

    def expected_ledger(state, seq):
        current = (RUN, OWNER, PARENT, 1, digest, pin, state, seq, False)
        return (*app_rows, [current], rows, refs, (0, 0, 0, 0, 0))

    assert sequence_ledger(app, mode) == expected_ledger(initial, 0)

    direct_id = canonical_sha256([RUN, "direct"])
    wrapper_id = canonical_sha256([RUN, "via"])
    inner_id = canonical_sha256([wrapper_id, "inner"])
    watermark = canonical_sha256(["series", SERIES])

    for seq, (value, nested_truth) in enumerate((("11", Truth.FALSE), ("13", Truth.TRUE)), 1):
        at = T + timedelta(seconds=seq - 1)
        assert in_regular_session(at, XNYS_VERSION)
        ref = f"s281-original-{seq}"
        sample = Observation(
            series_id=SERIES,
            observation_id=ref,
            unit="index",
            value=value,
            source_event_at=at,
            available_at=at,
            quality="fixture",
        )
        event = Evaluation(event_id=f"s281-e{seq}", evaluation_at=at, observations=(sample,))
        wire = event.model_dump(mode="json")
        response = owner.post(root_run + "/evaluate", json=wire)
        assert (response.status_code, response.headers["cache-control"]) == (200, "no-store")
        result = response.json()
        actual = EvaluationResult.model_validate(result)
        assert actual.source_quality_ok and not actual.new_intents and not actual.refresh_requests

        shared_proof = (ref,)

        assert actual.nodes == {
            name: NodeResult(raw=truth, effective=truth, reason=reason, input_refs=shared_proof)
            for name, truth, reason in (
                ("direct", Truth.TRUE, "child:condition_result"),
                ("via", nested_truth, "child:condition_result"),
                ("both", nested_truth, "logic"),
                ("out", nested_truth, "condition_result"),
            )
        }
        state = actual.state
        assert set(state.children) == {"direct", "via"}
        direct, via = state.children["direct"], state.children["via"]
        assert set(via.children) == {"inner"}
        inner = via.children["inner"]
        assert not direct.children and not inner.children
        assert not state.memory and not via.memory

        # These are nested checkpoints inside the single root result, not separate runs.
        assert {c.run_id for c in (state, direct, via, inner)} == {
            RUN,
            direct_id,
            wrapper_id,
            inner_id,
        }
        for checkpoint, id_ in (
            (state, RUN),
            (direct, direct_id),
            (via, wrapper_id),
            (inner, inner_id),
        ):
            assert (checkpoint.run_id, checkpoint.evaluation_seq, checkpoint.evaluation_at) == (
                id_,
                seq,
                at,
            )
            assert checkpoint.reset_epoch == 0 and checkpoint.cycle == state.cycle
            assert checkpoint.watermarks == {watermark: (at, ref)}
            assert not any(
                (
                    checkpoint.stopped,
                    checkpoint.stop_reason,
                    checkpoint.pending,
                    checkpoint.emitted,
                    checkpoint.refresh_attempted,
                    checkpoint.action_activations,
                )
            )
        for leaf_state, truth in ((direct, Truth.TRUE), (inner, nested_truth)):
            assert set(leaf_state.memory) == {"signal"}
            signal = leaf_state.memory["signal"]
            assert (signal.last_raw, signal.last_value, signal.last_ref, signal.baseline) == (
                truth,
                value,
                canonical_sha256(shared_proof),
                "11",
            )

        results.append(result)
        rows.append((RUN, event.event_id, seq, canonical_sha256(wire), wire, result))
        refs.append((RUN, ref, canonical_sha256(wire["observations"][0])))
        durable = sequence_ledger(app, mode)
        assert durable == expected_ledger(result["state"], seq)
        aux = group_and_clock_ledgers(app, mode)
        assert aux[:4] == ([], [], [], (0, 0)) and aux[5] == (0, 0, 0)
        assert len(aux[4]) == seq and aux[4][:-1] == commits
        assert aux[4][-1][:3] == rows[-1][:3] and aux[4][-1][3] is not None
        commits = aux[4]
        assert workflow_links(app) == expected_links

    detail = owner.get(root_run + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        parent_record,
        results[-1]["state"],
        results[-1],
    )
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    history = {"data": results, "next_cursor": None}
    assert_receipt(owner.get(root_run + "/evaluations"), history)
    for _, _, _, _, orig, result in rows:
        assert_receipt(owner.post(root_run + "/evaluate", json=orig), result)
    assert_receipt(owner.get(root_run + "/evaluations"), history)
    assert_receipt(owner.get(root_run + "/detail"), view)
    for (id_, version), record in records.items():
        assert_receipt(owner.get(works + id_, params={"version": version}), record)
    assert_receipt(owner.get(works + LEAF), records[LEAF, 3])
    assert workflow_links(app) == expected_links
    assert sequence_ledger(app, mode) == durable
    assert group_and_clock_ledgers(app, mode) == aux

"""An ordinary Loop cannot count the same eligible evidence in two iterations."""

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
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState

T = datetime(2026, 11, 27, 15, tzinfo=UTC)
RUN = "s257-loop-dedup"
SERIES = "s257-fixture-signal"


def definitions():
    common = {"workflow_version": 1, "reset_policy": {"calendar_version": XNYS_VERSION}}
    child = Graph.model_validate(
        {
            **common,
            "workflow_id": "s257-loop-body",
            "name": "S257 eligible high condition",
            "nodes": [
                node(
                    "signal",
                    "indicator",
                    series_id=SERIES,
                    unit="index",
                    operator="GTE",
                    threshold="10",
                    trigger="level",
                    freshness_seconds=20,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "out")],
        }
    )
    parent = Graph.model_validate(
        {
            **common,
            "workflow_id": "s257-loop-parent",
            "name": "S257 two distinct iteration proofs",
            "nodes": [
                node(
                    "loop",
                    "controlled_loop",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                    iterations=2,
                    timeout_seconds=30,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("loop", "out")],
        }
    )
    return child, parent


@pytest.mark.integration
def test_ordinary_loop_requires_distinct_evidence_before_next_iteration(sequence_owner):
    owner, app, dry = sequence_owner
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
    pin = {"graph": versions[1][3], "children": [versions[0][3]], "groups": []}
    pin_hash = canonical_sha256(pin)

    def reference_rows():
        with psycopg.connect(app) as conn:
            return conn.execute(
                "SELECT workflow_id,workflow_version,child_id,child_version "
                "FROM control.workflow_references"
            ).fetchall()

    assert reference_rows() == [(parent.workflow_id, 1, child.workflow_id, 1)]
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
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=RUN).model_dump(mode="json"),
    )

    p, q = (
        Observation(
            series_id=SERIES,
            observation_id=f"s257-proof-{letter}",
            unit="index",
            value="11",
            source_event_at=at,
            available_at=at,
            quality="fixture",
        )
        for letter, at in (("P", T), ("Q", T + timedelta(seconds=2)))
    )
    p_hash, q_hash = (canonical_sha256([o.observation_id]) for o in (p, q))
    mark = canonical_sha256(["series", SERIES])
    invocation = canonical_sha256([RUN, 0, "loop", "s257-e1"])
    second_child_id = canonical_sha256([invocation, 1])
    rows, results, commits = [], [], []
    raw_refs = {}
    for seq, sample in enumerate((p, p, q), 1):
        at = T + timedelta(seconds=seq - 1)
        stamp = sample.source_event_at
        assert stamp is not None and stamp <= sample.available_at <= at
        assert in_regular_session(stamp, XNYS_VERSION) and in_regular_session(at, XNYS_VERSION)
        assert (at - stamp).total_seconds() == (0, 1, 0)[seq - 1]
        body = Evaluation(
            event_id=f"s257-e{seq}", evaluation_at=at, observations=(sample,)
        ).model_dump(mode="json")
        receipt = owner.post(path + "/evaluate", json=body)
        assert (receipt.status_code, receipt.headers["cache-control"]) == (200, "no-store")
        result = receipt.json()
        state = RunState.model_validate(result["state"])
        assert (state.run_id, state.evaluation_seq, state.evaluation_at, state.reset_epoch) == (
            RUN,
            seq,
            at,
            0,
        )
        assert not any(
            (
                state.stopped,
                state.pending,
                state.emitted,
                state.refresh_attempted,
                state.action_activations,
            )
        )
        assert result["new_intents"] == result["refresh_requests"] == []
        assert result["source_quality_ok"] is True
        assert state.watermarks == {mark: (stamp, sample.observation_id)}
        stage = 2 if seq == 3 else 1
        truth = "TRUE" if seq == 3 else "FALSE"
        loop, terminal = (result["nodes"][name] for name in ("loop", "out"))
        assert (loop["raw"], loop["effective"], loop["reason"], loop["hits"]) == (
            "TRUE",
            truth,
            f"loop:{stage}/2",
            stage,
        )
        assert (terminal["raw"], terminal["effective"], terminal["reason"]) == (
            truth,
            truth,
            "condition_result",
        )
        assert loop["input_refs"] == terminal["input_refs"] == [sample.observation_id]
        memory = state.memory["loop"]
        assert (memory.stage, memory.since, memory.loop_invocation, memory.loop_seen_refs) == (
            stage,
            T,
            invocation,
            (p_hash, q_hash) if seq == 3 else (p_hash,),
        )

        if seq == 1:
            assert not state.children
        else:
            assert set(state.children) == {"loop"}
            inner = state.children["loop"]
            assert (inner.run_id, inner.evaluation_seq, inner.evaluation_at, inner.reset_epoch) == (
                second_child_id,
                seq - 1,
                at,
                0,
            )
            assert inner.watermarks == state.watermarks
            assert not any((inner.stopped, inner.pending, inner.emitted, inner.action_activations))
            signal = inner.memory["signal"]
            assert (signal.last_raw, signal.last_value, signal.last_ref) == (
                "TRUE",
                "11",
                q_hash if seq == 3 else p_hash,
            )
            if seq == 2:
                assert body["observations"] == rows[0][4]["observations"]
                assert body["event_id"] != rows[0][1]
                assert result["state"]["memory"]["loop"] == results[0]["state"]["memory"]["loop"]

        results.append(result)
        rows.append((RUN, body["event_id"], seq, canonical_sha256(body), body, result))
        raw_refs[sample.observation_id] = canonical_sha256(body["observations"][0])
        durable = sequence_ledger(app, dry)
        assert durable == (
            [(child.workflow_id, OWNER, 1), (parent.workflow_id, OWNER, 1)],
            versions,
            [(RUN, OWNER, parent.workflow_id, 1, "imported", pin, pin_hash)],
            [(RUN, OWNER, parent.workflow_id, 1, pin_hash, pin, result["state"], seq, False)],
            rows,
            [(RUN, ref, hash_) for ref, hash_ in sorted(raw_refs.items())],
            (0, 0, 0, 0, 0),
        )
        aux = group_and_clock_ledgers(app, dry)
        assert aux[:4] == ([], [], [], (0, 0)) and aux[5] == (0, 0, 0)
        assert len(aux[4]) == seq and aux[4][:-1] == commits
        assert aux[4][-1][:3] == rows[-1][:3] and aux[4][-1][3] is not None
        commits = aux[4]
    assert len(raw_refs) == 2

    for url, record in records.items():
        pinned = owner.get(url, params={"version": 1})
        assert (pinned.status_code, pinned.json()) == (200, record)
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
    assert reference_rows() == [(parent.workflow_id, 1, child.workflow_id, 1)]
    assert sequence_ledger(app, dry) == durable and group_and_clock_ledgers(app, dry) == aux

"""The same live latch can truthfully restart downstream Wait at its actual expiry."""

from datetime import UTC, datetime, timedelta

import pytest
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_member_quorum_db import group_and_clock_ledgers
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.types import utc_string
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, NodeResult, Observation, RunState, Truth

T = datetime(2026, 11, 27, 15, tzinfo=UTC)
D = T + timedelta(seconds=10)
NEXT_D = D + timedelta(seconds=10)
SERIES = "s267-fixture-level"
RUN = "s267-relative-relatch"


def definition():
    return Graph.model_validate(
        {
            "workflow_id": "s267-relative-latch-wait",
            "workflow_version": 1,
            "name": "S267 relative latch expiry and continuous wait",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "signal",
                    "indicator",
                    series_id=SERIES,
                    unit="index",
                    operator="GTE",
                    threshold="10",
                    trigger="level",
                    freshness_seconds=30,
                ),
                node("hold", "latch", hits=1, expires_seconds=10),
                node("wait", "wait", seconds=8),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "hold"), edge("hold", "wait"), edge("wait", "out")],
        }
    )


def observation(label, stamp, value):
    return Observation(
        series_id=SERIES,
        observation_id=f"s267-{label}",
        unit="index",
        value=value,
        source_event_at=stamp,
        available_at=stamp,
        quality="fixture",
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "at_cutoff",
    [pytest.param(False, id="one-ms-before"), pytest.param(True, id="exact-relative-cutoff")],
)
def test_ordinary_relatch_restarts_continuous_wait_only_at_expiry(sequence_owner, at_cutoff):
    owner, app, mode = sequence_owner
    graph = definition()
    definition_body = graph.model_dump(mode="json")
    approval = graph.approval_hash()
    record = {"data": definition_body, "approval_hash": approval}
    workflow_path = ROOT + "/workflows/" + graph.workflow_id
    save = owner.put(workflow_path, json={"expected_version": 0, "definition": definition_body})
    assert (save.status_code, save.json()) == (200, record)
    pin = {"graph": definition_body, "children": [], "groups": []}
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

    low_at = T + timedelta(seconds=1)
    high_at = D - timedelta(milliseconds=2)
    h1 = observation("h1", T, "11")
    low = observation("low", low_at, "9")
    h2 = observation("h2", high_at, "11")
    # Separate databases get identical originals, IDs and cuts except the third cut.
    third = D if at_cutoff else D - timedelta(milliseconds=1)
    steps = (
        (T, h1, Truth.TRUE, True, False, D, T),
        (low_at, low, Truth.FALSE, True, False, D, T),
        (
            third,
            h2,
            Truth.TRUE,
            True,
            not at_cutoff,
            NEXT_D if at_cutoff else D,
            D if at_cutoff else T,
        ),
        (
            D + timedelta(milliseconds=7999),
            h2,
            Truth.TRUE,
            at_cutoff,
            False,
            NEXT_D if at_cutoff else None,
            D if at_cutoff else None,
        ),
        (
            D + timedelta(seconds=8),
            h2,
            Truth.TRUE,
            at_cutoff,
            at_cutoff,
            NEXT_D if at_cutoff else None,
            D if at_cutoff else None,
        ),
    )
    assert third - high_at == timedelta(milliseconds=2 if at_cutoff else 1)

    rows, results, commits = [], [], []
    audit = {}
    for seq, (cut, sample, raw_truth, held, ready, expires, since) in enumerate(steps, 1):
        stamp = sample.source_event_at
        assert stamp is not None and in_regular_session(stamp, XNYS_VERSION)
        assert in_regular_session(cut, XNYS_VERSION)
        assert sample.available_at == stamp and timedelta() <= cut - stamp < timedelta(seconds=30)
        event = Evaluation(
            event_id=f"s267-e{seq}",
            evaluation_at=cut,
            observations=(sample,),
        )
        body = event.model_dump(mode="json")
        reply = owner.post(path + "/evaluate", json=body)
        assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
        result = reply.json()
        state = result["state"]
        assert (
            state["run_id"],
            state["evaluation_seq"],
            state["evaluation_at"],
            state["reset_epoch"],
            state["stopped"],
        ) == (RUN, seq, body["evaluation_at"], 0, False)
        assert not any(
            state.get(key)
            for key in ("children", "pending", "emitted", "refresh_attempted", "action_activations")
        )
        assert result["source_quality_ok"] is True
        assert result["new_intents"] == result["refresh_requests"] == []

        latch_truth = Truth.TRUE if held else Truth.FALSE
        wait_truth = Truth.TRUE if ready else Truth.FALSE
        current = (sample.observation_id,)
        assert result["nodes"] == {
            "signal": NodeResult(
                raw=raw_truth,
                effective=raw_truth,
                reason="same_observation" if seq >= 4 else "evaluated",
                input_refs=current,
                value=sample.value,
            ).model_dump(mode="json"),
            "hold": NodeResult(
                raw=raw_truth,
                effective=latch_truth,
                reason="latched",
                input_refs=current,
                hits=int(held),
            ).model_dump(mode="json"),
            "wait": NodeResult(
                raw=latch_truth,
                effective=wait_truth,
                reason="wait",
                input_refs=current,
            ).model_dump(mode="json"),
            "out": NodeResult(
                raw=wait_truth,
                effective=wait_truth,
                reason="condition_result",
                input_refs=current,
            ).model_dump(mode="json"),
        }
        memory = state["memory"]
        assert set(memory) == {"signal", "hold", "wait"}
        assert (memory["signal"]["last_ref"], memory["signal"]["last_value"]) == (
            canonical_sha256(current),
            sample.value,
        )
        if seq >= 4:
            assert memory["signal"] == results[2]["state"]["memory"]["signal"]
        # The current node proof can be the rearming low even while H1 is the last consumed high.
        latch_memory = memory["hold"]
        assert (
            latch_memory["hits"],
            latch_memory["armed"],
            latch_memory["expires"],
            latch_memory["last_ref"],
        ) == (
            int(held),
            seq == 2,
            utc_string(expires) if expires else None,
            canonical_sha256([h1.observation_id if seq <= 2 else h2.observation_id]),
        )
        assert (memory["wait"]["since"], memory["wait"]["last_raw"]) == (
            utc_string(since) if since else None,
            latch_truth,
        )
        assert state["watermarks"] == {
            canonical_sha256(["series", SERIES]): [utc_string(stamp), sample.observation_id]
        }

        results.append(result)
        rows.append((RUN, event.event_id, seq, canonical_sha256(body), body, result))
        audit[sample.observation_id] = canonical_sha256(body["observations"][0])
        assert len(audit) == min(seq, 3)
        durable = sequence_ledger(app, mode)
        assert durable == (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, approval, definition_body)],
            [(RUN, OWNER, graph.workflow_id, 1, "imported", pin, digest)],
            [(RUN, OWNER, graph.workflow_id, 1, digest, pin, state, seq, False)],
            rows,
            [(RUN, ref, hash_) for ref, hash_ in sorted(audit.items())],
            (0, 0, 0, 0, 0),
        )
        aux = group_and_clock_ledgers(app, mode)
        assert aux[:4] == ([], [], [], (0, 0)) and aux[5] == (0, 0, 0)
        assert aux[4][:-1] == commits and len(aux[4]) == seq
        assert aux[4][-1][:3] == rows[-1][:3] and aux[4][-1][3] is not None
        commits = aux[4]

    pinned = owner.get(workflow_path, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, record)
    detail = owner.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        record,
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
    for _, _, _, _, input_body, result in rows:
        replay = owner.post(path + "/evaluate", json=input_body)
        assert (replay.status_code, replay.headers["cache-control"], replay.json()) == (
            200,
            "no-store",
            result,
        )
    assert owner.get(path + "/detail").content == detail.content
    assert owner.get(path + "/evaluations").content == history.content
    assert sequence_ledger(app, mode) == durable and group_and_clock_ledgers(app, mode) == aux

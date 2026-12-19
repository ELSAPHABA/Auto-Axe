"""Ordinary isolated Inbox Refresh cannot rearm without a verified FALSE Stop."""

from datetime import datetime, timedelta

import psycopg
import pytest
from test_workflow_activations import activation_graph
from test_workflow_core import NOW, event
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner
from test_workflow_stop_refresh_race_db import mode_rows, source_refs

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import in_regular_session
from autoaxe.domain.workflow_core import RunState, fresh
from autoaxe.entrypoints.workflow_inbox_cli import run_once

RUN = "s243-canceled-refresh"
PATH = ROOT + "/dry-runs/" + RUN


def fixture_frames(calendar):
    for offset, signal in enumerate(("11", "11", "0", "0", "11")):
        body = event(offset, signal=signal)
        assert body.evaluation_at == NOW + timedelta(seconds=offset)
        assert in_regular_session(body.evaluation_at, calendar)
        if offset in (1, 2):
            body = body.model_copy(
                update={
                    "observations": tuple(o for o in body.observations if o.series_id != "halt")
                }
            )
        assert {o.series_id: o.value for o in body.observations} == {
            "signal": signal,
            "price": "100",
            **({"halt": "0"} if offset not in (1, 2) else {}),
        }
        assert all(
            o.source_event_at == o.available_at == body.evaluation_at
            and fresh(o, body.evaluation_at, o.unit, 10)
            for o in body.observations
        )
        yield body.model_dump(mode="json")


def scoped_rows(dry):
    with psycopg.connect(dry) as conn:
        rows = mode_rows(conn, RUN)
        rows["inbox"] = [
            r[0]
            for r in conn.execute(
                "SELECT to_jsonb(r) FROM workflow.event_inbox AS r "
                "WHERE run_id=%s ORDER BY ordinal",
                (RUN,),
            ).fetchall()
        ]
    return rows


def assert_no_effects(rows, seq):
    assert rows["intents"] == rows["stop_audit"] == []
    # The fixture's actual Inbox is the only listed auxiliary relation with records.
    assert rows["other_effects"] == (seq, 0, 0, 0)


def expected_activation(graph, raw):
    activation = canonical_sha256([RUN, graph.approval_hash(), 0, "intent", raw["event_id"]])
    trigger_ref = next(
        o["observation_id"] for o in raw["observations"] if o["series_id"] == "signal"
    )
    return {
        "activation_id": activation,
        "armed": False,
        "trigger_refs_hash": canonical_sha256([trigger_ref]),
    }


def check_request(graph, raw, result, activation):
    [request] = result["refresh_requests"]
    aid = activation["activation_id"]
    generation = canonical_sha256([RUN, aid, 0, raw["event_id"], "intent"])
    at = datetime.fromisoformat(raw["evaluation_at"])
    assert request == {
        "generation": generation,
        "node_id": "intent",
        "created_at": raw["evaluation_at"],
        "deadline_at": request["deadline_at"],
        "dependencies": ["halt", "price", "signal"],
        "activation_id": aid,
        "action_ordinal": 0,
    }
    assert datetime.fromisoformat(request["deadline_at"]) == at + timedelta(
        seconds=graph.risk.refresh_timeout_seconds
    )
    return request


@pytest.mark.integration
def test_ordinary_inbox_refresh_rearms_only_after_false_with_clear_independent_stop(sequence_owner):
    owner, app, dry = sequence_owner
    graph = activation_graph().model_copy(
        update={"workflow_id": "s243-refresh-rearm", "name": "S243 fixture Stop rearm"}
    )
    wire = graph.model_dump(mode="json")
    pin = {"data": wire, "approval_hash": graph.approval_hash()}
    definition_path = ROOT + "/workflows/" + graph.workflow_id
    registered = owner.put(definition_path, json={"expected_version": 0, "definition": wire})
    assert (registered.status_code, registered.json()) == (200, pin)
    initial = RunState(run_id=RUN)
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": pin["approval_hash"],
        },
    )
    assert (started.status_code, started.json()) == (200, initial.model_dump(mode="json"))
    payload = {"graph": wire, "groups": [], "children": []}
    digest = canonical_sha256(payload)
    original_app = (
        [(graph.workflow_id, OWNER, 1)],
        [(graph.workflow_id, 1, pin["approval_hash"], wire)],
        [(RUN, OWNER, graph.workflow_id, 1, "imported", payload, digest)],
    )
    assert sequence_ledger(app, dry)[:3] == original_app

    scope = scoped_rows(dry)
    assert_no_effects(scope, 0)
    assert not scope["inbox"] and not scope["evaluations"] and not scope["generations"]
    original_snapshot = []
    generation_rows = []
    requests, receipts, results, inputs = [], [], [], []
    marks = {}
    first_request = None
    for seq, raw in enumerate(fixture_frames(graph.reset_policy.calendar_version), 1):
        if seq == 2:
            assert first_request is not None
            endpoint = PATH + "/inbox-refresh/" + first_request["generation"]
            body = {"status": "completed", "event": raw}
            signed_input = {
                **raw,
                "refresh": {"generation": first_request["generation"], "status": "completed"},
            }
            assert datetime.fromisoformat(raw["evaluation_at"]) < datetime.fromisoformat(
                first_request["deadline_at"]
            )
        else:
            endpoint = PATH + "/inbox"
            body = raw
            signed_input = raw
        requests.append((endpoint, body))
        inputs.append(signed_input)
        input_hash = canonical_sha256(signed_input)
        queued = owner.post(endpoint, json=body)
        assert queued.status_code == 200, queued.json()
        queued_receipt = queued.json()
        assert (
            queued_receipt["status"],
            queued_receipt["ordinal"],
            queued_receipt["event_id"],
            queued_receipt["evaluation_at"],
            queued_receipt["evaluation_seq"],
        ) == ("queued", seq, raw["event_id"], raw["evaluation_at"], None)
        staged = scoped_rows(dry)
        assert {k for k in scope if staged[k] != scope[k]} == (
            {"inbox", "other_effects", "snapshots"} if seq == 2 else {"inbox", "other_effects"}
        )
        assert_no_effects(staged, seq)
        assert len(staged["inbox"]) == seq and staged["inbox"][:-1] == scope["inbox"]
        job = staged["inbox"][-1]
        assert (job["input"], job["input_hash"], job["status"], job["evaluation_seq"]) == (
            signed_input,
            input_hash,
            "queued",
            None,
        )
        if seq == 2:
            [snapshot] = staged["snapshots"]
            assert snapshot[:4] == (
                first_request["generation"],
                raw["event_id"],
                input_hash,
                signed_input,
            )
            assert snapshot[4] is not None
            original_snapshot = staged["snapshots"]
        assert staged["snapshots"] == original_snapshot

        assert run_once(app, dry, "s243-ordinary-inbox") == "committed"
        observed = owner.get(PATH + "/inbox/" + raw["event_id"])
        assert observed.status_code == 200, observed.json()
        receipt = observed.json()
        assert receipt == {
            **queued_receipt,
            "status": "committed",
            "evaluation_seq": seq,
            "finished_at": receipt["finished_at"],
        }
        assert receipt["finished_at"] is not None and receipt["reason"] is None
        receipts.append(receipt)
        after = scoped_rows(dry)
        assert_no_effects(after, seq)
        assert after["snapshots"] == original_snapshot
        assert len(after["inbox"]) == len(after["evaluations"]) == seq
        assert after["inbox"][:-1] == scope["inbox"]
        assert after["evaluations"][:-1] == scope["evaluations"]
        done = after["inbox"][-1]
        assert {
            k: done[k] for k in ("input", "input_hash", "event_id", "evaluation_at", "queued_at")
        } == {k: job[k] for k in ("input", "input_hash", "event_id", "evaluation_at", "queued_at")}
        assert (
            done["status"],
            done["evaluation_seq"],
            done["fence"],
            done["lease_owner"],
            done["lease_until"],
        ) == (
            "committed",
            seq,
            job["fence"] + 2,
            None,
            None,
        )
        eval_id, ordinal, canonical, stored, result, committed_at = after["evaluations"][-1]
        assert (eval_id, ordinal, canonical, stored) == (
            raw["event_id"],
            seq,
            input_hash,
            signed_input,
        )
        assert committed_at is not None
        results.append(result)
        state, nodes = result["state"], result["nodes"]
        assert after["run"] == [(state, seq, False)]
        assert (
            state["run_id"],
            state["evaluation_seq"],
            state["evaluation_at"],
            state["reset_epoch"],
        ) == (
            RUN,
            seq,
            raw["evaluation_at"],
            0,
        )
        assert not state["stopped"] and state["stop_reason"] is None and state["emitted"] == []
        assert result["new_intents"] == []
        seen = {o["series_id"]: o for o in raw["observations"]}
        marks.update(
            {
                canonical_sha256(["series", name]): [o["source_event_at"], o["observation_id"]]
                for name, o in seen.items()
            }
        )
        assert state["watermarks"] == marks and after["references"] == source_refs(*inputs)
        stop_clear = "halt" in seen
        stop_truth = "FALSE" if stop_clear else "UNKNOWN"
        assert nodes["stop"]["raw"] == nodes["stop"]["effective"] == stop_truth
        stop_input = nodes["stop-c"]
        assert (stop_input["raw"], stop_input["effective"], stop_input["reason"]) == (
            stop_truth,
            stop_truth,
            "evaluated" if stop_clear else "invalid_input",
        )
        assert nodes["stop-c"]["input_refs"] == (
            [seen["halt"]["observation_id"]] if stop_clear else []
        )
        assert result["source_quality_ok"] is stop_clear
        assert (
            nodes["c"]["raw"] == nodes["c"]["effective"] == ("FALSE" if seq in (3, 4) else "TRUE")
        )
        assert (
            nodes["c"]["input_refs"]
            == nodes["intent"]["input_refs"]
            == [seen["signal"]["observation_id"]]
        )
        action = nodes["intent"]
        expected = (
            ("UNKNOWN", "refresh_requested"),
            ("UNKNOWN", "stop_gate"),
            ("UNKNOWN", "stop_gate"),
            ("FALSE", "intent"),
            ("UNKNOWN", "refresh_requested"),
        )
        assert (action["effective"], action["reason"]) == expected[seq - 1]

        if seq == 1:
            first_activation = expected_activation(graph, raw)
            first_request = check_request(graph, raw, result, first_activation)
            generation_rows = [
                (first_request["generation"], "intent", first_request, 1, "pending", None, None)
            ]
        if seq == 2:
            generation_rows = [(*generation_rows[0][:4], "canceled", 2, "stop_gate")]
        if seq == 5:
            second_activation = expected_activation(graph, raw)
            second_request = check_request(graph, raw, result, second_activation)
            assert second_activation["activation_id"] != first_activation["activation_id"]
            assert second_request["generation"] != first_request["generation"]
            generation_rows.append(
                (second_request["generation"], "intent", second_request, 5, "pending", None, None)
            )
        assert after["generations"] == sorted(generation_rows)
        current_request = {1: first_request}.get(seq)
        if seq == 5:
            current_request = second_request
        assert state["pending"] == ({"intent": current_request} if current_request else {})
        assert result["refresh_requests"] == ([current_request] if current_request else [])
        assert state["refresh_attempted"] == ([] if seq == 4 else ["intent"])
        expected_activation_state = (
            second_activation if seq == 5 else {**first_activation, "armed": seq == 4}
        )
        assert state["action_activations"] == {"intent": expected_activation_state}
        scope = after

    assert len(scope["references"]) == 13
    assert len(scope["snapshots"]) == 1 and len(scope["generations"]) == 2
    assert sequence_ledger(app, dry)[:3] == original_app
    pinned = owner.get(definition_path, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, pin)
    detail = owner.get(PATH + "/detail")
    assert detail.status_code == 200 and detail.headers["cache-control"] == "no-store"
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        pin,
        results[-1]["state"],
        results[-1],
    )
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    history = owner.get(PATH + "/evaluations")
    assert (history.status_code, history.json()) == (200, {"data": results, "next_cursor": None})
    page = owner.get(PATH + "/inbox")
    assert (page.status_code, page.json()) == (200, {"data": receipts, "next_cursor": None})

    # Replays read existing receipts; do not submit an ACK for G2.
    for (endpoint, body), receipt in zip(requests, receipts, strict=True):
        retry = owner.post(endpoint, json=body)
        assert (retry.status_code, retry.json()) == (200, receipt)
    assert owner.get(PATH + "/detail").json() == view
    assert owner.get(PATH + "/evaluations").json() == history.json()
    assert owner.get(PATH + "/inbox").json() == page.json()
    assert scoped_rows(dry) == scope and sequence_ledger(app, dry)[:3] == original_app

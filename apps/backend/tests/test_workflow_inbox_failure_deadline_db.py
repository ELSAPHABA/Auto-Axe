"""An ordinary failed Inbox ACK expires at, but not before, its logical deadline."""

from datetime import datetime, timedelta

import psycopg
import pytest
from test_workflow_activations import activation_graph
from test_workflow_core import NOW
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner
from test_workflow_stop_refresh_race_db import mode_rows, source_refs

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import in_regular_session
from autoaxe.domain.workflow_core import Evaluation, IndicatorNode, Observation, RunState, fresh
from autoaxe.entrypoints.workflow_inbox_cli import run_once

RUN = "s251-refresh-boundary"
PATH = ROOT + "/dry-runs/" + RUN


def fixture_input(graph, seq, cut, source):
    ages = {
        n.config.series_id: n.config.freshness_seconds
        for n in graph.nodes
        if isinstance(n, IndicatorNode)
    }
    ages["price"] = graph.risk.price_freshness_seconds
    samples = tuple(
        Observation(
            series_id=k,
            observation_id=f"s251-{k}-{seq}",
            unit=unit,
            value=value,
            source_event_at=source,
            available_at=source,
            quality="fixture",
        )
        for k, unit, value in (
            ("signal", "index", "11"),
            ("halt", "index", "0"),
            ("price", "USD", "100"),
        )
    )
    assert source <= cut
    assert all(in_regular_session(t, graph.reset_policy.calendar_version) for t in (source, cut))
    assert all(fresh(s, cut, s.unit, ages[s.series_id]) for s in samples)
    return Evaluation(event_id=f"s251-e{seq}", evaluation_at=cut, observations=samples).model_dump(
        mode="json"
    )


def scoped(dry):
    with psycopg.connect(dry) as conn:
        rows = mode_rows(conn, RUN)
        rows["inbox"] = [
            row[0]
            for row in conn.execute(
                "SELECT to_jsonb(r) FROM workflow.event_inbox AS r "
                "WHERE run_id=%s ORDER BY ordinal",
                (RUN,),
            ).fetchall()
        ]
        return rows


def no_effects(rows, count):
    assert rows["intents"] == rows["stop_audit"] == []
    # No scheduled Clock, collector, worker-pool pulse, or Market capture.
    assert rows["other_effects"] == (count, 0, 0, 0)


def enqueue_commit(owner, app, dry, prior, raw, seq, generation=None):
    if generation is None:
        endpoint, body, signed = PATH + "/inbox", raw, raw
    else:
        endpoint = PATH + "/inbox-refresh/" + generation
        body = {"status": "failed", "event": raw}
        signed = {**raw, "refresh": {"generation": generation, "status": "failed"}}
    key = canonical_sha256(signed)
    response = owner.post(endpoint, json=body)
    assert (response.status_code, response.headers["cache-control"]) == (200, "no-store")
    queued = response.json()
    assert (queued["event_id"], queued["ordinal"], queued["status"], queued["evaluation_at"]) == (
        raw["event_id"],
        seq,
        "queued",
        raw["evaluation_at"],
    )
    assert queued["evaluation_seq"] is queued["finished_at"] is queued["reason"] is None

    staged = scoped(dry)
    no_effects(staged, seq)
    changed = {"inbox", "other_effects"}
    if generation is not None:
        changed.add("snapshots")
    assert {k for k in prior if prior[k] != staged[k]} == changed
    assert len(staged["inbox"]) == seq and staged["inbox"][:-1] == prior["inbox"]
    job = staged["inbox"][-1]
    assert (job["input_hash"], job["input"], job["status"], job["evaluation_seq"]) == (
        key,
        signed,
        "queued",
        None,
    )
    if generation is not None:
        [snapshot] = staged["snapshots"]
        assert snapshot[:4] == (generation, raw["event_id"], key, signed)
        assert snapshot[4] is not None

    assert run_once(app, dry, "s251-ordinary-inbox") == "committed"
    read = owner.get(PATH + "/inbox/" + raw["event_id"])
    assert (read.status_code, read.headers["cache-control"]) == (200, "no-store")
    receipt = read.json()
    assert receipt == {
        **queued,
        "status": "committed",
        "evaluation_seq": seq,
        "finished_at": receipt["finished_at"],
    }
    assert receipt["reason"] is None and receipt["finished_at"] is not None
    after = scoped(dry)
    no_effects(after, seq)
    assert len(after["inbox"]) == len(after["evaluations"]) == seq
    assert (
        after["inbox"][:-1] == prior["inbox"] and after["evaluations"][:-1] == prior["evaluations"]
    )
    assert after["snapshots"] == staged["snapshots"]
    done = after["inbox"][-1]
    for field in ("input", "input_hash", "ordinal", "event_id", "evaluation_at", "queued_at"):
        assert done[field] == job[field]
    assert (
        done["status"],
        done["evaluation_seq"],
        done["fence"],
        done["lease_owner"],
        done["lease_until"],
    ) == ("committed", seq, job["fence"] + 2, None, None)
    event_id, ordinal, digest, stored, evaluated, committed_at = after["evaluations"][-1]
    assert (event_id, ordinal, digest, stored) == (raw["event_id"], seq, key, signed)
    assert committed_at is not None
    return after, evaluated, receipt, signed, (endpoint, body)


def assert_projection(rows, result, raw, seq, reason):
    state, nodes = result["state"], result["nodes"]
    assert rows["run"] == [(state, seq, False)]
    assert (
        state["run_id"],
        state["evaluation_seq"],
        state["evaluation_at"],
        state["reset_epoch"],
    ) == (RUN, seq, raw["evaluation_at"], 0)
    assert not state["stopped"] and state["stop_reason"] is None and state["emitted"] == []
    assert result["new_intents"] == []
    assert result["source_quality_ok"] is True
    samples = {o["series_id"]: o for o in raw["observations"]}
    signal, halt = samples["signal"]["observation_id"], samples["halt"]["observation_id"]
    for node, truth, ref in (
        ("c", "TRUE", signal),
        ("stop-c", "FALSE", halt),
        ("stop", "FALSE", halt),
        ("intent", "UNKNOWN", signal),
    ):
        projection = nodes[node]
        assert (projection["raw"], projection["effective"], projection["input_refs"]) == (
            truth,
            truth,
            [ref],
        )
    assert nodes["intent"]["reason"] == reason
    assert state["watermarks"] == {
        canonical_sha256(["series", k]): [s["source_event_at"], s["observation_id"]]
        for k, s in samples.items()
    }
    assert state["refresh_attempted"] == ["intent"]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("offset_ms", "disposition"),
    [(-1, "failed"), (0, "expired")],
    ids=["failed-one-ms-before-deadline", "expired-at-deadline"],
)
def test_ordinary_inbox_failed_ack_yields_to_exact_deadline(sequence_owner, offset_ms, disposition):
    owner, app, dry = sequence_owner
    # Each arm uses a fresh database, so logical run and generation IDs can match.
    graph = activation_graph().model_copy(
        update={"workflow_id": "s251-deadline", "name": "S251 failure before vs at deadline"}
    )
    wire = graph.model_dump(mode="json")
    pin = {"data": wire, "approval_hash": graph.approval_hash()}
    definition_path = ROOT + "/workflows/" + graph.workflow_id
    saved = owner.put(definition_path, json={"expected_version": 0, "definition": wire})
    assert (saved.status_code, saved.json()) == (200, pin)
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": pin["approval_hash"],
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=RUN).model_dump(mode="json"),
    )
    original_app = sequence_ledger(app, dry)[:3]
    pinned = {"graph": wire, "groups": [], "children": []}
    assert original_app == (
        [(graph.workflow_id, OWNER, 1)],
        [(graph.workflow_id, 1, pin["approval_hash"], wire)],
        [(RUN, OWNER, graph.workflow_id, 1, "imported", pinned, canonical_sha256(pinned))],
    )

    initial = scoped(dry)
    no_effects(initial, 0)
    assert (
        initial["generations"]
        == initial["snapshots"]
        == initial["evaluations"]
        == initial["inbox"]
        == []
    )
    raw_first = fixture_input(graph, 1, NOW, NOW)
    first, opening, opened, first_input, first_post = enqueue_commit(
        owner, app, dry, initial, raw_first, 1
    )
    assert_projection(first, opening, raw_first, 1, "refresh_requested")
    [request] = opening["refresh_requests"]
    activation_id = canonical_sha256(
        [RUN, pin["approval_hash"], 0, "intent", raw_first["event_id"]]
    )
    generation = canonical_sha256([RUN, activation_id, 0, raw_first["event_id"], "intent"])
    activation = {
        "intent": {
            "activation_id": activation_id,
            "armed": False,
            "trigger_refs_hash": canonical_sha256(["s251-signal-1"]),
        }
    }
    assert request == {
        "generation": generation,
        "node_id": "intent",
        "created_at": raw_first["evaluation_at"],
        "deadline_at": request["deadline_at"],
        "dependencies": ["halt", "price", "signal"],
        "activation_id": activation_id,
        "action_ordinal": 0,
    }
    deadline = datetime.fromisoformat(request["deadline_at"])
    assert graph.risk.refresh_timeout_seconds == 10 and deadline == NOW + timedelta(seconds=10)
    assert opening["state"]["action_activations"] == activation
    assert opening["state"]["pending"] == {"intent": request}
    assert first["references"] == source_refs(first_input)
    assert first["generations"] == [(generation, "intent", request, 1, "pending", None, None)]
    assert first["snapshots"] == []

    # Same immutable failure-ACK sources in both arms; only the evaluation cut moves.
    at = deadline + timedelta(milliseconds=offset_ms)
    raw_ack = fixture_input(graph, 2, at, deadline - timedelta(seconds=1))
    terminal, finished, ack, ack_input, ack_post = enqueue_commit(
        owner, app, dry, first, raw_ack, 2, generation
    )
    reason = "refresh_failed_or_expired"
    assert_projection(terminal, finished, raw_ack, 2, reason)
    generations = [(generation, "intent", request, 1, disposition, 2, reason)]
    assert terminal["generations"] == generations
    assert finished["state"]["pending"] == {} and finished["refresh_requests"] == []
    assert finished["state"]["action_activations"] == activation
    assert terminal["references"] == source_refs(first_input, ack_input)

    # A new eligible TRUE after termination is not a verified FALSE rearm.
    tail_at = deadline + timedelta(seconds=1)
    raw_tail = fixture_input(graph, 3, tail_at, tail_at)
    durable, tail, tail_receipt, tail_input, tail_post = enqueue_commit(
        owner, app, dry, terminal, raw_tail, 3
    )
    assert_projection(durable, tail, raw_tail, 3, "refresh_rearm_required")
    assert tail["state"]["action_activations"] == activation
    assert tail["state"]["pending"] == {} and tail["refresh_requests"] == []
    assert durable["generations"] == generations and durable["snapshots"] == terminal["snapshots"]
    assert durable["references"] == source_refs(first_input, ack_input, tail_input)
    assert len(durable["references"]) == 9

    history = {"data": [opening, finished, tail], "next_cursor": None}
    receipts = {"data": [opened, ack, tail_receipt], "next_cursor": None}
    for suffix, expected in (("/evaluations", history), ("/inbox", receipts)):
        read = owner.get(PATH + suffix)
        assert (read.status_code, read.json()) == (200, expected)
    detail = owner.get(PATH + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (pin, tail["state"], tail)
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    for (endpoint, body), receipt in zip(
        (first_post, ack_post, tail_post), receipts["data"], strict=True
    ):
        replay = owner.post(endpoint, json=body)
        assert (replay.status_code, replay.headers["cache-control"], replay.json()) == (
            200,
            "no-store",
            receipt,
        )
    assert owner.get(PATH + "/detail").json() == view
    assert owner.get(PATH + "/evaluations").json() == history
    assert owner.get(PATH + "/inbox").json() == receipts
    assert scoped(dry) == durable and sequence_ledger(app, dry)[:3] == original_app

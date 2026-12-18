"""Actual PG17 durable queue, committed refresh input, FIFO and crash fencing."""

import os
import secrets
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from queue import Queue

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.errors import InsufficientPrivilege
from test_workflow_activations import activation_graph
from test_workflow_core import NOW, child_graph, edge, event, graph_data, node
from test_workflow_db import IMAGE, ISSUER, ORIGIN, OTHER, OWNER, ROOT, SCOPES
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.workflow_inbox_cli import run_once
from autoaxe.infrastructure import workflow_inbox as inbox
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.sessions import create_session


def assert_absolute_expiry_completion(owner, app, dry):
    cutoff = NOW + timedelta(seconds=10)
    raw = graph_data()
    raw["workflow_id"] = "inbox-absolute-latch"
    raw["risk"]["refresh_timeout_seconds"] = 60
    raw["nodes"].append(node("absolute", "latch", hits=1, expires_at=cutoff.isoformat()))
    raw["edges"] = [edge("c", "absolute"), edge("absolute", "intent"), edge("stop-c", "stop")]
    graph = Graph.model_validate(raw)
    saved = owner.put(
        ROOT + "/workflows/" + graph.workflow_id,
        json={"expected_version": 0, "definition": graph.model_dump(mode="json")},
    )
    assert saved.status_code == 200

    def durable(run_id):
        tables = (
            "runs",
            "event_inbox",
            "refresh_generations",
            "refresh_snapshots",
            "evaluations",
            "intents",
        )
        with psycopg.connect(dry) as fresh:
            state = {
                table: [
                    row[0]
                    for row in fresh.execute(
                        sql.SQL(
                            "SELECT to_jsonb(rec) FROM {} rec WHERE run_id=%s "
                            "ORDER BY to_jsonb(rec)"
                        ).format(sql.Identifier("workflow", table)),
                        (run_id,),
                    ).fetchall()
                ]
                for table in tables
            }
            assert (
                fresh.execute(
                    "SELECT 1 FROM workflow.clock_schedules WHERE run_id=%s", (run_id,)
                ).fetchone()
                is None
            )  # Fixture event time only, never the worker's clock.
        return state

    for boundary, second, emitted in (("before", 9, 1), ("at", 10, 0), ("after", 11, 0)):
        run_id = "inbox-absolute-" + boundary
        url = ROOT + "/dry-runs/" + run_id
        started = owner.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "approval_hash": graph.approval_hash(),
            },
        )
        assert started.status_code == 200
        first = event(0).model_dump(mode="json")
        seed = owner.post(url + "/inbox", json=first)
        assert seed.status_code == 200 and seed.json()["ordinal"] == 1
        assert run_once(app, dry, "absolute-seed") == "committed"
        pending = owner.get(url).json()
        assert pending["evaluation_seq"] == 1 and not pending["emitted"]
        assert datetime.fromisoformat(pending["memory"]["absolute"]["expires"]) == cutoff
        generation = pending["pending"]["intent"]
        generation_id = generation["generation"]
        evaluation = event(second)
        assert evaluation.evaluation_at == cutoff + timedelta(seconds=second - 10)
        assert datetime.fromisoformat(generation["deadline_at"]) == NOW + timedelta(seconds=60)
        assert evaluation.evaluation_at < datetime.fromisoformat(generation["deadline_at"])

        before_enqueue = durable(run_id)
        body = {"status": "completed", "event": evaluation.model_dump(mode="json")}
        refresh = url + "/inbox-refresh/" + generation_id
        staged = owner.post(refresh, json=body)
        assert staged.status_code == 200
        assert (staged.json()["status"], staged.json()["ordinal"]) == ("queued", 2)
        expected_input = {
            **body["event"],
            "refresh": {"generation": generation_id, "status": "completed"},
        }
        digest = canonical_sha256(expected_input)
        queued = durable(run_id)
        assert {table for table in queued if queued[table] != before_enqueue[table]} == {
            "event_inbox",
            "refresh_snapshots",
        }
        assert len(queued["refresh_snapshots"]) == 1 and len(queued["event_inbox"]) == 2
        snapshot = queued["refresh_snapshots"][0]
        job = next(row for row in queued["event_inbox"] if row["event_id"] == evaluation.event_id)
        assert snapshot["generation"] == generation_id and snapshot["event_id"] == job["event_id"]
        assert snapshot["input"] == job["input"] == expected_input
        assert snapshot["input_hash"] == job["input_hash"] == digest
        assert job["status"] == "queued" and job["evaluation_seq"] is None
        assert not queued["intents"]

        assert run_once(app, dry, "absolute-completion") == "committed"
        receipt = owner.get(url + "/inbox/" + evaluation.event_id)
        assert receipt.status_code == 200
        acknowledged = receipt.json()
        assert (
            acknowledged["status"],
            acknowledged["ordinal"],
            acknowledged["evaluation_seq"],
        ) == ("committed", 2, 2)
        assert acknowledged["evaluation_at"] == expected_input["evaluation_at"]
        assert acknowledged["reason"] is None
        after = durable(run_id)
        assert after["refresh_snapshots"] == queued["refresh_snapshots"]
        assert len(after["evaluations"]) == 2 and len(after["event_inbox"]) == 2
        assert (
            next(row for row in after["event_inbox"] if row["ordinal"] == 1)
            == before_enqueue["event_inbox"][0]
        )
        finished = next(row for row in after["event_inbox"] if row["ordinal"] == 2)
        assert finished["input"] == expected_input and finished["input_hash"] == digest
        evaluated = next(row for row in after["evaluations"] if row["evaluation_seq"] == 2)
        assert evaluated["event_id"] == evaluation.event_id and evaluated["input_hash"] == digest
        assert (
            next(row for row in after["evaluations"] if row["evaluation_seq"] == 1)
            == queued["evaluations"][0]
        )
        result = evaluated["result"]
        assert result["source_quality_ok"] is True and result["state"]["stopped"] is False
        latch = result["nodes"]["absolute"]
        assert latch["raw"] == "TRUE"
        assert latch["effective"] == ("TRUE" if emitted else "FALSE")
        if not emitted:
            assert latch["reason"] == "latch_absolute_expired" and latch["hits"] == 0
            assert result["state"]["memory"]["absolute"]["expires"] is None
        assert not result["state"]["pending"] and not result["refresh_requests"]
        assert len(after["refresh_generations"]) == 1
        terminal = after["refresh_generations"][0]
        assert (terminal["generation"], terminal["created_seq"], terminal["finished_seq"]) == (
            generation_id,
            1,
            2,
        )
        assert terminal["status"] == ("completed" if emitted else "canceled")
        assert terminal["reason"] == result["nodes"]["intent"]["reason"]
        assert (
            len(after["intents"])
            == len(result["new_intents"])
            == len(result["state"]["emitted"])
            == emitted
        )
        if emitted:
            intent = result["new_intents"][0]
            assert intent["mode"] == "DRY_RUN" and intent["external_order_allowed"] is False
            assert intent["refresh_generation"] == generation_id
            assert after["intents"][0]["payload"] == intent
        detail = owner.get(url + "/detail")
        assert detail.status_code == 200
        assert detail.json()["definition"]["approval_hash"] == graph.approval_hash()
        assert detail.json()["latest"] == result

        retry = owner.post(refresh, json=body)
        assert retry.status_code == 200 and retry.json() == acknowledged
        changed = owner.post(refresh, json={**body, "status": "failed"})
        assert changed.status_code == 409
        assert changed.json()["error"]["reason"] == "inbox event idempotency mismatch"
        assert run_once(app, dry, "absolute-completion-retry") == "idle"
        assert durable(run_id) == after


def assert_queued_refresh_interrupt_precedence(owner, app, dry, *, include_unknown=False):
    data = activation_graph().model_dump(mode="json")
    data["workflow_id"] = "inbox-completion-stop"
    data["risk"]["refresh_timeout_seconds"] = 60
    graph = Graph.model_validate(data)
    saved = owner.put(
        ROOT + "/workflows/" + graph.workflow_id,
        json={"expected_version": 0, "definition": graph.model_dump(mode="json")},
    )
    assert saved.status_code == 200 and saved.json()["approval_hash"] == graph.approval_hash()

    def durable(run_id):
        tables = (
            "runs",
            "event_inbox",
            "refresh_generations",
            "refresh_snapshots",
            "evaluations",
            "intents",
            "stop_audit",
            "observation_refs",
            "clock_schedules",
        )
        with psycopg.connect(dry) as c:
            return {
                table: [
                    row[0]
                    for row in c.execute(
                        sql.SQL(
                            "SELECT to_jsonb(rec) FROM {} rec WHERE run_id=%s "
                            "ORDER BY to_jsonb(rec)"
                        ).format(sql.Identifier("workflow", table)),
                        (run_id,),
                    ).fetchall()
                ]
                for table in tables
            }

    def receipt(url, id_):
        r = owner.get(url + "/inbox/" + id_)
        assert r.status_code == 200, r.json()
        return r.json()

    frames = []
    for halt in ("0", None) if include_unknown else ("0", "1"):
        interrupts, uncertain = halt == "1", halt is None
        label = "interrupt" if interrupts else "uncertain" if uncertain else "control"
        run_id = "inbox-completion-" + label
        url = ROOT + "/dry-runs/" + run_id
        started = owner.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "approval_hash": graph.approval_hash(),
            },
        )
        assert started.status_code == 200 and started.json()["evaluation_seq"] == 0
        seed = event(0).model_dump(mode="json")
        seeded = owner.post(url + "/inbox", json=seed)
        assert seeded.status_code == 200 and seeded.json()["ordinal"] == 1
        assert run_once(app, dry, "paired-completion-seed") == "committed"
        first = durable(run_id)
        [original] = first["evaluations"]
        first_result = original["result"]
        assert (
            first_result["source_quality_ok"]
            and first_result["nodes"]["stop"]["effective"] == "FALSE"
        )
        first_state = first_result["state"]
        assert not first_state["stopped"] and not first["intents"] and not first["stop_audit"]
        pending = first_state["pending"]["intent"]
        gen = pending["generation"]
        activation = first_state["action_activations"]["intent"]
        assert not activation["armed"] and pending["activation_id"] == activation["activation_id"]
        assert pending["action_ordinal"] == 0
        assert first["refresh_generations"][0]["request"] == pending

        at_cut = event(10, halt=halt or "0")
        if uncertain:
            at_cut = at_cut.model_copy(
                update={
                    "observations": tuple(o for o in at_cut.observations if o.series_id != "halt")
                }
            )
            assert {o.series_id: o.value for o in at_cut.observations} == {
                "signal": "11",
                "price": "100",
            }
        assert at_cut.evaluation_at == NOW + timedelta(seconds=10)
        due = datetime.fromisoformat(pending["deadline_at"])
        assert at_cut.evaluation_at < due == NOW + timedelta(seconds=60)
        assert all(o.source_event_at == at_cut.evaluation_at for o in at_cut.observations)
        raw = at_cut.model_dump(mode="json")
        frames.append(raw)
        body = {"event": raw, "status": "completed"}
        endpoint = url + "/inbox-refresh/" + gen
        accepted = owner.post(endpoint, json=body)
        assert accepted.status_code == 200
        assert (accepted.json()["status"], accepted.json()["ordinal"]) == ("queued", 2)
        acknowledged = {**raw, "refresh": {"generation": gen, "status": "completed"}}
        digest = canonical_sha256(acknowledged)
        suffix = None
        if interrupts or include_unknown:
            suffix = event(11).model_dump(mode="json")
            parked = owner.post(url + "/inbox", json=suffix)
            assert parked.status_code == 200
            assert (parked.json()["status"], parked.json()["ordinal"]) == ("queued", 3)

        queued = durable(run_id)
        assert {k for k in queued if queued[k] != first[k]} == {
            "event_inbox",
            "refresh_snapshots",
        }
        [snapshot] = queued["refresh_snapshots"]
        assert (snapshot["generation"], snapshot["event_id"]) == (gen, at_cut.event_id)
        by_ordinal = {r["ordinal"]: r for r in queued["event_inbox"]}
        assert snapshot["input"] == by_ordinal[2]["input"] == acknowledged
        assert snapshot["input_hash"] == by_ordinal[2]["input_hash"] == digest
        assert by_ordinal[2]["evaluation_seq"] is None
        if suffix is not None:
            assert by_ordinal[3]["input"] == suffix
            assert by_ordinal[3]["input_hash"] == canonical_sha256(suffix)
            assert by_ordinal[3]["evaluation_seq"] is None

        assert run_once(app, dry, "paired-completion-worker") == "committed"
        done = durable(run_id)
        assert done["refresh_snapshots"] == queued["refresh_snapshots"]
        assert not done["clock_schedules"]
        by_seq = {r["evaluation_seq"]: r for r in done["evaluations"]}
        assert set(by_seq) == {1, 2} and by_seq[1] == original
        assert by_seq[2]["event_id"] == at_cut.event_id
        assert by_seq[2]["input"] == acknowledged and by_seq[2]["input_hash"] == digest
        result = by_seq[2]["result"]
        assert result["source_quality_ok"] is (not uncertain)
        assert result["nodes"]["c"]["effective"] == "TRUE"
        truth = "TRUE" if interrupts else "UNKNOWN" if uncertain else "FALSE"
        assert result["nodes"]["stop"]["raw"] == result["nodes"]["stop"]["effective"] == truth
        assert result["nodes"]["stop-c"]["input_refs"] == ([] if uncertain else ["halt-10"])
        if uncertain:
            assert result["nodes"]["stop-c"]["reason"] == "invalid_input"
        reason = "stop_gate" if interrupts or uncertain else "dry_run_intent"
        assert result["nodes"]["intent"]["reason"] == reason
        outcome = "SKIPPED" if interrupts else "UNKNOWN" if uncertain else "TRUE"
        assert result["nodes"]["intent"]["effective"] == outcome
        state = result["state"]
        assert state["stopped"] is interrupts
        assert state["stop_reason"] == ("interrupt" if interrupts else None)
        assert state["evaluation_seq"] == 2 and done["runs"][0]["state"] == state
        assert state["action_activations"] == first_state["action_activations"]
        assert state["refresh_attempted"] == first_state["refresh_attempted"]
        assert not state["pending"] and not result["refresh_requests"]
        assert done["refresh_generations"] == [
            {
                **first["refresh_generations"][0],
                "status": "canceled" if interrupts or uncertain else "completed",
                "reason": reason,
                "finished_seq": 2,
            }
        ]
        count = int(not (interrupts or uncertain))
        assert len(done["intents"]) == len(state["emitted"]) == len(result["new_intents"]) == count
        assert len(done["stop_audit"]) == int(interrupts)
        if interrupts:
            assert done["stop_audit"][0]["reason"] == "interrupt"
        elif count:
            [intent] = result["new_intents"]
            assert intent["mode"] == "DRY_RUN" and intent["external_order_allowed"] is False
            assert (
                intent["refresh_generation"] == gen
                and intent["activation_id"] == activation["activation_id"]
            )
            assert intent["action_ordinal"] == 0 and done["intents"][0]["payload"] == intent
            assert intent["intent_id"] == canonical_sha256(
                [
                    "DRY_RUN",
                    None,
                    graph.workflow_id,
                    1,
                    run_id,
                    0,
                    activation["activation_id"],
                    "intent",
                    0,
                ]
            )
            assert done["intents"][0]["payload_hash"] == canonical_sha256(intent)

        terminal = {r["ordinal"]: r for r in done["event_inbox"]}
        assert terminal[1] == by_ordinal[1] and terminal.keys() == by_ordinal.keys()
        for ord_ in terminal:
            for field in ("event_id", "input", "input_hash", "evaluation_at", "queued_at"):
                assert terminal[ord_][field] == by_ordinal[ord_][field]
        completed = receipt(url, at_cut.event_id)
        assert (completed["status"], completed["ordinal"], completed["evaluation_seq"]) == (
            "committed",
            2,
            2,
        )
        assert completed["reason"] is None and completed["finished_at"] is not None
        assert completed["evaluation_at"] == raw["evaluation_at"]
        assert completed["queued_at"] == accepted.json()["queued_at"]
        if interrupts:
            assert suffix is not None
            assert terminal[3]["fence"] == by_ordinal[3]["fence"] + 1
            parked_receipt = receipt(url, suffix["event_id"])
            assert (
                parked_receipt["status"],
                parked_receipt["reason"],
                parked_receipt["evaluation_seq"],
            ) == ("canceled", "run_stopped", None)
            assert parked_receipt["finished_at"] is not None
            assert parked_receipt["ordinal"] == 3
            assert parked_receipt["evaluation_at"] == suffix["evaluation_at"]
            retry_tail = owner.post(url + "/inbox", json=suffix)
            assert retry_tail.status_code == 200 and retry_tail.json() == parked_receipt
            new_event = owner.post(url + "/inbox", json=event(12).model_dump(mode="json"))
            assert new_event.status_code == 409
        elif suffix is not None:
            assert terminal[3] == by_ordinal[3] and terminal[3]["status"] == "queued"
        assert {(r["observation_id"], r["content_hash"]) for r in done["observation_refs"]} == {
            (o["observation_id"], canonical_sha256(o))
            for e in (seed, raw)
            for o in e["observations"]
        }  # The parked suffix never admitted an observation.

        replay = owner.post(endpoint, json=body)
        assert replay.status_code == 200 and replay.json() == completed
        changed = owner.post(endpoint, json={**body, "status": "failed"})
        assert changed.status_code == 409
        assert changed.json()["error"]["reason"] == "inbox event idempotency mismatch"

        assert durable(run_id) == done
        if suffix is not None and not interrupts:
            # An uncertain Stop gates action without canceling the parked FIFO tail.
            assert run_once(app, dry, "paired-completion-suffix") == "committed"
            after = durable(run_id)
            assert {name for name in done if after[name] != done[name]} == {
                "runs",
                "event_inbox",
                "evaluations",
                "observation_refs",
            }
            latest = {r["evaluation_seq"]: r for r in after["evaluations"]}
            assert set(latest) == {1, 2, 3}
            assert {i: latest[i] for i in (1, 2)} == by_seq
            tail = latest[3]
            assert (tail["event_id"], tail["input_hash"], tail["input"]) == (
                suffix["event_id"],
                canonical_sha256(suffix),
                suffix,
            )
            tail_result = tail["result"]
            assert tail_result["source_quality_ok"]
            assert tail_result["nodes"]["c"]["effective"] == "TRUE"
            assert tail_result["nodes"]["stop"]["effective"] == "FALSE"
            assert tail_result["nodes"]["stop-c"]["input_refs"] == ["halt-11"]
            action = tail_result["nodes"]["intent"]
            assert (action["effective"], action["reason"]) == (
                ("UNKNOWN", "refresh_rearm_required")
                if uncertain
                else ("SKIPPED", "intent_already_emitted")
            )
            assert tail_result["refresh_requests"] == tail_result["new_intents"] == []
            assert after["runs"][0]["state"] == tail_result["state"]
            assert tail_result["state"]["action_activations"] == state["action_activations"]
            assert tail_result["state"]["emitted"] == state["emitted"]
            assert not tail_result["state"]["stopped"] and not tail_result["state"]["pending"]
            final = {r["ordinal"]: r for r in after["event_inbox"]}
            assert {i: final[i] for i in (1, 2)} == {i: terminal[i] for i in (1, 2)}
            assert final[3]["fence"] == terminal[3]["fence"] + 2
            assert final[3]["lease_owner"] is None and final[3]["lease_until"] is None
            for field in ("event_id", "input", "input_hash", "evaluation_at", "queued_at"):
                assert final[3][field] == terminal[3][field]
            tail_receipt = receipt(url, suffix["event_id"])
            assert (
                tail_receipt["status"],
                tail_receipt["evaluation_seq"],
                tail_receipt["reason"],
            ) == (
                "committed",
                3,
                None,
            )
            assert {
                (r["observation_id"], r["content_hash"]) for r in after["observation_refs"]
            } == {
                (o["observation_id"], canonical_sha256(o))
                for e in (seed, raw, suffix)
                for o in e["observations"]
            }
            exact_head = owner.post(endpoint, json=body)
            assert exact_head.status_code == 200 and exact_head.json() == completed
            exact_tail = owner.post(url + "/inbox", json=suffix)
            assert exact_tail.status_code == 200 and exact_tail.json() == tail_receipt
            done = after
        assert run_once(app, dry, "paired-completion-repeat") == "idle"
        assert durable(run_id) == done

    control, comparison = frames
    if include_unknown:
        assert comparison == {
            **control,
            "observations": [o for o in control["observations"] if o["series_id"] != "halt"],
        }
    else:
        assert control == {
            **comparison,
            "observations": [
                {**o, "value": "0"} if o["series_id"] == "halt" else o
                for o in comparison["observations"]
            ],
        }


def assert_inbox_activation_generation_fence(
    owner, app, dry, *, cold_process=False, after_commit=False
):
    graph = activation_graph().model_copy(update={"workflow_id": "inbox-generation-fence"})
    saved = owner.put(
        ROOT + "/workflows/" + graph.workflow_id,
        json={"expected_version": 0, "definition": graph.model_dump(mode="json")},
    )
    assert saved.status_code == 200 and saved.json()["approval_hash"] == graph.approval_hash()
    run_id = "inbox-activation-generations"
    url = ROOT + "/dry-runs/" + run_id
    start = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": run_id,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": graph.approval_hash(),
        },
    )
    assert start.status_code == 200 and start.json()["evaluation_seq"] == 0

    def durable():
        tables = (
            "runs",
            "event_inbox",
            "refresh_generations",
            "refresh_snapshots",
            "evaluations",
            "intents",
            "observation_refs",
            "stop_audit",
            "clock_schedules",
        )
        with psycopg.connect(dry) as c:
            return {
                table: [
                    row[0]
                    for row in c.execute(
                        sql.SQL(
                            "SELECT to_jsonb(rec) FROM {} rec WHERE run_id=%s "
                            "ORDER BY to_jsonb(rec)"
                        ).format(sql.Identifier("workflow", table)),
                        (run_id,),
                    ).fetchall()
                ]
                for table in tables
            }

    def endpoint(generation):
        return url + "/inbox-refresh/" + generation

    inputs, queued = [], []

    def queue(raw, generation=None):
        acknowledged = raw
        if generation is None:
            r = owner.post(url + "/inbox", json=raw)
        else:
            ack = {"generation": generation, "status": "completed"}
            r = owner.post(endpoint(generation), json={"status": ack["status"], "event": raw})
            acknowledged = {**raw, "refresh": ack}
        assert r.status_code == 200, r.json()
        q = r.json()
        assert (q["ordinal"], q["status"], q["evaluation_seq"]) == (len(inputs) + 1, "queued", None)
        inputs.append(acknowledged)
        queued.append(q)

    def take(seq, *, already_committed=False):
        if not already_committed:
            assert run_once(app, dry, "generation-fence-worker") == "committed"
        raw = inputs[seq - 1]
        response = owner.get(url + "/inbox/" + raw["event_id"])
        assert response.status_code == 200, response.json()
        receipt = response.json()
        assert receipt == {
            **queued[seq - 1],
            "status": "committed",
            "evaluation_seq": seq,
            "finished_at": receipt["finished_at"],
        }
        assert receipt["finished_at"] is not None
        with psycopg.connect(dry) as c:
            record = c.execute(
                "SELECT event_id,input_hash,input,result FROM workflow.evaluations "
                "WHERE run_id=%s AND evaluation_seq=%s",
                (run_id, seq),
            ).fetchone()
        assert record is not None
        assert record[:3] == (raw["event_id"], canonical_sha256(raw), raw)
        result = record[3]
        assert result["source_quality_ok"] is True
        assert result["nodes"]["stop"]["effective"] == "FALSE"
        state = result["state"]
        assert state["reset_epoch"] == 0 and state["evaluation_seq"] == seq and not state["stopped"]
        return result, receipt

    queue(event(0).model_dump(mode="json"))
    first, _ = take(1)
    [req1] = first["refresh_requests"]
    g1 = req1["generation"]
    a1 = req1["activation_id"]
    assert a1 and req1["action_ordinal"] == 0
    assert first["state"]["pending"]["intent"] == req1

    e1 = event(1).model_dump(mode="json")
    body1 = {"status": "completed", "event": e1}
    queue(e1, g1)
    complete1, receipt1 = take(2)
    [intent1] = complete1["new_intents"]
    assert (intent1["activation_id"], intent1["refresh_generation"]) == (a1, g1)
    assert not complete1["state"]["pending"]

    queue(event(2, signal="0").model_dump(mode="json"))
    low, _ = take(3)
    assert low["nodes"]["c"]["effective"] == "FALSE"
    assert low["state"]["action_activations"]["intent"]["armed"]
    assert low["state"]["action_activations"]["intent"]["activation_id"] == a1
    assert not low["refresh_requests"] and not low["new_intents"]

    queue(event(3).model_dump(mode="json"))
    high, _ = take(4)
    assert high["nodes"]["c"]["effective"] == "TRUE"
    [req2] = high["refresh_requests"]
    g2 = req2["generation"]
    a2 = req2["activation_id"]
    assert g1 != g2 and a2 and a1 != a2 and req2["action_ordinal"] == 0
    assert high["state"]["pending"]["intent"] == req2
    assert high["state"]["emitted"] == [intent1] and not high["new_intents"]

    future = event(4)
    assert future.evaluation_at == NOW + timedelta(seconds=4)
    assert all(
        future.evaluation_at < datetime.fromisoformat(r["deadline_at"]) for r in (req1, req2)
    )
    assert all(
        o.source_event_at == o.available_at == future.evaluation_at for o in future.observations
    )
    e4 = future.model_dump(mode="json")
    body2 = {"status": "completed", "event": e4}
    pending = durable()
    old_g1 = owner.post(endpoint(g1), json=body2)
    assert old_g1.status_code == 409
    assert old_g1.json()["error"]["reason"] == "refresh snapshot idempotency mismatch"
    assert durable() == pending

    # The identical new event is admissible for its own generation, at the
    # next unspent FIFO ordinal. Old receipts do not alter this queued work.
    queue(e4, g2)
    staged = durable()
    assert {t for t in staged if staged[t] != pending[t]} == {"event_inbox", "refresh_snapshots"}
    assert {r["ordinal"] for r in staged["event_inbox"]} == {1, 2, 3, 4, 5}
    snapshots = {r["generation"]: r for r in staged["refresh_snapshots"]}
    assert set(snapshots) == {g1, g2}
    assert pending["refresh_snapshots"] == [snapshots[g1]]
    for gen, raw in ((g1, inputs[1]), (g2, inputs[4])):
        assert snapshots[gen]["event_id"] == raw["event_id"]
        assert snapshots[gen]["input"] == raw and snapshots[gen]["input_hash"] == canonical_sha256(
            raw
        )
    job = next(r for r in staged["event_inbox"] if r["ordinal"] == 5)
    assert job["status"] == "queued" and job["evaluation_seq"] is None
    assert (
        job["input"] == snapshots[g2]["input"] and job["input_hash"] == snapshots[g2]["input_hash"]
    )

    retry1 = owner.post(endpoint(g1), json=body1)
    assert retry1.status_code == 200 and retry1.json() == receipt1
    assert durable() == staged
    wrong_id = owner.post(endpoint(g2), json=body1)
    assert wrong_id.status_code == 409
    assert wrong_id.json()["error"]["reason"] == "inbox event idempotency mismatch"
    assert durable() == staged

    if cold_process or after_commit:
        worker = _inbox_worker_processes(app, dry)
    if after_commit:
        # An ordinary still-TRUE event shares the activation but cannot repeat its action.
        queue(event(5).model_dump(mode="json"))
        ready = durable()
        assert {t for t in staged if ready[t] != staged[t]} == {"event_inbox"}
        [tail_job] = [r for r in ready["event_inbox"] if r["ordinal"] == 6]
        assert {r["ordinal"]: r for r in ready["event_inbox"]} == {
            **{r["ordinal"]: r for r in staged["event_inbox"]},
            6: tail_job,
        }
        assert (tail_job["status"], tail_job["fence"], tail_job["evaluation_seq"]) == (
            "queued",
            0,
            None,
        )
        assert tail_job["input"] == inputs[5] and tail_job["input_hash"] == canonical_sha256(
            inputs[5]
        )
        assert job["fence"] == 0
        pin = _inbox_app_pin(app, run_id)
        assert pin is not None and pin[:4] == (OWNER, graph.workflow_id, 1, "imported")
        assert pin[4] == ready["runs"][0]["definition"]
        assert pin[5] == ready["runs"][0]["payload_hash"] == canonical_sha256(pin[4])

        with _hold_inbox_after_commit(worker, "s200-g2-before-report") as pid:
            before_exit = durable()
            complete2, receipt2 = take(5, already_committed=True)
            assert _inbox_app_pin(app, run_id) == pin
        # Independent snapshots on both sides of process exit, before any replacement.
        assert durable() == before_exit and _inbox_app_pin(app, run_id) == pin
    else:
        if cold_process:
            _recover_inbox_before_commit(app, dry, worker, durable, staged, case="s180", ordinal=5)
        complete2, receipt2 = take(5, already_committed=cold_process)
    [intent2] = complete2["new_intents"]
    assert (intent2["activation_id"], intent2["refresh_generation"]) == (a2, g2)
    assert intent1["intent_id"] != intent2["intent_id"]
    assert complete2["state"]["emitted"] == [intent1, intent2]
    assert not complete2["state"]["pending"] and not complete2["refresh_requests"]
    final = durable()
    assert final["runs"][0]["definition"]["graph"] == graph.model_dump(mode="json")
    assert final["runs"][0]["state"] == complete2["state"]
    assert final["refresh_snapshots"] == staged["refresh_snapshots"]
    assert final["stop_audit"] == final["clock_schedules"] == []
    records = {r["evaluation_seq"]: r for r in final["evaluations"]}
    assert set(records) == {1, 2, 3, 4, 5}
    assert all(records[r["evaluation_seq"]] == r for r in pending["evaluations"])
    inbox_rows = {r["ordinal"]: r for r in final["event_inbox"]}
    assert set(inbox_rows) == set(range(1, len(inputs) + 1))
    assert all(inbox_rows[r["ordinal"]] == r for r in pending["event_inbox"])
    for seq, raw in enumerate(inputs[:5], 1):
        assert inbox_rows[seq]["event_id"] == records[seq]["event_id"] == raw["event_id"]
        assert inbox_rows[seq]["input"] == records[seq]["input"] == raw
        assert inbox_rows[seq]["input_hash"] == records[seq]["input_hash"] == canonical_sha256(raw)
        assert (inbox_rows[seq]["status"], inbox_rows[seq]["evaluation_seq"]) == ("committed", seq)
    prior_generations = {r["generation"]: r for r in staged["refresh_generations"]}
    assert {r["generation"]: r for r in final["refresh_generations"]} == {
        g1: prior_generations[g1],
        g2: {
            **prior_generations[g2],
            "status": "completed",
            "finished_seq": 5,
            "reason": "dry_run_intent",
        },
    }
    assert (
        prior_generations[g1]["status"] == "completed"
        and prior_generations[g1]["finished_seq"] == 2
    )
    assert prior_generations[g2]["status"] == "pending"
    intent_rows = {r["evaluation_seq"]: r for r in final["intents"]}
    assert set(intent_rows) == {2, 5}
    for seq, intent in ((2, intent1), (5, intent2)):
        assert intent["mode"] == "DRY_RUN" and intent["external_order_allowed"] is False
        assert intent["action_ordinal"] == intent["reset_epoch"] == 0
        identity = canonical_sha256(
            [
                "DRY_RUN",
                None,
                graph.workflow_id,
                graph.workflow_version,
                run_id,
                0,
                intent["activation_id"],
                "intent",
                0,
            ]
        )
        stored = intent_rows[seq]
        assert stored["intent_id"] == intent["intent_id"] == identity
        assert (stored["activation_id"], stored["action_ordinal"]) == (intent["activation_id"], 0)
        assert stored["payload"] == intent and stored["payload_hash"] == canonical_sha256(intent)
    assert intent_rows[2] == pending["intents"][0]
    for gen, body, receipt_ in ((g1, body1, receipt1), (g2, body2, receipt2)):
        replay = owner.post(endpoint(gen), json=body)
        assert replay.status_code == 200 and replay.json() == receipt_
    if after_commit:
        assert final == before_exit
        assert {t for t in ready if final[t] != ready[t]} == {
            "runs",
            "event_inbox",
            "evaluations",
            "observation_refs",
            "refresh_generations",
            "intents",
        }

        def terminal_job(initial, done, seq):
            assert done["finished_at"] is not None
            return {
                **initial,
                "status": "committed",
                "evaluation_seq": seq,
                "fence": 2,
                "lease_owner": None,
                "lease_until": None,
                "finished_at": done["finished_at"],
            }

        assert inbox_rows[5] == terminal_job(job, inbox_rows[5], 5)
        assert inbox_rows[6] == tail_job
        receipt6_queued = owner.get(url + "/inbox/" + inputs[5]["event_id"])
        assert receipt6_queued.status_code == 200 and receipt6_queued.json() == queued[5]

        def assert_refs_and_history(view, count):
            assert {r["observation_id"]: r["content_hash"] for r in view["observation_refs"]} == {
                o["observation_id"]: canonical_sha256(o)
                for raw in inputs[:count]
                for o in raw["observations"]
            }
            rs = sorted(view["evaluations"], key=lambda r: r["evaluation_seq"])
            assert [r["evaluation_seq"] for r in rs] == list(range(1, count + 1))
            response = owner.get(url + "/evaluations")
            assert response.status_code == 200
            assert response.json() == {"data": [r["result"] for r in rs], "next_cursor": None}

        assert_refs_and_history(final, 5)
        assert durable() == final  # Post-exit exact G1/G2 retries did not requeue.
        with worker("s200-inbox-tail") as proc:
            _finish_inbox_worker(proc, "committed")
        tail, receipt6 = take(6, already_committed=True)
        assert tail["nodes"]["c"]["effective"] == "TRUE"
        assert tail["nodes"]["intent"]["effective"] == "SKIPPED"
        assert tail["nodes"]["intent"]["reason"] == "intent_already_emitted"
        assert tail["refresh_requests"] == tail["new_intents"] == []
        assert tail["state"]["action_activations"] == complete2["state"]["action_activations"]
        assert tail["state"]["emitted"] == [intent1, intent2] and not tail["state"]["pending"]

        finished = durable()
        assert {t for t in final if finished[t] != final[t]} == {
            "runs",
            "event_inbox",
            "evaluations",
            "observation_refs",
        }
        jobs = {r["ordinal"]: r for r in finished["event_inbox"]}
        assert jobs == {**inbox_rows, 6: terminal_job(tail_job, jobs[6], 6)}
        assert [r for r in finished["evaluations"] if r["evaluation_seq"] != 6] == final[
            "evaluations"
        ]
        assert finished["runs"][0]["state"] == tail["state"]
        assert_refs_and_history(finished, 6)
        for path, body, receipt in (
            (endpoint(g1), body1, receipt1),
            (endpoint(g2), body2, receipt2),
            (url + "/inbox", inputs[5], receipt6),
        ):
            retry = owner.post(path, json=body)
            assert retry.status_code == 200 and retry.json() == receipt
        with worker("s200-inbox-final-idle") as proc:
            _finish_inbox_worker(proc, "idle")
        assert durable() == finished and _inbox_app_pin(app, run_id) == pin
        print(
            "S200-physical:",
            f"self-exited-before-cli-report={pid}",
            f"durable-g2-fence={inbox_rows[5]['fence']}",
            f"committed-g2-result-sha256={canonical_sha256(complete2)}",
            f"replacement-tail-fence={jobs[6]['fence']}",
        )
    else:
        if cold_process:
            with worker("s180-inbox-final-idle") as proc:
                _finish_inbox_worker(proc, "idle")
        else:
            assert run_once(app, dry, "generation-fence-idle") == "idle"
        assert durable() == final


# Only this child wraps consume. The normal CLI still performs the real durable
# claim, App authority check, and Mode evaluation before the fixture exits.
_INBOX_CHILD_BEFORE_COMMIT = """
import os
import sys

from psycopg.pq import TransactionStatus

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.entrypoints import workflow_inbox_cli as cli

original = cli.inbox.consume
run_id, nth, event_id, generation, activation = sys.argv[1:6]
del sys.argv[1:6]
ordinal = int(nth)


def exit_before_commit(conn, lease, *, authorized):
    assert authorized
    assert (lease.run_id, lease.ordinal, lease.event_id) == (run_id, ordinal, event_id)
    receipt = original(conn, lease, authorized=authorized)
    assert (receipt.status, receipt.evaluation_seq) == ("committed", ordinal)
    assert conn.info.transaction_status == TransactionStatus.INTRANS
    row = conn.execute(
        "SELECT result FROM workflow.evaluations "
        "WHERE run_id=%s AND event_id=%s AND evaluation_seq=%s",
        (run_id, event_id, ordinal),
    ).fetchone()
    assert row is not None
    result = row[0]
    if generation:
        [intent] = result["new_intents"]
        assert (intent["refresh_generation"], intent["activation_id"]) == (generation, activation)
        assert intent["mode"] == "DRY_RUN" and intent["external_order_allowed"] is False
        assert conn.execute(
            "SELECT status,finished_seq,reason FROM workflow.refresh_generations "
            "WHERE run_id=%s AND generation=%s",
            (run_id, generation),
        ).fetchone() == ("completed", ordinal, "dry_run_intent")
        assert conn.execute(
            "SELECT intent_id,activation_id,action_ordinal,payload,payload_hash "
            "FROM workflow.intents WHERE run_id=%s AND evaluation_seq=%s",
            (run_id, ordinal),
        ).fetchone() == (intent["intent_id"], activation, 0, intent, canonical_sha256(intent))
    else:
        assert result["nodes"]["out"]["effective"] == "FALSE" and not result["new_intents"]
    assert conn.execute(
        "SELECT status,evaluation_seq,fence FROM workflow.event_inbox "
        "WHERE run_id=%s AND event_id=%s",
        (run_id, event_id),
    ).fetchone() == ("committed", ordinal, lease.fence + 1)
    result_hash = canonical_sha256(result)
    print("PROVISIONAL", os.getpid(), conn.info.backend_pid, lease.fence, result_hash, flush=True)
    assert sys.stdin.readline() == "exit-before-commit" + chr(10)
    assert conn.info.transaction_status == TransactionStatus.INTRANS
    os._exit(17)


cli.inbox.consume = exit_before_commit
cli.main()
raise AssertionError("fixture did not exit within the actual consume transaction")
"""


# Only this child withholds the CLI report. The original run_once has already
# returned across both real connection contexts; neither commit is intercepted.
_INBOX_CHILD_AFTER_COMMIT = """
import os
import sys

from autoaxe.entrypoints import workflow_inbox_cli as cli

original = cli.run_once


def exit_after_commit(*args, **kwargs):
    status = original(*args, **kwargs)
    assert status == "committed"
    print("AFTER_COMMIT", os.getpid(), flush=True)
    assert sys.stdin.readline() == "exit-before-report" + chr(10)
    os._exit(19)


cli.run_once = exit_after_commit
cli.main()
raise AssertionError("fixture did not exit before the CLI report")
"""


def _inbox_app_pin(app, run_id):
    with psycopg.connect(app) as conn:
        return conn.execute(
            "SELECT owner_ref,workflow_id,workflow_version,status,payload,payload_hash "
            "FROM control.run_imports WHERE run_id=%s",
            (run_id,),
        ).fetchone()


def _inbox_worker_processes(app, dry):
    pids = set()

    @contextmanager
    def worker(label, *, child_program=()):
        app_dsn = psycopg.conninfo.make_conninfo(app, application_name=label)
        env = {k: v for k, v in os.environ.items() if not k.startswith("AUTOAXE_")}
        env.update(
            AUTOAXE_DISPOSABLE_DB="true",
            AUTOAXE_APP_RUNTIME_DSN=app_dsn,
            AUTOAXE_DRY_RUN_RUNTIME_DSN=dry,
        )
        args = (
            ["-u", "-c", *child_program]
            if child_program
            else ["-m", "autoaxe.entrypoints.workflow_inbox_cli"]
        )
        with subprocess.Popen(
            [sys.executable, *args, "--once"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.PIPE if child_program else subprocess.DEVNULL,
            text=True,
        ) as proc:
            assert proc.pid != os.getpid() and proc.pid not in pids
            pids.add(proc.pid)
            try:
                yield proc
            finally:
                if proc.poll() is None:
                    if proc.stdin is not None and not proc.stdin.closed:
                        proc.stdin.close()
                    try:
                        proc.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        if os.name == "nt":
                            # Only this test launcher's process tree (Windows
                            # virtualenv launchers can have a child interpreter).
                            subprocess.run(
                                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                                capture_output=True,
                                check=True,
                                timeout=20,
                            )
                        else:
                            proc.kill()
                        proc.wait(timeout=20)

    return worker


def _finish_inbox_worker(proc, expected):
    output, errors = proc.communicate(timeout=20)
    assert proc.returncode == 0, errors
    assert output.strip() == "inbox worker: " + expected


@contextmanager
def _hold_inbox_after_commit(worker, label):
    with worker(label, child_program=(_INBOX_CHILD_AFTER_COMMIT,)) as proc:
        assert proc.stdout is not None and proc.stdin is not None
        markers: Queue[str] = Queue(maxsize=1)
        threading.Thread(target=lambda: markers.put(proc.stdout.readline()), daemon=True).start()
        parts = markers.get(timeout=20).split()
        assert len(parts) == 2 and parts[0] == "AFTER_COMMIT", parts
        pid = int(parts[1])
        if os.name != "nt":
            assert pid == proc.pid
        assert pid != os.getpid() and proc.poll() is None
        yield pid
        assert proc.poll() is None
        proc.stdin.write("exit-before-report\n")
        proc.stdin.flush()
        output, errors = proc.communicate(timeout=20)
        assert proc.returncode == 19 and not output and not errors


def _recover_inbox_before_commit(app, dry, worker, snapshot, queued, *, case, ordinal):
    [run] = queued["runs"]
    run_id = run["run_id"]
    pin = _inbox_app_pin(app, run_id)
    assert pin is not None and pin[4] == run["definition"]
    digest = pin[5]
    assert digest == run["payload_hash"] == canonical_sha256(pin[4])

    def inbox_jobs(state):
        return {r["ordinal"]: r for r in state["event_inbox"]}

    queued_jobs = inbox_jobs(queued)
    queued_head = queued_jobs[ordinal]
    assert queued_head["status"] == "queued" and queued_head["fence"] == 0
    event_id = queued_head["event_id"]
    refresh = queued_head["input"].get("refresh")
    generation = refresh["generation"] if refresh else ""
    activation = ""
    if refresh:
        [pending] = [r for r in queued["refresh_generations"] if r["generation"] == generation]
        activation = pending["request"]["activation_id"]
        assert pending["status"] == "pending" and activation

    def assert_only_head_leased(state, fence, holder):
        assert {t for t in queued if queued[t] != state[t]} == {"event_inbox"}
        actual = inbox_jobs(state)
        assert actual[ordinal]["lease_until"] is not None
        assert actual == {
            **queued_jobs,
            ordinal: {
                **queued_head,
                "status": "leased",
                "fence": fence,
                "lease_owner": holder,
                "lease_until": actual[ordinal]["lease_until"],
            },
        }

    def lease_view(conn):
        return conn.execute(
            "SELECT status,ordinal,auth_version,fence,lease_owner,lease_until,clock_timestamp() "
            "FROM workflow.event_inbox WHERE run_id=%s AND event_id=%s",
            (run_id, event_id),
        ).fetchone()

    with psycopg.connect(dry, autocommit=True) as observer:
        child = (_INBOX_CHILD_BEFORE_COMMIT, run_id, str(ordinal), event_id, generation, activation)
        with worker(case + "-inbox-lost", child_program=child) as proc:
            assert proc.stdout is not None and proc.stdin is not None
            markers: Queue[str] = Queue(maxsize=1)
            threading.Thread(
                target=lambda: markers.put(proc.stdout.readline()), daemon=True
            ).start()
            parts = markers.get(timeout=20).split()
            assert len(parts) == 5 and parts[0] == "PROVISIONAL", parts
            pid, database_pid, fence = map(int, parts[1:4])
            if os.name != "nt":
                assert pid == proc.pid
            assert pid != os.getpid() and proc.poll() is None
            expected_hash = parts[4]
            assert len(expected_hash) == 64 and int(expected_hash, 16) >= 0
            assert observer.execute(
                "SELECT state,backend_xid IS NOT NULL FROM pg_stat_activity "
                "WHERE pid=%s AND datname=current_database() AND usename=current_user",
                (database_pid,),
            ).fetchone() == ("idle in transaction", True)
            # These MVCC reads take no run locks while the original transaction
            # owns provisional evaluation/receipt writes and is still alive.
            provisional = snapshot()
            head = inbox_jobs(provisional)[ordinal]
            assert head["lease_owner"].startswith("inbox-worker-") and fence == 1
            assert_only_head_leased(provisional, fence, head["lease_owner"])
            assert proc.poll() is None
            proc.stdin.write("exit-before-commit\n")
            proc.stdin.flush()
            output, errors = proc.communicate(timeout=20)
            assert proc.returncode == 17 and not output and not errors

        disconnected = time.monotonic() + 20
        while observer.execute(
            "SELECT 1 FROM pg_stat_activity WHERE pid=%s AND datname=current_database()",
            (database_pid,),
        ).fetchone():
            assert time.monotonic() < disconnected, "owned Mode backend did not disconnect"
            time.sleep(0.02)
        assert snapshot() == provisional and _inbox_app_pin(app, run_id) == pin
        old = store.InboxLease(
            run_id=run_id,
            event_id=event_id,
            owner=OWNER,
            digest=digest,
            auth_version=head["auth_version"],
            ordinal=ordinal,
            fence=fence,
            worker=head["lease_owner"],
        )
        status, _, _, _, _, until, observed_at = lease_view(observer)
        assert status == "leased" and observed_at < until
        with worker(case + "-inbox-premature") as proc:
            _finish_inbox_worker(proc, "idle")
        assert snapshot() == provisional
        # No staged lease edits. The real DB clock must cross the original default deadline.
        deadline = time.monotonic() + 35
        while True:
            same_lease = lease_view(observer)
            assert same_lease[:6] == (
                status,
                ordinal,
                old.auth_version,
                old.fence,
                old.worker,
                until,
            )
            if same_lease[-1] >= until:
                break
            assert time.monotonic() < deadline, "did not observe natural lease expiry"
            time.sleep(0.05)

        with psycopg.connect(app) as conn:
            authorized = store.check_worker_authority(
                conn, old.owner, old.run_id, old.digest, old.auth_version
            )
        assert authorized
        # Observe the clean CLI's new lease live by briefly blocking only its
        # ordinary App authority query with a test-owned, non-mutating row lock.
        name = case + "-inbox-replacement"
        with (
            psycopg.connect(app) as gate,
            psycopg.connect(app, autocommit=True) as app_observer,
            psycopg.connect(dry) as stale,
        ):
            assert gate.execute(
                "SELECT subject_ref FROM identity.user_grants WHERE subject_ref=%s FOR UPDATE",
                (OWNER,),
            ).fetchone() == (OWNER,)
            with worker(name) as proc:
                try:
                    deadline = time.monotonic() + 15
                    while True:
                        blocked = app_observer.execute(
                            "SELECT pid,query FROM pg_stat_activity "
                            "WHERE datname=current_database() "
                            "AND application_name=%s AND wait_event_type='Lock' "
                            "AND %s = ANY(pg_blocking_pids(pid))",
                            (name, gate.info.backend_pid),
                        ).fetchone()
                        if blocked is not None:
                            break
                        assert proc.poll() is None and time.monotonic() < deadline
                        time.sleep(0.02)
                    assert "identity.user_grants" in blocked[1] and "FOR SHARE" in blocked[1]
                    current = lease_view(observer)
                    assert current[:4] == ("leased", ordinal, old.auth_version, old.fence + 1)
                    assert current[4] != old.worker and current[5] > current[6]
                    with pytest.raises(store.InboxLeaseLost, match="inbox lease stale"):
                        inbox.consume(stale, old, authorized=authorized)
                    stale.rollback()
                    unchanged = lease_view(observer)
                    assert unchanged[:6] == current[:6] and unchanged[5] > unchanged[6]
                    assert_only_head_leased(snapshot(), current[3], current[4])
                finally:
                    gate.rollback()
                _finish_inbox_worker(proc, "committed")

    head_done = snapshot()
    assert head_done["runs"][0]["evaluation_seq"] == ordinal
    terminal = inbox_jobs(head_done)[ordinal]
    assert terminal["finished_at"] is not None
    assert inbox_jobs(head_done) == {
        **queued_jobs,
        ordinal: {
            **queued_head,
            "status": "committed",
            "fence": old.fence + 2,
            "lease_owner": None,
            "lease_until": None,
            "evaluation_seq": ordinal,
            "finished_at": terminal["finished_at"],
        },
    }
    recovered = next(r for r in head_done["evaluations"] if r["evaluation_seq"] == ordinal)
    assert recovered["event_id"] == event_id
    assert canonical_sha256(recovered["result"]) == expected_hash
    assert _inbox_app_pin(app, run_id) == pin
    print(
        f"{case.upper()}-physical:",
        f"self-exited-python={pid}",
        f"disconnected-mode-backend={database_pid}",
        f"actual-replacement-app-backend={blocked[0]}",
        f"fences={old.fence},{current[3]},{terminal['fence']}",
        f"rolled-back-and-recovered-result-sha256={expected_hash}",
    )
    return head_done, recovered


def assert_inbox_cold_process_recovery(owner, app, dry, *, after_commit=False):
    case = "s179" if after_commit else "s178"
    graph = Graph.model_validate(
        {
            **child_graph().model_dump(mode="json"),
            "workflow_id": case + "-condition-only-inbox",
            "risk": {},
        }
    )
    run_id = case + "-cold-inbox-run"
    root = ROOT + "/dry-runs"
    url = root + "/" + run_id
    assert (
        owner.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": 0, "definition": graph.model_dump(mode="json")},
        ).status_code
        == 200
    )
    assert (
        owner.post(
            root,
            json={
                "run_id": run_id,
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "approval_hash": graph.approval_hash(),
            },
        ).status_code
        == 200
    )
    bodies = []
    for index, (event_id, value) in enumerate(
        ((case + "-first", "11"), (case + "-head", "0"), (case + "-tail", "11"))
    ):
        fixture = event(index, signal=value)
        bodies.append(
            fixture.model_copy(
                update={
                    "event_id": event_id,
                    "observations": tuple(
                        o for o in fixture.observations if o.series_id == "signal"
                    ),
                }
            ).model_dump(mode="json")
        )

    def snapshot():
        tables = (
            "runs",
            "evaluations",
            "event_inbox",
            "observation_refs",
            "intents",
            "stop_audit",
            "clock_schedules",
            "refresh_generations",
            "refresh_snapshots",
        )
        with psycopg.connect(dry) as fresh:
            return {
                table: [
                    r[0]
                    for r in fresh.execute(
                        sql.SQL(
                            "SELECT to_jsonb(r) FROM {} r WHERE run_id=%s "
                            "ORDER BY to_jsonb(r)::text"
                        ).format(sql.Identifier("workflow", table)),
                        (run_id,),
                    ).fetchall()
                ]
                for table in tables
            }

    pin = _inbox_app_pin(app, run_id)
    assert pin is not None and pin[:4] == (OWNER, graph.workflow_id, 1, "imported")
    assert pin[4] == {"graph": graph.model_dump(mode="json"), "groups": [], "children": []}
    assert pin[5] == canonical_sha256(pin[4])
    digest = pin[5]
    worker = _inbox_worker_processes(app, dry)

    first = owner.post(url + "/inbox", json=bodies[0])
    assert first.status_code == 200 and first.json()["ordinal"] == 1
    with worker(case + "-inbox-initial") as proc:
        _finish_inbox_worker(proc, "committed")
    first_receipt = owner.get(url + "/inbox/" + bodies[0]["event_id"]).json()
    assert (first_receipt["status"], first_receipt["evaluation_seq"]) == ("committed", 1)
    committed_first = snapshot()

    for ordinal, body in enumerate(bodies[1:], 2):
        response = owner.post(url + "/inbox", json=body)
        assert response.status_code == 200 and response.json()["ordinal"] == ordinal
        assert response.json()["status"] == "queued"
    queued = snapshot()
    assert {table for table in queued if queued[table] != committed_first[table]} == {"event_inbox"}

    def inbox_rows(state):
        return sorted(state["event_inbox"], key=lambda row: row["ordinal"])

    def finish_sequence(head_done, recovered):
        with worker(case + "-inbox-tail") as proc:
            _finish_inbox_worker(proc, "committed")
        final = snapshot()
        assert (
            final["runs"][0]["definition"] == pin[4] and final["runs"][0]["payload_hash"] == digest
        )
        assert final["runs"][0]["evaluation_seq"] == 3
        assert len(final["evaluations"]) == len(final["event_inbox"]) == 3
        by_seq = sorted(final["evaluations"], key=lambda r: r["evaluation_seq"])
        assert by_seq[:2] == [committed_first["evaluations"][0], recovered]
        assert final["runs"][0]["state"] == by_seq[-1]["result"]["state"]
        terminal = inbox_rows(final)
        assert terminal[:2] == inbox_rows(head_done)[:2]
        assert terminal[0] == committed_first["event_inbox"][0]
        for seq, (body, ledger, job) in enumerate(zip(bodies, by_seq, terminal, strict=True), 1):
            assert (job["event_id"], job["status"], job["evaluation_seq"]) == (
                body["event_id"],
                "committed",
                seq,
            )
            assert ledger["event_id"] == body["event_id"] and ledger["evaluation_seq"] == seq
            assert job["input"] == ledger["input"] == body
            assert job["input_hash"] == ledger["input_hash"] == canonical_sha256(body)
            assert (
                job["lease_until"] is None and job["lease_owner"] is None and job["reason"] is None
            )
            receipt = owner.get(url + "/inbox/" + body["event_id"]).json()
            replay = owner.post(url + "/inbox", json=body)
            assert replay.status_code == 200 and replay.json() == receipt
            assert (receipt["status"], receipt["ordinal"], receipt["evaluation_seq"]) == (
                "committed",
                seq,
                seq,
            )
            if seq == 1:
                assert receipt == first_receipt
        expected_refs = {
            o["observation_id"]: canonical_sha256(o)
            for body in bodies
            for o in body["observations"]
        }
        assert {
            r["observation_id"]: r["content_hash"] for r in final["observation_refs"]
        } == expected_refs
        assert all(
            not final[t]
            for t in (
                "intents",
                "stop_audit",
                "clock_schedules",
                "refresh_generations",
                "refresh_snapshots",
            )
        )
        with worker(case + "-inbox-final-idle") as proc:
            _finish_inbox_worker(proc, "idle")
        assert snapshot() == final and _inbox_app_pin(app, run_id) == pin

    if after_commit:
        with _hold_inbox_after_commit(worker, case + "-before-report") as pid:
            # A different connection sees the final state while the CLI is
            # still alive at the barrier. No lease is expired or overwritten.
            head_done = snapshot()
            assert {t for t in queued if queued[t] != head_done[t]} == {
                "runs",
                "evaluations",
                "event_inbox",
                "observation_refs",
            }
            first_job, head, tail = inbox_rows(head_done)
            queued_first, _, queued_tail = inbox_rows(queued)
            assert first_job == queued_first and tail == queued_tail
            assert (head["ordinal"], head["event_id"], head["status"], head["evaluation_seq"]) == (
                2,
                bodies[1]["event_id"],
                "committed",
                2,
            )
            assert head["fence"] == 2 and head["lease_owner"] is head["lease_until"] is None
            assert head["finished_at"] is not None and head["reason"] is None
            first_eval, recovered = sorted(
                head_done["evaluations"], key=lambda r: r["evaluation_seq"]
            )
            assert [first_eval] == committed_first["evaluations"]
            assert recovered["event_id"] == head["event_id"] and recovered["evaluation_seq"] == 2
            assert recovered["input"] == head["input"] == bodies[1]
            assert recovered["input_hash"] == head["input_hash"] == canonical_sha256(bodies[1])
            assert recovered["result"]["nodes"]["out"]["effective"] == "FALSE"
            assert head_done["runs"][0]["evaluation_seq"] == 2
            assert head_done["runs"][0]["state"] == recovered["result"]["state"]
            assert {
                r["observation_id"]: r["content_hash"] for r in head_done["observation_refs"]
            } == {
                o["observation_id"]: canonical_sha256(o)
                for body in bodies[:2]
                for o in body["observations"]
            }
            assert _inbox_app_pin(app, run_id) == pin

        # Retrying the exact owner request after the unreported success must
        # return the existing terminal receipt, not reclaim or requeue #2.
        assert snapshot() == head_done and _inbox_app_pin(app, run_id) == pin
        receipt = owner.get(url + "/inbox/" + head["event_id"])
        retry = owner.post(url + "/inbox", json=bodies[1])
        assert receipt.status_code == retry.status_code == 200
        confirmed = receipt.json()
        assert confirmed == retry.json()
        assert (confirmed["status"], confirmed["ordinal"], confirmed["evaluation_seq"]) == (
            "committed",
            2,
            2,
        )
        assert snapshot() == head_done and _inbox_app_pin(app, run_id) == pin
        finish_sequence(head_done, recovered)
        print(
            "S179-physical:",
            f"self-exited-before-cli-report={pid}",
            f"durable-head-fence={head['fence']}",
            f"committed-head-result-sha256={canonical_sha256(recovered['result'])}",
        )
        return

    head_done, recovered = _recover_inbox_before_commit(
        app, dry, worker, snapshot, queued, case=case, ordinal=2
    )
    finish_sequence(head_done, recovered)


@pytest.mark.integration
@pytest.mark.parametrize(
    "scenario",
    [
        "fifo_recovery",
        "absolute_expiry_completion",
        "refresh_interrupt_precedence",
        "refresh_uncertain_stop",
        "activation_generation_fence",
        "cold_process_generation_recovery",
        "cold_process_generation_after_commit",
        "cold_process_recovery",
        "cold_process_after_commit",
    ],
)
def test_inbox_fifo_recovery_and_refresh(monkeypatch, scenario):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db):
            user = db + "_runtime"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app, dry = dsn("autoaxe_app"), dsn("autoaxe_dry_run")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_DRY_RUN_RUNTIME_DSN", dry)
        monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", ORIGIN)
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (OWNER, OTHER):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'strategy_editor',%s::jsonb)",
                    (subject, SCOPES),
                )
        with psycopg.connect(app) as conn:
            sessions = {
                s: create_session(conn, s, ISSUER, datetime.now(UTC) + timedelta(hours=1))
                for s in (OWNER, OTHER)
            }

        def client(subject):
            c = TestClient(create_app(), base_url=ORIGIN)
            sid, csrf = sessions[subject]
            c.cookies.set("__Host-autoaxe-sid", sid)
            c.cookies.set("__Host-autoaxe-csrf", csrf)
            c.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})
            return c

        with client(OWNER) as owner, client(OTHER) as other:
            if scenario == "absolute_expiry_completion":
                assert_absolute_expiry_completion(owner, app, dry)
                return
            if scenario == "refresh_interrupt_precedence":
                assert_queued_refresh_interrupt_precedence(owner, app, dry)
                return
            if scenario == "refresh_uncertain_stop":
                assert_queued_refresh_interrupt_precedence(owner, app, dry, include_unknown=True)
                return
            if scenario in {
                "activation_generation_fence",
                "cold_process_generation_recovery",
                "cold_process_generation_after_commit",
            }:
                assert_inbox_activation_generation_fence(
                    owner,
                    app,
                    dry,
                    cold_process=scenario == "cold_process_generation_recovery",
                    after_commit=scenario == "cold_process_generation_after_commit",
                )
                return
            if scenario in {"cold_process_recovery", "cold_process_after_commit"}:
                assert_inbox_cold_process_recovery(
                    owner, app, dry, after_commit=scenario == "cold_process_after_commit"
                )
                return
            graph = Graph.model_validate(graph_data())
            assert (
                owner.put(
                    ROOT + "/workflows/" + graph.workflow_id,
                    json={"expected_version": 0, "definition": graph.model_dump(mode="json")},
                ).status_code
                == 200
            )

            def start(run_id):
                assert (
                    owner.post(
                        ROOT + "/dry-runs",
                        json={
                            "run_id": run_id,
                            "workflow_id": graph.workflow_id,
                            "workflow_version": 1,
                            "approval_hash": graph.approval_hash(),
                        },
                    ).status_code
                    == 200
                )
                return ROOT + "/dry-runs/" + run_id

            url = start("queue-run")
            first = event(0).model_dump(mode="json")
            second = event(1, signal="0").model_dump(mode="json")
            assert (
                owner.post(url + "/inbox", json=first, headers={"X-CSRF-Token": "bad"}).status_code
                == 403
            )
            assert owner.post(url + "/inbox", json=first).json()["status"] == "queued"
            assert owner.post(url + "/inbox", json=first).json()["ordinal"] == 1
            assert owner.post(url + "/inbox", json=second).json()["ordinal"] == 2
            assert (
                owner.post(
                    url + "/inbox", json=event(0, signal="0").model_dump(mode="json")
                ).status_code
                == 409
            )
            assert owner.post(url + "/evaluate", json=first).status_code == 409
            assert owner.post(url + "/clock").status_code == 409
            assert other.get(url + "/inbox").status_code == 404

            def claim(i):
                with psycopg.connect(dry) as conn:
                    return inbox.claim(conn, f"worker-{i}", lease_seconds=2)

            with ThreadPoolExecutor(max_workers=2) as pool:
                leases = list(pool.map(claim, (1, 2)))
            assert sum(x is not None for x in leases) == 1
            old = next(x for x in leases if x is not None)
            assert old.event_id == "e0"
            overview = owner.get(ROOT + "/dry-runs").json()
            assert overview["active_definitions"] == 1 and overview["active_runs"] == 1
            assert overview["data"][0]["status"] == "RUNNING"
            assert other.get(ROOT + "/dry-runs").json()["data"] == []
            time.sleep(2.1)
            with psycopg.connect(dry) as conn:
                replacement = inbox.claim(conn, "replacement")
            assert replacement and replacement.event_id == "e0" and replacement.fence > old.fence
            with psycopg.connect(dry) as conn, pytest.raises(store.InboxLeaseLost):
                inbox.consume(conn, old, authorized=True)
            with psycopg.connect(app) as c:
                assert store.check_worker_authority(
                    c,
                    replacement.owner,
                    replacement.run_id,
                    replacement.digest,
                    replacement.auth_version,
                )
                with psycopg.connect(dry) as conn:
                    assert inbox.consume(conn, replacement, authorized=True).evaluation_seq == 1
            assert owner.get(url).json()["pending"]
            assert run_once(app, dry, "worker-next") == "committed"
            assert owner.get(url).json()["evaluation_seq"] == 2
            assert not owner.get(url).json()["pending"]
            assert (
                owner.post(url + "/inbox", json=event(2).model_dump(mode="json")).status_code == 200
            )
            assert run_once(app, dry, "worker-next") == "committed"
            generation = owner.get(url).json()["pending"]["intent"]["generation"]
            body = {"status": "completed", "event": event(3).model_dump(mode="json")}
            refresh_url = url + "/inbox-refresh/" + generation
            assert owner.post(refresh_url, json=body).json()["status"] == "queued"
            with psycopg.connect(dry) as conn:
                assert conn.execute(
                    "SELECT count(*) FROM workflow.refresh_snapshots WHERE run_id='queue-run'"
                ).fetchone() == (1,)
                assert conn.execute("SELECT count(*) FROM workflow.intents").fetchone() == (0,)
            process = subprocess.run(
                [sys.executable, "-m", "autoaxe.entrypoints.workflow_inbox_cli", "--once"],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            assert process.returncode == 0, process.stderr
            assert process.stdout.strip() == "inbox worker: committed"
            assert owner.post(refresh_url, json=body).json()["status"] == "committed"
            assert len(owner.get(url).json()["emitted"]) == 1
            page = owner.get(url + "/inbox?limit=2").json()
            assert len(page["data"]) == 2 and page["next_cursor"] == 2
            assert owner.get(url + "/inbox/e3").json()["evaluation_seq"] == 4
            with psycopg.connect(dry) as conn:
                assert conn.execute("SELECT count(*) FROM workflow.intents").fetchone() == (1,)
                assert conn.execute("SELECT count(*) FROM workflow.evaluations").fetchone() == (4,)
                with pytest.raises(InsufficientPrivilege):
                    conn.execute("UPDATE workflow.event_inbox SET input=input WHERE false")
            bad = start("reject-run")
            assert owner.post(bad + "/inbox", json=first).status_code == 200
            assert run_once(app, dry, "worker-next") == "committed"
            collision = event(1, stamp=0, signal="0").model_dump(mode="json")
            assert owner.post(bad + "/inbox", json=collision).status_code == 200
            assert run_once(app, dry, "worker-next") == "rejected"
            assert owner.get(bad + "/inbox/e1").json()["reason"] == "evaluation_rejected"
            assert owner.get(bad).json()["evaluation_seq"] == 1
            assert (
                owner.post(
                    bad + "/inbox", json=event(2, signal="0").model_dump(mode="json")
                ).status_code
                == 200
            )
            assert run_once(app, dry, "worker-next") == "committed"
            stopped = start("stopped-queue")
            assert owner.post(stopped + "/inbox", json=first).status_code == 200
            assert owner.post(stopped + "/inbox", json=second).status_code == 200
            with psycopg.connect(dry) as conn:
                lease = inbox.claim(conn, "stop-race")
            assert lease and lease.run_id == "stopped-queue"
            assert owner.post(stopped + "/stop").json()["stopped"]
            with psycopg.connect(dry) as conn, pytest.raises(store.InboxLeaseLost):
                inbox.consume(conn, lease, authorized=True)
            assert [r["status"] for r in owner.get(stopped + "/inbox").json()["data"]] == [
                "canceled",
                "canceled",
            ]
            revoked = start("revoked-queue")
            assert owner.post(revoked + "/inbox", json=first).status_code == 200
            with psycopg.connect(admin, dbname="autoaxe_app") as conn:
                conn.execute(
                    "UPDATE identity.user_grants SET auth_version=auth_version+1 "
                    "WHERE subject_ref=%s",
                    (OWNER,),
                )
            assert run_once(app, dry, "revoked") == "rejected"
            with psycopg.connect(dry) as conn:
                assert conn.execute(
                    "SELECT status,reason FROM workflow.event_inbox WHERE run_id='revoked-queue'"
                ).fetchone() == ("rejected", "authority_changed")
                assert conn.execute("SELECT count(*) FROM workflow.intents").fetchone() == (1,)

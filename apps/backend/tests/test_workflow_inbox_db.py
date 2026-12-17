"""Actual PG17 durable queue, committed refresh input, FIFO and crash fencing."""

import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.errors import InsufficientPrivilege
from test_workflow_activations import activation_graph
from test_workflow_core import NOW, edge, event, graph_data, node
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


def assert_queued_refresh_interrupt_precedence(owner, app, dry):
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
    for halt, interrupts in (("0", False), ("1", True)):
        run_id = "inbox-completion-" + ("interrupt" if interrupts else "control")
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

        at_cut = event(10, halt=halt)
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
        if interrupts:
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
        assert result["source_quality_ok"] is True and result["nodes"]["c"]["effective"] == "TRUE"
        truth = "TRUE" if interrupts else "FALSE"
        assert result["nodes"]["stop"]["raw"] == result["nodes"]["stop"]["effective"] == truth
        assert result["nodes"]["stop-c"]["input_refs"] == ["halt-10"]
        reason = "stop_gate" if interrupts else "dry_run_intent"
        assert result["nodes"]["intent"]["reason"] == reason
        assert result["nodes"]["intent"]["effective"] == ("SKIPPED" if interrupts else "TRUE")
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
                "status": "canceled" if interrupts else "completed",
                "reason": reason,
                "finished_seq": 2,
            }
        ]
        count = int(not interrupts)
        assert len(done["intents"]) == len(state["emitted"]) == len(result["new_intents"]) == count
        assert len(done["stop_audit"]) == int(interrupts)
        if interrupts:
            assert done["stop_audit"][0]["reason"] == "interrupt"
        else:
            [intent] = result["new_intents"]
            assert intent["mode"] == "DRY_RUN" and intent["external_order_allowed"] is False
            assert (
                intent["refresh_generation"] == gen
                and intent["activation_id"] == activation["activation_id"]
            )
            assert intent["action_ordinal"] == 0 and done["intents"][0]["payload"] == intent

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
        if suffix is not None:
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
        assert run_once(app, dry, "paired-completion-repeat") == "idle"
        assert durable(run_id) == done

    control, interrupt = frames
    assert control == {
        **interrupt,
        "observations": [
            {**o, "value": "0"} if o["series_id"] == "halt" else o
            for o in interrupt["observations"]
        ],
    }


@pytest.mark.integration
@pytest.mark.parametrize(
    "scenario", ["fifo_recovery", "absolute_expiry_completion", "refresh_interrupt_precedence"]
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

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


@pytest.mark.integration
@pytest.mark.parametrize("scenario", ["fifo_recovery", "absolute_expiry_completion"])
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

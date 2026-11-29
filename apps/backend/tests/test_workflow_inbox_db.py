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
from psycopg.errors import InsufficientPrivilege
from test_workflow_core import event, graph_data
from test_workflow_db import IMAGE, ISSUER, ORIGIN, OTHER, OWNER, ROOT, SCOPES
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.workflow_inbox_cli import run_once
from autoaxe.infrastructure import workflow_inbox as inbox
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.sessions import create_session


@pytest.mark.integration
def test_inbox_fifo_recovery_and_refresh(monkeypatch):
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

"""Actual PG17, separate control/mode roles, authenticated fixture API."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.errors import InsufficientPrivilege
from test_workflow_core import (
    child_graph,
    edge,
    event,
    graph_data,
    group_definition,
    group_inputs,
    node,
)
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.sessions import create_session, revoke

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
ORIGIN = "https://autoaxe.example.test"
ISSUER = "https://idp.example.test/realms/fixture"
OWNER = ISSUER + "|owner"
OTHER = ISSUER + "|other"
VIEWER = ISSUER + "|viewer"
SCOPES = '["groups:read","groups:write","workflows:read","workflows:write","workflows:run"]'
ROOT = "/api/v1/strategy"


@pytest.mark.integration
def test_phase3_versioned_registry_and_durable_dry_run(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role):
            user = db + "_" + role
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app = dsn("autoaxe_app", "runtime")
        dry = dsn("autoaxe_dry_run", "runtime")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_DRY_RUN_RUNTIME_DSN", dry)
        monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", ORIGIN)
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            for owner, role in [
                (OWNER, "strategy_editor"),
                (OTHER, "strategy_editor"),
                (VIEWER, "viewer"),
            ]:
                c.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,%s,%s::jsonb)",
                    (owner, role, SCOPES),
                )
        with psycopg.connect(app) as c:
            sessions = {
                owner: create_session(c, owner, ISSUER, datetime.now(UTC) + timedelta(hours=1))
                for owner in (OWNER, OTHER, VIEWER)
            }

        def client(owner):
            c = TestClient(create_app(), base_url=ORIGIN)
            sid, csrf = sessions[owner]
            c.cookies.set("__Host-autoaxe-sid", sid)
            c.cookies.set("__Host-autoaxe-csrf", csrf)
            c.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})
            return c

        owner, other, viewer = client(OWNER), client(OTHER), client(VIEWER)
        group = group_definition()
        raw = group.model_dump(mode="json")
        url = ROOT + "/groups/" + group.group_id
        body = {"expected_version": 0, "definition": raw}
        assert TestClient(create_app(), base_url=ORIGIN).get(ROOT + "/groups").status_code == 401
        assert viewer.put(url, json=body).status_code == 403
        assert (
            owner.put(
                url, json=body, headers={"Origin": "https://foreign.example.test"}
            ).status_code
            == 403
        )
        assert owner.put(url, json=body, headers={"X-CSRF-Token": "wrong"}).status_code == 403
        assert owner.put(url, json=body).status_code == 200
        assert owner.put(url, json=body).json()["checksum"] == group.checksum()
        assert other.get(url).status_code == 404
        assert other.get(ROOT + "/groups").json()["data"] == []
        assert other.put(url, json=body).status_code == 409
        assert owner.get(ROOT + "/groups?search=Five").json()["data"][0]["data"]["version"] == 1
        assert owner.get(ROOT + "/groups?search=missing").json()["data"] == []
        assert (
            owner.put(url, json={**body, "definition": {**raw, "name": "different"}}).status_code
            == 409
        )
        policy, samples = group_inputs(group)
        metric = owner.post(
            url + "/aggregate",
            json={
                "version": 1,
                "policy": policy.model_dump(mode="json"),
                "samples": [s.model_dump(mode="json") for s in samples],
            },
        )
        assert metric.status_code == 200 and metric.json()["metrics"]["GROUP_AVG_RETURN"] == "1"
        revised = {**raw, "version": 2, "name": "Five stocks v2"}
        assert (
            owner.put(url, json={"expected_version": 1, "definition": revised}).status_code == 200
        )
        assert owner.get(url + "?version=1").json()["data"]["name"] == group.name
        child = child_graph()
        child_url = ROOT + "/workflows/" + child.workflow_id
        assert (
            owner.put(
                child_url, json={"expected_version": 0, "definition": child.model_dump(mode="json")}
            ).status_code
            == 200
        )
        # An immutable saved workflow pins the old group version, not its latest.
        definition = graph_data()
        definition["nodes"] += [
            node(
                "g",
                "group_condition",
                group_id=group.group_id,
                group_version=1,
                group_checksum=group.checksum(),
                policy_checksum=policy.checksum(),
                metric="GROUP_AVG_RETURN",
                threshold="1",
            ),
            node("r", "condition_result"),
        ]
        definition["edges"] += [edge("g", "r")]
        definition["nodes"] += [
            node(
                "child",
                "workflow_condition",
                workflow_id=child.workflow_id,
                workflow_version=1,
                approval_hash=child.approval_hash(),
            ),
            node("child-result", "condition_result"),
        ]
        definition["edges"] += [edge("child", "child-result")]
        graph = Graph.model_validate(definition)
        wf_url = ROOT + "/workflows/" + graph.workflow_id
        wf_body = {"expected_version": 0, "definition": graph.model_dump(mode="json")}
        assert owner.put(wf_url, json=wf_body).status_code == 200
        assert owner.delete(child_url + "?expected_version=1").status_code == 409
        assert owner.delete(url + "?expected_version=2").status_code == 409
        assert other.get(wf_url).status_code == 404
        start = {
            "run_id": "fixture-run",
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": graph.approval_hash(),
        }
        assert (
            owner.post(ROOT + "/dry-runs", json={**start, "approval_hash": "0" * 64}).status_code
            == 409
        )
        # Simulate a crash after control reservation but before the mode import.
        with psycopg.connect(app) as c:
            reserved = store.reserve_run(
                c, OWNER, "fixture-run", graph.workflow_id, 1, graph.approval_hash()
            )
        assert reserved.groups == (group,)
        assert reserved.children == (child,)
        assert owner.get(ROOT + "/dry-runs/fixture-run").status_code == 404
        assert owner.delete(wf_url + "?expected_version=1").status_code == 409
        assert owner.post(ROOT + "/dry-runs", json=start).status_code == 200
        assert owner.post(ROOT + "/dry-runs", json=start).json()["evaluation_seq"] == 0
        assert other.get(ROOT + "/dry-runs/fixture-run").status_code == 404

        def frame(i, refresh=None):
            e = event(i, refresh=refresh).model_dump(mode="json")
            at = event(i).evaluation_at
            e["groups"] = [
                {
                    "group_id": group.group_id,
                    "version": 1,
                    "policy": policy.model_copy(update={"as_of": at}).model_dump(mode="json"),
                    "samples": [s.model_dump(mode="json") for s in samples],
                }
            ]
            return e

        run_url = ROOT + "/dry-runs/fixture-run"
        first = owner.post(run_url + "/evaluate", json=frame(0))
        assert first.status_code == 200, first.json()
        result = first.json()
        assert result["nodes"]["child-result"]["effective"] == "TRUE"
        assert len(result["refresh_requests"]) == 1 and result["new_intents"] == []
        assert owner.post(run_url + "/evaluate", json=frame(0)).json() == result
        altered = frame(0)
        altered["observations"][0]["value"] = "9"
        assert owner.post(run_url + "/evaluate", json=altered).status_code == 409
        ack = {"generation": result["refresh_requests"][0]["generation"], "status": "completed"}
        second = frame(1, refresh=ack)

        # Independent HTTP workers racing the same event share the durable row lock.
        def post_same(_):
            with client(OWNER) as c:
                r = c.post(run_url + "/evaluate", json=second)
                return r.status_code, r.json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(post_same, range(2)))
        assert replies[0] == replies[1] and replies[0][0] == 200
        assert len(replies[0][1]["new_intents"]) == 1
        assert owner.get(run_url).json()["evaluation_seq"] == 2
        assert owner.get(run_url + "/evaluations?limit=1").json()["next_cursor"] == 1
        with psycopg.connect(dry) as c:
            assert c.execute("SELECT count(*) FROM workflow.intents").fetchone() == (1,)
            assert c.execute("SELECT count(*) FROM workflow.evaluations").fetchone() == (2,)
        with psycopg.connect(app) as c:
            with pytest.raises(InsufficientPrivilege):
                c.execute("UPDATE control.stock_group_versions SET checksum=checksum WHERE false")
        with psycopg.connect(dsn("autoaxe_dry_run", "read")) as c:
            with pytest.raises(InsufficientPrivilege):
                c.execute("UPDATE workflow.runs SET stopped=true WHERE false")
        assert owner.post(run_url + "/stop").json()["stopped"] is True
        assert owner.post(run_url + "/evaluate", json=frame(2)).status_code == 409
        assert owner.post(run_url + "/evaluate", json=second).json() == replies[0][1]
        with psycopg.connect(app) as c:
            revoke(c, sessions[OWNER][0])
        assert owner.get(run_url).status_code == 401

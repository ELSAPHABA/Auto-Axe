"""Server draft reference lifecycle on a disposable PostgreSQL 17."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.errors import InsufficientPrivilege
from test_workflow_core import child_graph, edge, group_definition, group_inputs, node
from test_workflow_db import IMAGE, ISSUER, ORIGIN, OTHER, OWNER, ROOT, SCOPES
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.sessions import create_session


@pytest.mark.integration
def test_draft_reference_lifecycle(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")
        app = psycopg.conninfo.make_conninfo(
            **opts,
            dbname="autoaxe_app",
            user="autoaxe_app_runtime",
            password=passwords["autoaxe_app_runtime"],
        )
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", ORIGIN)
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            for who in (OWNER, OTHER):
                c.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'strategy_editor',%s::jsonb)",
                    (who, SCOPES),
                )
        with psycopg.connect(app) as c:
            sessions = {
                who: create_session(c, who, ISSUER, datetime.now(UTC) + timedelta(hours=1))
                for who in (OWNER, OTHER)
            }

        def client(who):
            c = TestClient(create_app(), base_url=ORIGIN)
            sid, csrf = sessions[who]
            c.cookies.set("__Host-autoaxe-sid", sid)
            c.cookies.set("__Host-autoaxe-csrf", csrf)
            c.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})
            return c

        owner, other = client(OWNER), client(OTHER)
        group = group_definition()
        policy, _ = group_inputs(group)
        child = child_graph()
        group_path = ROOT + "/groups/" + group.group_id
        child_path = ROOT + "/workflows/" + child.workflow_id
        assert (
            owner.put(
                group_path,
                json={
                    "expected_version": 0,
                    "definition": group.model_dump(mode="json"),
                },
            ).status_code
            == 200
        )
        assert (
            owner.put(
                child_path,
                json={
                    "expected_version": 0,
                    "definition": child.model_dump(mode="json"),
                },
            ).status_code
            == 200
        )
        graph = Graph.model_validate(
            {
                **child.model_dump(mode="json"),
                "workflow_id": "draft-parent",
                "nodes": [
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
                    node(
                        "sub",
                        "workflow_condition",
                        workflow_id=child.workflow_id,
                        workflow_version=1,
                        approval_hash=child.approval_hash(),
                    ),
                    node("and", "logic", operator="AND"),
                    node("out", "condition_result"),
                ],
                "edges": [edge("g", "and"), edge("sub", "and"), edge("and", "out")],
            }
        )
        path = ROOT + "/workflow-drafts/draft-1"
        body = {
            "expected_revision": 0,
            "base_version": 0,
            "definition": graph.model_dump(mode="json"),
        }
        assert owner.put(path, json=body, headers={"X-CSRF-Token": "wrong"}).status_code == 403
        created = owner.put(path, json=body)
        assert created.status_code == 200, created.text
        first = created.json()
        assert first["revision"] == 1 and first["execution_allowed"] is False
        assert owner.put(path, json=body).json() == first
        assert other.get(path).status_code == 404
        assert other.get(ROOT + "/workflow-drafts").json()["data"] == []
        assert other.put(path, json=body).status_code == 404
        assert owner.get(ROOT + "/workflows/draft-parent").status_code == 404
        assert owner.delete(group_path + "?expected_version=1").status_code == 409
        assert owner.delete(child_path + "?expected_version=1").status_code == 409
        refs = owner.get(child_path + "/references").json()
        assert refs["draft_incoming"][0]["node_id"] == "sub"
        assert refs["draft_incoming"][0]["draft_id"] == "draft-1"
        assert refs["versions"][0]["blocked"]
        updated = child.model_copy(update={"workflow_id": "draft-parent", "name": "No pins"})
        revision2 = {
            "expected_revision": 1,
            "base_version": 0,
            "definition": updated.model_dump(mode="json"),
        }

        # Concurrent updates cannot both replace the active pin set.
        def edit(name):
            with client(OWNER) as c:
                return c.put(
                    path,
                    json={
                        **revision2,
                        "definition": {
                            **revision2["definition"],
                            "name": name,
                        },
                    },
                ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(edit, ("one", "two"))) == [200, 409]
        assert owner.get(path).json()["revision"] == 2
        assert owner.delete(path + "?expected_revision=1").status_code == 409
        assert owner.delete(group_path + "?expected_version=1").status_code == 204
        assert owner.delete(child_path + "?expected_version=1").status_code == 204
        assert owner.delete(path + "?expected_revision=2").status_code == 204
        assert owner.delete(path + "?expected_revision=2").status_code == 204
        assert owner.get(path).json()["status"] == "closed"
        assert owner.get(ROOT + "/workflow-drafts").json()["data"] == []
        assert owner.put(path, json={**revision2, "expected_revision": 2}).status_code == 409
        with psycopg.connect(app) as c:
            assert c.execute(
                "SELECT count(*) FROM control.workflow_draft_revisions"
            ).fetchone() == (2,)
            assert c.execute(
                "SELECT count(*) FROM control.workflow_draft_child_refs"
            ).fetchone() == (1,)
            with pytest.raises(InsufficientPrivilege):
                c.execute("DELETE FROM control.workflow_draft_revisions WHERE false")

        # A draft editing a saved version pins that exact base until closed.
        base = child.model_copy(update={"workflow_id": "draft-base"})
        base_path = ROOT + "/workflows/draft-base"
        assert (
            owner.put(
                base_path,
                json={
                    "expected_version": 0,
                    "definition": base.model_dump(mode="json"),
                },
            ).status_code
            == 200
        )
        next_def = base.model_copy(update={"workflow_version": 2, "name": "Draft edit"})
        edit_path = ROOT + "/workflow-drafts/edit-base"
        assert (
            owner.put(
                edit_path,
                json={
                    "expected_revision": 0,
                    "base_version": 1,
                    "definition": next_def.model_dump(mode="json"),
                },
            ).status_code
            == 200
        )
        assert (
            owner.put(
                base_path,
                json={
                    "expected_version": 1,
                    "definition": next_def.model_dump(mode="json"),
                },
            ).status_code
            == 200
        )
        assert owner.delete(base_path + "/versions/1").status_code == 409
        assert owner.delete(base_path + "?expected_version=2").status_code == 409
        assert owner.delete(edit_path + "?expected_revision=1").status_code == 204
        assert owner.delete(base_path + "/versions/1").status_code == 204

        # New reference registration vs retirement uses the same registry lock.
        leaf = child.model_copy(update={"workflow_id": "draft-race-leaf"})
        leaf_path = ROOT + "/workflows/draft-race-leaf"
        assert (
            owner.put(
                leaf_path,
                json={
                    "expected_version": 0,
                    "definition": leaf.model_dump(mode="json"),
                },
            ).status_code
            == 200
        )
        parent = Graph.model_validate(
            {
                **graph.model_dump(mode="json"),
                "workflow_id": "draft-race-parent",
                "nodes": [
                    node(
                        "sub",
                        "workflow_condition",
                        workflow_id=leaf.workflow_id,
                        workflow_version=1,
                        approval_hash=leaf.approval_hash(),
                    ),
                    node("out", "condition_result"),
                ],
                "edges": [edge("sub", "out")],
            }
        )

        def race(operation):
            with client(OWNER) as c:
                if operation == "retire":
                    return c.delete(leaf_path + "?expected_version=1").status_code
                return c.put(
                    ROOT + "/workflow-drafts/draft-race",
                    json={
                        "expected_revision": 0,
                        "base_version": 0,
                        "definition": parent.model_dump(mode="json"),
                    },
                ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(race, ("register", "retire")))
        assert outcomes in ([200, 409], [404, 204]), outcomes

        # Old versions remain live pins through an entire nested chain, even
        # when every latest version has removed its references.
        def parent_of(id_, target):
            return Graph.model_validate(
                {
                    **child.model_dump(mode="json"),
                    "workflow_id": id_,
                    "nodes": [
                        node(
                            "sub",
                            "workflow_condition",
                            workflow_id=target.workflow_id,
                            workflow_version=target.workflow_version,
                            approval_hash=target.approval_hash(),
                        ),
                        node("out", "condition_result"),
                    ],
                    "edges": [edge("sub", "out")],
                }
            )

        leaf = child.model_copy(update={"workflow_id": "nested-leaf"})
        middle = parent_of("nested-middle", leaf)
        root = parent_of("nested-root", middle)

        def workflow_path(g):
            return ROOT + "/workflows/" + g.workflow_id

        for graph in (leaf, middle, root):
            path = workflow_path(graph)
            assert (
                owner.put(
                    path, json={"expected_version": 0, "definition": graph.model_dump(mode="json")}
                ).status_code
                == 200
            )
            revised = child.model_copy(
                update={"workflow_id": graph.workflow_id, "workflow_version": 2}
            )
            assert (
                owner.put(
                    path,
                    json={"expected_version": 1, "definition": revised.model_dump(mode="json")},
                ).status_code
                == 200
            )

        for graph in (leaf, middle):
            assert owner.delete(workflow_path(graph) + "/versions/1").status_code == 409
            assert owner.delete(workflow_path(graph) + "?expected_version=2").status_code == 409
        draft = parent_of("nested-draft-parent", root)
        draft_path = ROOT + "/workflow-drafts/nested-draft"
        root_archive = workflow_path(root) + "/versions/1"

        def archive_race(operation):
            with client(OWNER) as c:
                if operation == "archive":
                    return c.delete(root_archive).status_code
                return c.put(
                    draft_path,
                    json={
                        "expected_revision": 0,
                        "base_version": 0,
                        "definition": draft.model_dump(mode="json"),
                    },
                ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(archive_race, ("register", "archive")))
        assert outcomes in ([200, 409], [404, 204]), outcomes
        if outcomes[0] == 200:
            assert owner.delete(root_archive).status_code == 409
            assert owner.delete(draft_path + "?expected_revision=1").status_code == 204
            assert owner.delete(root_archive).status_code == 204
        # Archive only the referencing version; historical graph data remains
        # immutable. The latest version never silently releases an old pin.
        assert owner.delete(workflow_path(leaf) + "/versions/1").status_code == 409
        assert owner.delete(workflow_path(middle) + "/versions/1").status_code == 204
        assert owner.delete(workflow_path(leaf) + "/versions/1").status_code == 204
        assert owner.delete(workflow_path(leaf) + "?expected_version=2").status_code == 204
        refs = owner.get(workflow_path(leaf) + "/references").json()
        assert refs["incoming"][0]["workflow_id"] == middle.workflow_id
        assert refs["incoming"][0]["workflow_version"] == 1
        assert refs["incoming"][0]["active_pin"] is False

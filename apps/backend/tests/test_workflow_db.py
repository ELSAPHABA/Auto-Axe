"""Actual PG17, separate control/mode roles, authenticated fixture API."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.errors import InsufficientPrivilege, UniqueViolation
from test_equity_calendar_runtime_fixture import install_runtime_calendar_fixture
from test_workflow_activations import activation_graph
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

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import Evaluation, Graph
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
def test_phase3_versioned_registry_and_durable_dry_run(monkeypatch, tmp_path):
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
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", dsn("autoaxe_market", "read"))
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            for owner, role in [
                (OWNER, "strategy_editor"),
                (OTHER, "strategy_editor"),
                (VIEWER, "viewer"),
            ]:
                c.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,%s,%s::jsonb)",
                    (owner, role, SCOPES.replace("]", ',"indicators:read"]')),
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
        live = owner.get(run_url + "/live-view")
        assert live.status_code == 200
        assert live.json()["evaluation_seq"] == 1
        assert live.json()["approval_hash"] == graph.approval_hash()
        assert {row["node_id"] for row in live.json()["condition_summary"]} == {
            "c",
            "stop-c",
            "g",
            "child",
        }
        assert other.get(run_url + "/live-view").status_code == 404
        assert other.get(run_url + "/stream").status_code == 404
        assert result["nodes"]["child-result"]["effective"] == "TRUE"
        assert len(result["refresh_requests"]) == 1 and result["new_intents"] == []
        assert owner.post(run_url + "/evaluate", json=frame(0)).json() == result
        altered = frame(0)
        altered["observations"][0]["value"] = "9"
        assert owner.post(run_url + "/evaluate", json=altered).status_code == 409
        ack = {"generation": result["refresh_requests"][0]["generation"], "status": "completed"}
        second = frame(1, refresh=ack)
        assert owner.post(run_url + "/evaluate", json=second).status_code == 409
        refresh_url = run_url + "/refresh/" + ack["generation"]
        refresh_body = {"status": "completed", "event": frame(1)}

        # Independent HTTP workers racing the same event share the durable row lock.
        def post_same(_):
            with client(OWNER) as c:
                r = c.post(refresh_url, json=refresh_body)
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
            assert c.execute(
                "SELECT status,created_seq,finished_seq FROM workflow.refresh_generations"
            ).fetchone() == ("completed", 1, 2)
            assert c.execute("SELECT count(*) FROM workflow.refresh_snapshots").fetchone() == (1,)
        with psycopg.connect(app) as c:
            with pytest.raises(InsufficientPrivilege):
                c.execute("UPDATE control.stock_group_versions SET checksum=checksum WHERE false")
        with psycopg.connect(dsn("autoaxe_dry_run", "read")) as c:
            with pytest.raises(InsufficientPrivilege):
                c.execute("UPDATE workflow.runs SET stopped=true WHERE false")
        assert owner.post(run_url + "/stop").json()["stopped"] is True
        assert owner.post(run_url + "/evaluate", json=frame(2)).status_code == 409
        assert owner.post(refresh_url, json=refresh_body).json() == replies[0][1]

        # New run: stage commits separately, then Stop wins before consumption.
        assert (
            owner.post(ROOT + "/dry-runs", json={**start, "run_id": "stop-race"}).status_code == 200
        )
        race_url = ROOT + "/dry-runs/stop-race"
        r = owner.post(race_url + "/evaluate", json=frame(0)).json()
        generation = r["refresh_requests"][0]["generation"]
        with psycopg.connect(app) as c:
            digest = store.check_import(c, OWNER, "stop-race")
        with psycopg.connect(dry) as c:
            store.stage_fixture_refresh(
                c,
                OWNER,
                "stop-race",
                digest,
                generation,
                "completed",
                Evaluation.model_validate(frame(1)),
            )
        assert owner.post(race_url + "/stop").json()["stopped"] is True
        assert owner.post(race_url + "/refresh/" + generation, json=refresh_body).status_code == 409
        with psycopg.connect(dry) as c:
            assert c.execute(
                "SELECT count(*) FROM workflow.intents WHERE run_id='stop-race'"
            ).fetchone() == (0,)
            assert c.execute(
                "SELECT status,reason FROM workflow.refresh_generations WHERE run_id='stop-race'"
            ).fetchone() == ("canceled", "operator_stop")

        # Explicit opt-in repeat across a reviewed early-close boundary.
        repeated_data = graph_data()
        repeated_data["workflow_id"] = "repeat-wf"
        repeated_data["execution_policy"] = "repeat_per_cycle"
        repeated_data["risk"]["max_intents"] = 2
        repeated_graph = Graph.model_validate(repeated_data)
        assert (
            owner.put(
                ROOT + "/workflows/repeat-wf",
                json={"expected_version": 0, "definition": repeated_graph.model_dump(mode="json")},
            ).status_code
            == 200
        )
        assert (
            owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": "repeat-run",
                    "workflow_id": "repeat-wf",
                    "workflow_version": 1,
                    "approval_hash": repeated_graph.approval_hash(),
                },
            ).status_code
            == 200
        )
        repeat_url = ROOT + "/dry-runs/repeat-run"
        for epoch, offset in enumerate((0, 3 * 86400)):
            req = owner.post(repeat_url + "/evaluate", json=event(offset).model_dump(mode="json"))
            assert req.status_code == 200, req.json()
            generation = req.json()["refresh_requests"][0]["generation"]
            refreshed = owner.post(
                repeat_url + "/refresh/" + generation,
                json={"status": "completed", "event": event(offset + 1).model_dump(mode="json")},
            )
            assert refreshed.status_code == 200, refreshed.json()
            assert refreshed.json()["new_intents"][0]["reset_epoch"] == epoch
            if epoch == 0:
                boundary = owner.post(
                    repeat_url + "/evaluate", json=event(3 * 3600).model_dump(mode="json")
                )
                assert boundary.status_code == 200
                assert boundary.json()["state"]["reset_epoch"] == 1
                assert boundary.json()["state"]["memory"] == {}
        with psycopg.connect(dry) as c:
            rows = c.execute(
                "SELECT reset_epoch,intent_id FROM workflow.intents "
                "WHERE run_id='repeat-run' ORDER BY reset_epoch"
            ).fetchall()
            assert [r[0] for r in rows] == [0, 1] and rows[0][1] != rows[1][1]
            with pytest.raises(InsufficientPrivilege):
                c.execute("UPDATE workflow.refresh_snapshots SET input=input WHERE false")

        # Explicit repeat within an epoch; duplicate concurrent acknowledgements.
        activation = activation_graph().model_copy(update={"workflow_id": "activation-wf"})
        assert (
            owner.put(
                ROOT + "/workflows/activation-wf",
                json={"expected_version": 0, "definition": activation.model_dump(mode="json")},
            ).status_code
            == 200
        )
        assert (
            owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": "activation-run",
                    "workflow_id": activation.workflow_id,
                    "workflow_version": 1,
                    "approval_hash": activation.approval_hash(),
                },
            ).status_code
            == 200
        )
        activation_url = ROOT + "/dry-runs/activation-run"
        committed = []
        for offset in (0, 3):
            req = owner.post(
                activation_url + "/evaluate", json=event(offset).model_dump(mode="json")
            )
            assert req.status_code == 200, req.json()
            pending = req.json()["refresh_requests"][0]
            generation = pending["generation"]
            refresh_body = {
                "status": "completed",
                "event": event(offset + 1).model_dump(mode="json"),
            }

            def finish_activation(args):
                gen, body = args
                with client(OWNER) as c:
                    r = c.post(activation_url + "/refresh/" + gen, json=body)
                    return r.status_code, r.json()

            with ThreadPoolExecutor(max_workers=2) as pool:
                answers = list(pool.map(finish_activation, [(generation, refresh_body)] * 2))
            assert answers[0] == answers[1] and answers[0][0] == 200, answers
            intent = answers[0][1]["new_intents"][0]
            assert intent["activation_id"] == pending["activation_id"]
            assert intent["action_ordinal"] == intent["reset_epoch"] == 0
            committed.append(intent)
            if offset == 0:
                rearm = owner.post(
                    activation_url + "/evaluate",
                    json=event(2, signal="0").model_dump(mode="json"),
                )
                assert rearm.status_code == 200
                assert rearm.json()["state"]["action_activations"]["intent"]["armed"]
        assert committed[0]["activation_id"] != committed[1]["activation_id"]
        assert committed[0]["intent_id"] != committed[1]["intent_id"]
        with psycopg.connect(dry) as c:
            rows = c.execute(
                "SELECT activation_id,action_ordinal,payload_hash,payload FROM workflow.intents "
                "WHERE run_id='activation-run' ORDER BY evaluation_seq"
            ).fetchall()
            assert rows == [(i["activation_id"], 0, canonical_sha256(i), i) for i in committed]
            with pytest.raises(UniqueViolation), c.transaction():
                c.execute(
                    "INSERT INTO workflow.intents(run_id,intent_id,node_id,evaluation_seq,payload,"
                    "reset_epoch,activation_id,action_ordinal,payload_hash) "
                    "SELECT run_id,%s,node_id,evaluation_seq,payload,reset_epoch,activation_id,"
                    "action_ordinal,payload_hash FROM workflow.intents "
                    "WHERE run_id='activation-run' AND activation_id=%s",
                    ("a" * 64, committed[0]["activation_id"]),
                )

        # A two-group comparison reserves both immutable versions.
        bench = group.model_copy(update={"group_id": "fixture-benchmark", "name": "Benchmark"})
        bench_url = ROOT + "/groups/" + bench.group_id
        assert (
            owner.put(
                bench_url, json={"expected_version": 0, "definition": bench.model_dump(mode="json")}
            ).status_code
            == 200
        )
        pin = dict(
            group_id=group.group_id,
            group_version=1,
            group_checksum=group.checksum(),
            policy_checksum=policy.checksum(),
        )
        bench_pin = dict(
            group_id=bench.group_id,
            group_version=1,
            group_checksum=bench.checksum(),
            policy_checksum=policy.checksum(),
        )
        compare_data = {
            **graph_data(),
            "workflow_id": "compare-wf",
            "nodes": [
                node(
                    "g",
                    "group_comparison",
                    **pin,
                    benchmark=bench_pin,
                    metric="GROUP_AVG_RETURN",
                    threshold="1",
                ),
                node(
                    "members",
                    "group_member_condition",
                    **pin,
                    threshold="1",
                    aggregation="N_OF_M",
                    minimum=3,
                ),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("g", "both"), edge("members", "both"), edge("both", "out")],
        }
        compare_graph = Graph.model_validate(compare_data)
        compare_url = ROOT + "/workflows/compare-wf"
        invalid = compare_graph.model_dump(mode="json")
        invalid["nodes"][0]["config"]["benchmark"]["group_checksum"] = "0" * 64
        assert (
            owner.put(compare_url, json={"expected_version": 0, "definition": invalid}).status_code
            == 409
        )
        assert (
            owner.put(
                compare_url,
                json={"expected_version": 0, "definition": compare_graph.model_dump(mode="json")},
            ).status_code
            == 200
        )
        assert owner.delete(bench_url + "?expected_version=1").status_code == 409
        assert (
            owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": "compare-run",
                    "workflow_id": "compare-wf",
                    "workflow_version": 1,
                    "approval_hash": compare_graph.approval_hash(),
                },
            ).status_code
            == 200
        )
        compare_event = frame(0)
        compare_event["groups"].append(
            {
                **compare_event["groups"][0],
                "group_id": bench.group_id,
                "samples": [
                    {**s.model_dump(mode="json"), "price": "100", "observation_id": f"bench-p{i}"}
                    for i, s in enumerate(samples)
                ],
            }
        )
        compare_result = owner.post(ROOT + "/dry-runs/compare-run/evaluate", json=compare_event)
        assert compare_result.status_code == 200, compare_result.json()
        assert compare_result.json()["nodes"]["out"]["effective"] == "TRUE"
        assert compare_result.json()["nodes"]["g"]["value"] == "1"
        group_input = {
            "version": 1,
            "policy": policy.model_dump(mode="json"),
            "samples": [s.model_dump(mode="json") for s in samples],
            "benchmark": compare_event["groups"][1],
            "previous": {
                "group_id": group.group_id,
                "version": 1,
                "policy": policy.model_copy(
                    update={"as_of": policy.as_of - timedelta(seconds=30)}
                ).model_dump(mode="json"),
                "samples": [
                    s.model_copy(
                        update={
                            "price": "100",
                            "observation_id": f"old-p{i}",
                            "source_event_at": s.source_event_at - timedelta(seconds=30),
                            "available_at": s.available_at - timedelta(seconds=30),
                        }
                    ).model_dump(mode="json")
                    for i, s in enumerate(samples)
                ],
            },
        }
        derived = owner.post(url + "/aggregate", json=group_input)
        assert derived.status_code == 200, derived.json()
        assert derived.json()["metrics"]["GROUP_RETURN_SPEED"] == "2"
        assert derived.json()["metrics"]["GROUP_RELATIVE_RETURN"] == "1"
        assert (
            derived.json()["derived_inputs"]["GROUP_RELATIVE_RETURN"]["group_id"] == bench.group_id
        )
        assert other.post(url + "/aggregate", json=group_input).status_code == 404
        group_input["previous"]["samples"][0]["observation_id"] = samples[0].observation_id
        assert owner.post(url + "/aggregate", json=group_input).status_code == 422
        with psycopg.connect(app) as c:
            reservation = store.reserve_run(
                c, OWNER, "compare-run", "compare-wf", 1, compare_graph.approval_hash()
            )
            assert {g.group_id for g in reservation.groups} == {group.group_id, bench.group_id}
        with psycopg.connect(dry) as c:
            saved = c.execute(
                "SELECT state FROM workflow.runs WHERE run_id='compare-run'"
            ).fetchone()
            assert len(saved[0]["memory"]["members"]["members"]) == 5
            assert len(saved[0]["watermarks"]) == 10
        from test_workflow_switch import definition as switch_definition

        switch_graph = Graph.model_validate({**switch_definition(), "workflow_id": "switch-wf"})
        assert (
            owner.put(
                ROOT + "/workflows/switch-wf",
                json={"expected_version": 0, "definition": switch_graph.model_dump(mode="json")},
            ).status_code
            == 200
        )
        assert (
            owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": "switch-run",
                    "workflow_id": "switch-wf",
                    "workflow_version": 1,
                    "approval_hash": switch_graph.approval_hash(),
                },
            ).status_code
            == 200
        )
        switch_url = ROOT + "/dry-runs/switch-run"
        selected = owner.post(
            switch_url + "/evaluate", json=event(0, halt="1").model_dump(mode="json")
        )
        assert selected.status_code == 200
        assert selected.json()["nodes"]["switch"]["selected_port"] == "case_1"
        selected = owner.post(
            switch_url + "/evaluate", json=event(1, signal="0", halt="1").model_dump(mode="json")
        )
        assert selected.status_code == 200
        assert selected.json()["nodes"]["switch"]["selected_port"] == "case_2"
        history = owner.get(switch_url + "/evaluations").json()["data"]
        assert [r["nodes"]["switch"]["selected_port"] for r in history] == ["case_1", "case_2"]
        assert other.get(switch_url + "/evaluations").status_code == 404
        from test_workflow_loop import loop_graph

        loop_def = loop_graph(child).model_copy(update={"workflow_id": "loop-wf"})
        assert (
            owner.put(
                ROOT + "/workflows/loop-wf",
                json={"expected_version": 0, "definition": loop_def.model_dump(mode="json")},
            ).status_code
            == 200
        )
        assert (
            owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": "loop-run",
                    "workflow_id": "loop-wf",
                    "workflow_version": 1,
                    "approval_hash": loop_def.approval_hash(),
                },
            ).status_code
            == 200
        )
        loop_url = ROOT + "/dry-runs/loop-run"
        for offset, hits in ((0, 1), (1, 2)):
            r = owner.post(loop_url + "/evaluate", json=event(offset).model_dump(mode="json"))
            assert r.status_code == 200 and r.json()["nodes"]["loop"]["hits"] == hits
        assert r.json()["nodes"]["out"]["effective"] == "TRUE"
        with psycopg.connect(app) as c:
            assert c.execute(
                "SELECT child_id FROM control.workflow_references WHERE workflow_id='loop-wf'"
            ).fetchone() == (child.workflow_id,)

        # Migration preview cannot write a definition or change the source.
        from test_workflow_migration import fixture, request_for

        migration = request_for(fixture()).model_dump(mode="json")
        preview = owner.post(ROOT + "/workflow-migration", json=migration)
        assert preview.status_code == 200, preview.text
        assert preview.json()["status"] == "unsaved_fixture_draft"
        assert owner.get(ROOT + "/workflows/migrated-fixture").status_code == 404
        assert viewer.post(ROOT + "/workflow-migration", json=migration).status_code == 403

        # A retired historical parent version may release its references,
        # but never while a run reservation still pins it.
        leaf = Graph.model_validate({**child.model_dump(mode="json"), "workflow_id": "life-leaf"})
        parent = Graph.model_validate(
            {
                **child.model_dump(mode="json"),
                "workflow_id": "life-parent",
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
        leaf_url = ROOT + "/workflows/life-leaf"
        parent_url = ROOT + "/workflows/life-parent"
        for g, u in ((leaf, leaf_url), (parent, parent_url)):
            assert (
                owner.put(
                    u, json={"expected_version": 0, "definition": g.model_dump(mode="json")}
                ).status_code
                == 200
            )
        references = owner.get(leaf_url + "/references").json()
        assert references["incoming"][0]["node_id"] == "sub"
        assert references["incoming"][0]["active_pin"] is True
        assert other.get(leaf_url + "/references").status_code == 404
        revised_parent = Graph.model_validate(
            {
                **leaf.model_dump(mode="json"),
                "workflow_id": "life-parent",
                "workflow_version": 2,
            }
        )
        assert (
            owner.put(
                parent_url,
                json={"expected_version": 1, "definition": revised_parent.model_dump(mode="json")},
            ).status_code
            == 200
        )
        assert owner.delete(parent_url + "/versions/2").status_code == 409
        life_start = {
            "run_id": "life-run",
            "workflow_id": "life-parent",
            "workflow_version": 1,
            "approval_hash": parent.approval_hash(),
        }
        with psycopg.connect(app) as c:
            pending = store.reserve_run(
                c, OWNER, "life-run", "life-parent", 1, parent.approval_hash()
            )
        assert owner.delete(parent_url + "/versions/1").status_code == 409
        # Crash after mode commit, before ack. Cannot release or recreate.
        with psycopg.connect(dry) as c:
            store.import_run(c, OWNER, "life-run", pending)
        reservation_url = ROOT + "/run-reservations/life-run"
        assert owner.post(reservation_url + "/release").status_code == 409
        assert other.post(reservation_url + "/recover").status_code == 404
        assert owner.post(reservation_url + "/recover").json()["status"] == "imported"
        assert owner.post(reservation_url + "/release").status_code == 409
        life_url = ROOT + "/dry-runs/life-run"
        assert (
            owner.post(life_url + "/evaluate", json=event(0).model_dump(mode="json")).status_code
            == 200
        )
        assert owner.post(life_url + "/stop").status_code == 200
        assert owner.post(reservation_url + "/release").json()["status"] == "released"
        assert owner.post(reservation_url + "/release").json()["status"] == "released"
        assert owner.post(ROOT + "/dry-runs", json=life_start).status_code == 409
        assert (
            owner.post(life_url + "/evaluate", json=event(1).model_dump(mode="json")).status_code
            == 409
        )
        assert owner.delete(parent_url + "/versions/1").status_code == 204
        assert owner.delete(parent_url + "/versions/1").status_code == 204
        assert owner.delete(leaf_url + "?expected_version=1").status_code == 204
        assert owner.get(leaf_url + "/references").json()["incoming"][0]["active_pin"] is False
        assert (
            owner.get(life_url + "/detail").json()["definition"]["approval_hash"]
            == parent.approval_hash()
        )
        assert (
            owner.get(life_url + "/evaluations").json()["data"][0]["state"]["evaluation_seq"] == 1
        )
        assert (
            owner.post(
                ROOT + "/dry-runs", json={**life_start, "run_id": "new-old-version"}
            ).status_code
            == 404
        )
        # A reservation without a mode row can be explicitly abandoned.
        abandoned = {
            **life_start,
            "run_id": "abandoned-run",
            "workflow_version": 2,
            "approval_hash": revised_parent.approval_hash(),
        }
        with psycopg.connect(app) as c:
            store.reserve_run(
                c, OWNER, "abandoned-run", "life-parent", 2, revised_parent.approval_hash()
            )
        abandoned_url = ROOT + "/run-reservations/abandoned-run"
        assert owner.post(abandoned_url + "/release").json()["status"] == "abandoned"
        assert owner.post(abandoned_url + "/recover").status_code == 409
        assert owner.post(ROOT + "/dry-runs", json=abandoned).status_code == 409
        # Concurrent recovery vs release must choose exactly one outcome.
        with psycopg.connect(app) as c:
            store.reserve_run(
                c, OWNER, "race-run", "life-parent", 2, revised_parent.approval_hash()
            )
        race_url = ROOT + "/run-reservations/race-run"

        def race_action(action):
            with client(OWNER) as session:
                return session.post(race_url + "/" + action).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(race_action, ("recover", "release")))
        assert sorted(outcomes) == [200, 409]
        if outcomes[0] == 200:
            assert owner.post(ROOT + "/dry-runs/race-run/stop").status_code == 200
            assert owner.post(race_url + "/release").json()["status"] == "released"
        else:
            with psycopg.connect(dry) as c:
                assert (
                    c.execute("SELECT 1 FROM workflow.runs WHERE run_id='race-run'").fetchone()
                    is None
                )
        assert owner.delete(parent_url + "?expected_version=2").status_code == 204
        with psycopg.connect(dry) as c:
            assert (
                c.execute("SELECT 1 FROM workflow.runs WHERE run_id='abandoned-run'").fetchone()
                is None
            )
        assert other.get(ROOT + "/run-reservations").json()["data"] == []
        assert owner.get(ROOT + "/run-reservations?limit=1").json()["next_cursor"] is not None
        # Market preview reads committed, permission-pinned scalar inputs only.
        # These grants and observations exist solely in this disposable PG17.
        from autoaxe.domain.equity_samples import history_candidates
        from autoaxe.domain.market import Candidate
        from autoaxe.domain.stock_groups import StockGroup
        from autoaxe.infrastructure.market_store import ingest, set_permission

        market_graph = Graph.model_validate(
            {
                **child.model_dump(mode="json"),
                # Captures use the real database clock, unlike the fixed 2026 events.
                "reset_policy": {
                    **child.reset_policy.model_dump(mode="json"),
                    "calendar_version": XNYS_VERSION,
                },
                "workflow_id": "market-preview",
                "nodes": [
                    node(
                        "c",
                        "indicator",
                        series_id="UST_10Y",
                        unit="percent",
                        threshold="4",
                        freshness_seconds=300,
                    ),
                    node("out", "condition_result"),
                ],
                "edges": [edge("c", "out")],
            }
        )
        assert (
            owner.put(
                ROOT + "/workflows/market-preview",
                json={"expected_version": 0, "definition": market_graph.model_dump(mode="json")},
            ).status_code
            == 200
        )
        assert (
            owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": "market-preview-run",
                    "workflow_id": market_graph.workflow_id,
                    "workflow_version": 1,
                    "approval_hash": market_graph.approval_hash(),
                },
            ).status_code
            == 200
        )
        preview_url = ROOT + "/dry-runs/market-preview-run/market-preview"
        assert other.get(preview_url).status_code == 401
        assert owner.get(preview_url).json()["points"][0]["status"] == "denied"
        daily_group = StockGroup.model_validate(
            {
                "group_id": "daily-market",
                "version": 1,
                "name": "Daily market",
                "members": [
                    {
                        "instrument_id": "XNAS:NVDA:equity",
                        "exchange": "XNAS",
                        "instrument_type": "equity",
                    },
                    {"instrument_id": "ARCX:QLD:etf", "exchange": "ARCX", "instrument_type": "etf"},
                ],
            }
        )
        daily_url = ROOT + "/groups/daily-market"
        assert (
            owner.put(
                daily_url,
                json={
                    "expected_version": 0,
                    "definition": daily_group.model_dump(mode="json"),
                },
            ).status_code
            == 200
        )
        # Actual runtime clock may have advanced beyond the historical bar seed.
        # Use the scoped synthetic reviewed manifest, not a relaxed calendar gate.
        install_runtime_calendar_fixture(tmp_path, monkeypatch)
        daily_path = daily_url + "/daily-market-preview"
        params = {"version": 1, "current_session": "2026-11-25", "baseline_session": "2026-11-24"}
        assert other.get(daily_path, params=params).status_code == 401
        denied = owner.get(daily_path, params=params)
        assert denied.status_code == 200, denied.text
        assert denied.json()["quality"] == "UNKNOWN" and not denied.json()["pairs"]
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c,
                "yfinance",
                approved=True,
                evidence="disposable-fixture-only",
                fetch=True,
                storage=True,
                trading=True,
            )
        from dataclasses import replace

        with psycopg.connect(dsn("autoaxe_market", "runtime")) as c:
            stamp = datetime.now(UTC) - timedelta(seconds=1)
            bars = {}
            for symbol, values in (("NVDA", ("100", "102")), ("QLD", ("50", "49"))):
                rows = [
                    {
                        "session_at": datetime(2026, 11, day, 15, tzinfo=UTC),
                        "open": v,
                        "high": v,
                        "low": v,
                        "close": v,
                        "volume": "1000",
                        "provider_final": True,
                        "adjustment_generation": "fixture-generation",
                        "provider_final_evidence": "fixture-reviewed",
                    }
                    for day, v in zip((24, 25), values, strict=True)
                ]
                for bar in history_candidates(symbol, rows, stamp):
                    from autoaxe.infrastructure.market_store import gate

                    bar = replace(
                        bar,
                        metadata={
                            **bar.metadata,
                            "capture_permission_version": gate(c, bar.series_id)[
                                "permission_version"
                            ],
                        },
                    )
                    bars[(symbol, bar.key)] = bar
                    ingest(c, bar)
        daily_response = owner.get(daily_path, params=params)
        assert daily_response.status_code == 200, daily_response.text
        daily = daily_response.json()
        assert daily["quality"] == "historical_closed_bars" and daily["execution_allowed"] is False
        assert daily["metrics"]["GROUP_AVG_RETURN"] == "0"
        assert daily["metrics"]["GROUP_UP_PCT"] == "50"
        assert daily["pairs"]["XNAS:NVDA:equity"]["return_pct"] == "2"
        assert daily["pairs"]["ARCX:QLD:etf"]["return_pct"] == "-2"
        assert (
            canonical_sha256({k: v for k, v in daily.items() if k != "snapshot_hash"})
            == daily["snapshot_hash"]
        )
        with psycopg.connect(dsn("autoaxe_market", "runtime")) as c:
            bar = bars[("NVDA", "2026-11-25")]
            ingest(c, replace(bar, metadata={**bar.metadata, "invalidated": True}))
        incomplete = owner.get(daily_path, params=params).json()
        assert (
            incomplete["quality"] == "UNKNOWN" and incomplete["metrics"]["GROUP_AVG_RETURN"] is None
        )
        assert incomplete["valid_count"] == 1
        assert incomplete["excluded"]["XNAS:NVDA:equity"] == "missing_or_unverified_closed_bar"
        holiday = owner.get(daily_path, params={**params, "current_session": "2026-11-26"}).json()
        assert holiday["valid_count"] == 0 and holiday["quality"] == "UNKNOWN"
        with psycopg.connect(dsn("autoaxe_market", "runtime")) as c:
            now = datetime.now(UTC) - timedelta(seconds=1)
            oid, _, _ = ingest(c, Candidate("UST_10Y", "preview-1", "4.2", now, now, now))
            c.execute(
                "INSERT INTO ops.collector_health(series_id,status,reason) "
                "VALUES ('UST_10Y','healthy','fixture')"
            )
        report = owner.get(preview_url).json()
        assert report["complete"] and report["execution_allowed"] is False, report
        point = report["points"][0]
        assert point["observation_id"] == oid and point["value"] == "4.2"
        assert report["snapshot_hash"] == canonical_sha256(
            {k: report[k] for k in ("run_id", "approval_hash", "as_of", "points", "unsupported")}
        )
        assert owner.get(ROOT + "/dry-runs/market-preview-run").json()["evaluation_seq"] == 0
        from autoaxe.entrypoints.workflow_capture_cli import run_once as capture_once
        from autoaxe.infrastructure import workflow_capture as capture

        capture_url = ROOT + "/dry-runs/market-preview-run/market-captures/"
        market_read = dsn("autoaxe_market", "read")
        assert other.post(capture_url + "first").status_code == 403
        assert (
            owner.post(capture_url + "first", headers={"X-CSRF-Token": "wrong"}).status_code == 403
        )
        queued = owner.post(capture_url + "first")
        assert queued.status_code == 200, queued.text
        assert queued.json()["status"] == "queued"
        assert owner.post(capture_url + "first").json() == queued.json()
        assert owner.post(capture_url + "overlap").status_code == 409
        with psycopg.connect(dry) as c:
            lease = capture.claim(c, "crashed", seconds=1)
        assert lease is not None and lease.request_id == "first"
        with psycopg.connect(dry) as c:
            assert capture.claim(c, "other-worker") is None
        # An expired lease must be reclaimed; the old worker cannot commit.
        import time

        time.sleep(1.1)
        with psycopg.connect(dry) as c:
            replacement = capture.claim(c, "replacement", seconds=10)
        assert replacement is not None and replacement.fence > lease.fence
        with psycopg.connect(dry) as c, pytest.raises(capture.LeaseLost):
            capture.finish(c, lease, authorized=True, preview=None)
        with psycopg.connect(dry) as c:
            payload = capture.prepare(c, replacement)
        assert payload is not None
        from autoaxe.infrastructure.workflow_market import preview as read_preview

        with psycopg.connect(market_read) as c:
            fresh = read_preview(c, payload, replacement.run_id)
        with psycopg.connect(app) as c:
            assert capture.check_authority(c, replacement)
            with psycopg.connect(dry) as mode:
                assert (
                    capture.finish(mode, replacement, authorized=True, preview=fresh).status
                    == "captured"
                )
        saved = owner.get(capture_url + "first").json()
        assert saved["manifest"]["points"][0]["observation_id"] == oid
        assert "value" not in saved["manifest"]["points"][0]
        assert saved["manifest"]["execution_allowed"] is False
        assert saved["manifest_hash"] == canonical_sha256(saved["manifest"])
        checked = owner.get(capture_url + "first/check")
        assert checked.status_code == 200, checked.text
        assert checked.json()["snapshot_hash"] == saved["manifest"]["snapshot_hash"]
        assert checked.json()["execution_allowed"] is False
        assert checked.json()["nodes"]["c"]["value"] is None
        assert owner.get(ROOT + "/dry-runs/market-preview-run").json()["evaluation_seq"] == 0
        assert owner.post(capture_url + "first").json() == saved
        assert owner.post(capture_url + "too-soon").status_code == 409
        assert other.get(capture_url + "first").status_code == 401
        sequence_url = capture_url + "first/sequence"
        assert owner.get(sequence_url).status_code == 404
        assert other.post(sequence_url).status_code == 403
        assert owner.post(sequence_url, headers={"X-CSRF-Token": "wrong"}).status_code == 403
        with psycopg.connect(dry) as c:
            assert c.execute("SELECT count(*) FROM workflow.market_capture_refs").fetchone() == (1,)
            with pytest.raises(InsufficientPrivilege):
                c.execute("UPDATE workflow.market_capture_refs SET manifest=manifest WHERE false")

        # Independent worker sees committed data and no raw scalar copy.
        def start_capture_run(run_id, *, refresh=False):
            assert (
                owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": run_id,
                        "workflow_id": market_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": market_graph.approval_hash(),
                    },
                ).status_code
                == 200
            )
            path = ROOT + "/dry-runs/" + run_id
            assert (
                owner.post(path + "/market-captures/req", params={"refresh": refresh}).status_code
                == 200
            )
            return path

        path = start_capture_run("capture-worker-run")
        assert capture_once(app, dry, market_read, "worker") == "captured"
        assert owner.get(path + "/market-captures/req").json()["manifest"]["complete"]
        assert owner.get(path).json()["evaluation_seq"] == 0
        path = start_capture_run("capture-stop-run")
        with psycopg.connect(dry) as c:
            stop_lease = capture.claim(c, "stop-race")
        assert stop_lease is not None and stop_lease.run_id == "capture-stop-run"
        assert owner.post(path + "/stop").status_code == 200
        with psycopg.connect(dry) as c, pytest.raises(capture.LeaseLost):
            capture.finish(c, stop_lease, authorized=True, preview=None)
        assert owner.get(path + "/market-captures/req").json()["status"] == "canceled"
        assert owner.post(ROOT + "/run-reservations/capture-stop-run/release").status_code == 200
        path = start_capture_run("capture-timeout-run")
        # Admin time shift is confined to disposable fixture DB.
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
            c.execute(
                "UPDATE workflow.market_captures SET "
                "requested_at=clock_timestamp()-interval '40 seconds',"
                "deadline_at=clock_timestamp()-interval '10 seconds' "
                "WHERE run_id='capture-timeout-run'"
            )
        assert capture_once(app, dry, market_read, "worker") == "rejected"
        assert owner.get(path + "/market-captures/req").json()["reason"] == "deadline_expired"
        path = start_capture_run("capture-advance-run")
        assert (
            owner.post(path + "/evaluate", json=event(0).model_dump(mode="json")).status_code == 200
        )
        assert capture_once(app, dry, market_read, "worker") == "rejected"
        assert owner.get(path + "/market-captures/req").json()["reason"] == "run_advanced"
        with psycopg.connect(dsn("autoaxe_market", "runtime")) as c:
            c.execute(
                "UPDATE ops.collector_health SET status='disconnected' WHERE series_id='UST_10Y'"
            )
        blocked = owner.get(preview_url).json()["points"][0]
        assert blocked["status"] == "unknown" and blocked["value"] is None
        from autoaxe.application import workflow_refresh as refresh
        from autoaxe.application.polling import schedule_due, tick
        from autoaxe.infrastructure.workflow_market import MarketPoint

        market_runtime = dsn("autoaxe_market", "runtime")
        opts = {"dispatch_dsn": market_runtime, "poll_scope": "yahoo-treasury"}
        disabled_path = start_capture_run("dispatch-disabled", refresh=True)
        assert capture_once(app, dry, market_read, "worker") == "rejected"
        assert (
            owner.get(disabled_path + "/market-captures/req").json()["reason"]
            == "dispatch_not_configured"
        )
        read_path = start_capture_run("dispatch-read-only")
        assert owner.post(read_path + "/market-captures/req?refresh=true").status_code == 409
        assert capture_once(app, dry, market_read, "dispatch", **opts) == "captured"
        assert not owner.get(read_path + "/market-captures/req").json()["dispatches"]
        first_path = start_capture_run("dispatch-one", refresh=True)
        second_path = start_capture_run("dispatch-two", refresh=True)
        point_model = MarketPoint.model_validate(blocked)
        with psycopg.connect(app) as c:
            digest = store.check_import(c, OWNER, "dispatch-one")
        key = canonical_sha256(["workflow-refresh-v1", "dispatch-one", "req", digest, "UST_10Y"])
        # Simulate crash after market admission commits but before the mode receipt.
        with psycopg.connect(market_runtime) as c:
            scheduled = refresh.admit(c, point_model, frozenset({"UST_10Y"}), key)
            assert scheduled.decision == "scheduled"
            assert schedule_due(c, ["UST_10Y"], datetime.now(UTC)) == []
        assert capture_once(app, dry, market_read, "dispatch", **opts) == "waiting"
        assert capture_once(app, dry, market_read, "dispatch", **opts) == "waiting"
        first_receipt = owner.get(first_path + "/market-captures/req").json()
        second_receipt = owner.get(second_path + "/market-captures/req").json()
        assert first_receipt["dispatches"] == [scheduled.model_dump(mode="json")]
        assert second_receipt["dispatches"][0]["decision"] == "coalesced"
        assert second_receipt["dispatches"][0]["job_id"] == scheduled.job_id
        assert first_receipt["status"] == second_receipt["status"] == "queued"
        with psycopg.connect(market_runtime) as c:
            assert c.execute(
                "SELECT count(*) FROM ops.jobs WHERE owner_ref='poll:yfinance'"
            ).fetchone() == (1,)
        calls = []

        def collect_fixture(sid):
            calls.append(sid)
            stamp = datetime.now(UTC) - timedelta(milliseconds=100)
            return [Candidate(sid, "dispatch-fresh", "4.3", stamp, stamp, stamp)]

        assert tick(market_runtime, ["UST_10Y"], collect_fixture) == {
            "scheduled": 0,
            "processed": 1,
        }
        assert calls == ["UST_10Y"]
        # A polling job and two requests must result in one committed observation.
        time.sleep(2.1)
        assert capture_once(app, dry, market_read, "dispatch", **opts) == "captured"
        assert capture_once(app, dry, market_read, "dispatch", **opts) == "captured"
        one = owner.get(first_path + "/market-captures/req").json()
        two = owner.get(second_path + "/market-captures/req").json()
        assert one["manifest"]["complete"] and two["manifest"]["complete"]
        assert (
            one["manifest"]["points"][0]["observation_id"]
            == two["manifest"]["points"][0]["observation_id"]
        )
        assert one["manifest"]["points"][0]["observation_id"] != oid
        assert owner.get(first_path).json()["evaluation_seq"] == 0
        # Durable condition replay uses the original ordered captures, not fixture state.
        # Do not rely on unrelated tests taking at least five seconds on CI.
        # Wait on the same database clock as capture.enqueue without modifying
        # a capture timestamp or weakening the admission guard.
        with psycopg.connect(dry) as c:
            c.execute(
                "SELECT pg_sleep(GREATEST(0, EXTRACT(EPOCH FROM "
                "max(requested_at)+interval '5 seconds'-clock_timestamp()))"
                "::double precision+0.05) FROM workflow.market_captures "
                "WHERE run_id='market-preview-run'"
            )
        second_capture = owner.post(capture_url + "second")
        assert second_capture.status_code == 200, second_capture.text
        assert capture_once(app, dry, market_read, "sequence") == "captured"
        assert owner.post(capture_url + "second/sequence").status_code == 409
        first = owner.post(sequence_url)
        assert first.status_code == 200, first.text
        assert first.json()["ordinal"] == 1 and first.json()["execution_allowed"] is False
        assert first.json()["nodes"]["c"]["value"] is None
        second = owner.post(capture_url + "second/sequence")
        assert second.status_code == 200, second.text
        assert second.json()["ordinal"] == 2
        assert owner.get(sequence_url).json() == first.json()
        assert owner.post(sequence_url).json() == first.json()
        assert owner.get(capture_url + "second/sequence").json() == second.json()
        assert owner.post(sequence_url, params={"auto_refresh": True}).status_code == 409
        assert owner.get(ROOT + "/dry-runs/market-preview-run").json()["evaluation_seq"] == 0
        with psycopg.connect(dry) as c:
            assert c.execute(
                "SELECT ordinal,result_hash FROM workflow.committed_condition_history "
                "WHERE run_id='market-preview-run' ORDER BY ordinal"
            ).fetchall() == [(1, first.json()["result_hash"]), (2, second.json()["result_hash"])]
            with pytest.raises(InsufficientPrivilege):
                c.execute(
                    "UPDATE workflow.committed_condition_history SET ordinal=ordinal WHERE false"
                )
        # Sunday is outside the evaluation calendar. Inject ONLY the trigger
        # selection in this disposable integration test; the real in-session
        # evaluator/trigger is covered by test_workflow_committed_sequence.
        from autoaxe.infrastructure import workflow_committed_sequence as seq

        auto_graph = Graph.model_validate(
            {
                **market_graph.model_dump(mode="json"),
                "workflow_id": "market-auto",
                "nodes": [
                    node(
                        "c",
                        "indicator",
                        series_id="UST_10Y",
                        unit="percent",
                        threshold="4",
                        freshness_seconds=300,
                    ),
                    node(
                        "other",
                        "indicator",
                        series_id="UST_5Y",
                        unit="percent",
                        threshold="4",
                        freshness_seconds=300,
                    ),
                    node("and", "logic", operator="AND"),
                    node("out", "condition_result"),
                ],
                "edges": [edge("c", "and"), edge("other", "and"), edge("and", "out")],
            }
        )
        assert (
            owner.put(
                ROOT + "/workflows/market-auto",
                json={
                    "expected_version": 0,
                    "definition": auto_graph.model_dump(mode="json"),
                },
            ).status_code
            == 200
        )
        with psycopg.connect(market_runtime) as c:
            stamp = datetime.now(UTC) - timedelta(seconds=1)
            ingest(c, Candidate("UST_5Y", "auto-before", "3.1", stamp, stamp, stamp))
            c.execute(
                "INSERT INTO ops.collector_health(series_id,status,reason) "
                "VALUES ('UST_5Y','healthy','fixture')"
            )

        def auto_run(run_id):
            assert (
                owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": run_id,
                        "workflow_id": auto_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": auto_graph.approval_hash(),
                    },
                ).status_code
                == 200
            )
            path = ROOT + "/dry-runs/" + run_id + "/market-captures/"
            assert owner.post(path + "initial").status_code == 200
            assert capture_once(app, dry, market_read, "auto") == "captured"
            with monkeypatch.context() as patch:
                patch.setattr(seq, "trigger", lambda *_, **_kw: (("c",), ("UST_5Y",), "f" * 64))
                result = owner.post(path + "initial/sequence", params={"auto_refresh": True})
            assert result.status_code == 200, result.text
            generation = result.json()["generation"]
            assert generation["status"] == "queued"
            follow = generation["followup_request_id"]
            assert follow.startswith(capture.AUTO_PREFIX)
            assert owner.post(path + follow).status_code == 409
            assert owner.post(path + follow + "/sequence").status_code == 409
            return path, follow, generation

        auto_path, follow, gen = auto_run("auto-generation")
        # Initial admission interval remains in force for the generated capture.
        time.sleep(5.1)
        assert capture_once(app, dry, market_read, "auto", **opts) == "waiting"
        dispatched = owner.get(auto_path + follow).json()["dispatches"]
        assert len(dispatched) == 1 and dispatched[0]["series_id"] == "UST_5Y"
        assert dispatched[0]["decision"] == "scheduled"
        assert tick(market_runtime, ["UST_5Y"], collect_fixture) == {"scheduled": 0, "processed": 1}
        time.sleep(2.1)
        assert capture_once(app, dry, market_read, "auto", **opts) == "captured"
        parent = owner.get(auto_path + "initial/sequence").json()
        assert parent["generation"]["status"] == "applied"
        child_result = owner.get(auto_path + follow + "/sequence").json()
        assert child_result["ordinal"] == 2 and child_result["generation"] is None
        assert child_result["execution_allowed"] is False
        assert owner.get(ROOT + "/dry-runs/auto-generation").json()["evaluation_seq"] == 0
        assert (
            owner.post(auto_path + "initial/sequence", params={"auto_refresh": True}).json()
            == parent
        )
        assert capture_once(app, dry, market_read, "auto", **opts) == "idle"
        assert len(calls) == 2
        # Stop invalidates a generated request before it can dispatch.
        stopped_path, stopped_follow, _ = auto_run("auto-generation-stop")
        assert owner.post(ROOT + "/dry-runs/auto-generation-stop/stop").status_code == 200
        assert owner.get(stopped_path + stopped_follow).json()["status"] == "canceled"
        assert (
            owner.get(stopped_path + "initial/sequence").json()["generation"]["status"]
            == "canceled"
        )
        assert capture_once(app, dry, market_read, "auto", **opts) == "idle"
        # Repeat admission cannot launch a new provider job inside the shared cadence.
        with psycopg.connect(market_runtime) as c:
            assert refresh.admit(c, point_model, frozenset({"UST_10Y"}), key) == scheduled
            limited = refresh.admit(c, point_model, frozenset({"UST_10Y"}), "a" * 64)
            assert limited.decision == "cadence" and limited.job_id is None
            c.execute(
                "INSERT INTO ops.poll_circuits VALUES ('yfinance',%s,false,"
                "clock_timestamp()+interval '90 seconds','http_429')",
                (point_model.permission_version,),
            )
            assert (
                refresh.admit(c, point_model, frozenset({"UST_10Y"}), "b" * 64).decision
                == "blocked"
            )
        blocked_path, blocked_follow, _ = auto_run("auto-generation-blocked")
        time.sleep(5.1)
        assert capture_once(app, dry, market_read, "auto", **opts) == "captured"
        blocked_receipt = owner.get(blocked_path + blocked_follow).json()
        assert blocked_receipt["dispatches"][0]["decision"] == "blocked"
        assert blocked_receipt["manifest"]["complete"]
        blocked_generation = owner.get(blocked_path + "initial/sequence").json()["generation"]
        assert blocked_generation["status"] == "rejected"
        assert blocked_generation["reason"] == "refresh_failed_or_unsupported"
        assert owner.get(blocked_path + blocked_follow + "/sequence").status_code == 404
        assert capture_once(app, dry, market_read, "auto", **opts) == "idle"
        assert len(calls) == 2
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c,
                "yfinance",
                approved=True,
                evidence="changed-fixture",
                fetch=True,
                storage=True,
                trading=True,
            )
        blocked = owner.get(preview_url).json()["points"][0]
        assert blocked["reason"] == "observation_authority_changed" and blocked["value"] is None
        assert owner.get(capture_url + "first/check").status_code == 403
        assert owner.get(daily_path, params=params).json()["valid_count"] == 0
        assert owner.get(sequence_url).status_code == 403
        assert owner.get(capture_url + "second/sequence").status_code == 403
        with psycopg.connect(market_runtime) as c:
            assert (
                refresh.admit(c, point_model, frozenset({"UST_10Y"}), "c" * 64).decision
                == "blocked"
            )
            assert schedule_due(c, ["UST_5Y"], datetime.now(UTC)) == []
        path = start_capture_run("capture-revoke-run")
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "UPDATE identity.user_grants SET auth_version=auth_version+1 WHERE subject_ref=%s",
                (OWNER,),
            )
        assert capture_once(app, dry, market_read, "worker") == "rejected"
        with psycopg.connect(dry) as c:
            assert c.execute(
                "SELECT status,reason FROM workflow.market_captures "
                "WHERE run_id='capture-revoke-run'"
            ).fetchone() == ("rejected", "authority_changed")
            assert c.execute("SELECT count(*) FROM workflow.market_capture_refs").fetchone() == (
                11,
            )
        with psycopg.connect(app) as c:
            revoke(c, sessions[OWNER][0])
        assert owner.get(run_url).status_code == 401

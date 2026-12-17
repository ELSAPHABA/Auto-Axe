"""Owner-authorized condition-only Fork and Join policies on disposable PostgreSQL 17."""

import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_workflow_core import edge, node
from test_workflow_db import IMAGE, ISSUER, ORIGIN, OWNER, ROOT, SCOPES
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.sessions import create_session

# Each cut uses the same fixture evidence in both separately pinned runs:
# gate / left / right inputs, respective Truth values, ALL / ANY, source quality.
CASES = (
    ("gate-off", ("0", "11", "11"), ("FALSE", "SKIPPED", "SKIPPED"), "SKIPPED", "SKIPPED", True),
    ("two-selected", ("11", "11", "0"), ("TRUE", "TRUE", "FALSE"), "FALSE", "TRUE", True),
    ("right-missing", ("11", "11", None), ("TRUE", "TRUE", "UNKNOWN"), "UNKNOWN", "TRUE", False),
    (
        "gate-unknown",
        (None, "11", "11"),
        ("UNKNOWN", "UNEVALUATED", "UNEVALUATED"),
        "UNKNOWN",
        "UNKNOWN",
        False,
    ),
    ("gate-restored", ("11", "11", "11"), ("TRUE", "TRUE", "TRUE"), "TRUE", "TRUE", True),
)


def fork_join_definition(policy):
    indicators = [
        node(i, "indicator", series_id=i, unit="index", threshold="10", freshness_seconds=5)
        for i in ("gate", "left", "right")
    ]
    return Graph.model_validate(
        {
            "workflow_id": "fixture-fork-join-" + policy.lower(),
            "workflow_version": 1,
            "name": "Condition-only Fork and Join " + policy,
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *indicators,
                node("fork", "fork"),
                node("join", "join", policy=policy),
                node("out", "condition_result"),
            ],
            "edges": [
                edge("gate", "fork"),
                edge("fork", "left", target_port="activation"),
                edge("fork", "right", target_port="activation"),
                edge("left", "join"),
                edge("right", "join"),
                edge("join", "out"),
            ],
        }
    )


def fork_join_event(ordinal, case):
    label, values, *_ = case
    stamp = datetime(2026, 11, 27, 15, tzinfo=UTC) + timedelta(seconds=ordinal - 1)
    return Evaluation(
        event_id=f"fork-join-{label}",
        evaluation_at=stamp,
        observations=tuple(
            Observation(
                series_id=key,
                observation_id=f"{key}-{ordinal}",
                unit="index",
                value=value,
                source_event_at=stamp,
                available_at=stamp,
                quality="fixture",
            )
            for key, value in zip(("gate", "left", "right"), values, strict=True)
            if value is not None
        ),
    )


def assert_fork_join_result(policy, run_id, event, ordinal, case, result):
    _, _, (gate, left, right), all_, any_, qualified = case
    target = all_ if policy == "ALL" else any_
    observed = {o.series_id: o.observation_id for o in event.observations}
    nodes = result["nodes"]
    assert set(nodes) == {"gate", "fork", "left", "right", "join", "out"}
    assert nodes["gate"]["effective"] == nodes["fork"]["raw"] == nodes["fork"]["effective"] == gate
    assert nodes["fork"]["reason"] == "fork"
    assert nodes["fork"]["input_refs"] == ([observed["gate"]] if "gate" in observed else [])
    join_refs = []
    for key, expected in (("left", left), ("right", right)):
        result_node = nodes[key]
        refs = [observed[key]] if gate == "TRUE" and key in observed else []
        join_refs.extend(refs)
        if gate != "TRUE":
            reason = "inactive"
            assert key not in result["state"]["memory"]
        else:
            reason = "evaluated" if refs else "invalid_input"
        assert (
            result_node["raw"],
            result_node["effective"],
            result_node["reason"],
            result_node["input_refs"],
        ) == (expected, expected, reason, refs)
    assert nodes["join"]["reason"] == ("unselected_path" if target == "SKIPPED" else "join")
    assert nodes["out"]["reason"] == (
        "unselected_path" if target == "SKIPPED" else "condition_result"
    )
    for key in ("join", "out"):
        assert nodes[key]["raw"] == nodes[key]["effective"] == target
        assert nodes[key]["input_refs"] == join_refs
    state = result["state"]
    assert (state["run_id"], state["evaluation_seq"], state["reset_epoch"], state["stopped"]) == (
        run_id,
        ordinal,
        0,
        False,
    )
    assert state["evaluation_at"] == event.model_dump(mode="json")["evaluation_at"]
    assert result["source_quality_ok"] is qualified
    assert not state["pending"] and not state["emitted"]
    assert not result["refresh_requests"] and not result["new_intents"]


def assert_fork_join_both_policies(client, app, mode):
    def ledger():
        with psycopg.connect(app) as conn:
            definitions = conn.execute(
                "SELECT w.workflow_id,w.owner_ref,w.latest_version,"
                "v.version,v.definition,v.checksum FROM control.workflows AS w "
                "JOIN control.workflow_versions AS v USING(workflow_id) "
                "ORDER BY workflow_id,version"
            ).fetchall()
            imports = conn.execute(
                "SELECT run_id,owner_ref,workflow_id,workflow_version,status,payload,payload_hash "
                "FROM control.run_imports ORDER BY run_id"
            ).fetchall()
        with psycopg.connect(mode) as conn:
            runs = conn.execute(
                "SELECT run_id,owner_ref,workflow_id,workflow_version,payload_hash,definition,"
                "state,evaluation_seq,stopped FROM workflow.runs ORDER BY run_id"
            ).fetchall()
            results = conn.execute(
                "SELECT run_id,event_id,evaluation_seq,input_hash,input,result "
                "FROM workflow.evaluations ORDER BY run_id,evaluation_seq"
            ).fetchall()
            refs = conn.execute(
                "SELECT run_id,observation_id,content_hash FROM workflow.observation_refs "
                "ORDER BY run_id,observation_id"
            ).fetchall()
            effects = conn.execute(
                "SELECT (SELECT count(*) FROM workflow.intents),"
                "(SELECT count(*) FROM workflow.refresh_generations),"
                "(SELECT count(*) FROM workflow.event_inbox),"
                "(SELECT count(*) FROM workflow.clock_schedules),"
                "(SELECT count(*) FROM workflow.stop_audit)"
            ).fetchone()
        return definitions, imports, runs, results, refs, effects

    saved, imports, runs, results, refs, retry = [], [], [], [], [], []
    for policy in ("ALL", "ANY"):
        graph = fork_join_definition(policy)
        definition = graph.model_dump(mode="json")
        approval = graph.approval_hash()
        record = {"data": definition, "approval_hash": approval}
        save = client.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": 0, "definition": definition},
        )
        assert save.status_code == 200 and save.json() == record
        run_id = "fork-join-" + policy.lower()
        start = client.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "approval_hash": approval,
            },
        )
        assert start.status_code == 200 and start.json()["evaluation_seq"] == 0
        path = ROOT + "/dry-runs/" + run_id
        originals, raw, references = [], [], []
        for ordinal, case in enumerate(CASES, 1):
            event = fork_join_event(ordinal, case)
            body = event.model_dump(mode="json")
            response = client.post(path + "/evaluate", json=body)
            assert response.status_code == 200, response.json()
            result = response.json()
            assert_fork_join_result(policy, run_id, event, ordinal, case, result)
            raw.append(body)
            originals.append(result)
            results.append((run_id, event.event_id, ordinal, canonical_sha256(body), body, result))
            for source in event.observations:
                references.append(
                    (
                        run_id,
                        source.observation_id,
                        canonical_sha256(source.model_dump(mode="json")),
                    )
                )
        detail = client.get(path + "/detail")
        assert detail.status_code == 200
        assert detail.json()["definition"] == record and detail.json()["latest"] == originals[-1]
        assert detail.json()["clock"]["status"] == "manual"
        history = client.get(path + "/evaluations")
        assert history.status_code == 200
        assert history.json() == {"data": originals, "next_cursor": None}

        payload = {"graph": definition, "children": [], "groups": []}
        digest = canonical_sha256(payload)
        saved.append((graph.workflow_id, OWNER, 1, 1, definition, approval))
        imports.append((run_id, OWNER, graph.workflow_id, 1, "imported", payload, digest))
        runs.append(
            (
                run_id,
                OWNER,
                graph.workflow_id,
                1,
                digest,
                payload,
                originals[-1]["state"],
                len(CASES),
                False,
            )
        )
        refs.extend(sorted(references))
        retry.append((path, raw, originals))

    expected = (saved, imports, runs, results, refs, (0, 0, 0, 0, 0))
    assert ledger() == expected
    for path, raw, originals in retry:
        for index in (0, 2, 4):
            repeated = client.post(path + "/evaluate", json=raw[index])
            assert repeated.status_code == 200 and repeated.json() == originals[index]
        previous = raw[4]
        changed = {
            **previous,
            "observations": [
                *previous["observations"][:2],
                {**previous["observations"][2], "value": "9"},
            ],
        }
        conflict = client.post(path + "/evaluate", json=changed)
        assert conflict.status_code == 409
        assert conflict.json()["error"]["message"] == "event idempotency payload mismatch"
    assert ledger() == expected


@pytest.mark.integration
def test_ordinary_fork_selected_inputs_and_join_policies(monkeypatch):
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

        app, mode = dsn("autoaxe_app"), dsn("autoaxe_dry_run")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_DRY_RUN_RUNTIME_DSN", mode)
        monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", ORIGIN)
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES),
            )
        with psycopg.connect(app) as conn:
            sid, csrf = create_session(conn, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
        with TestClient(create_app(), base_url=ORIGIN) as client:
            client.cookies.set("__Host-autoaxe-sid", sid)
            client.cookies.set("__Host-autoaxe-csrf", csrf)
            client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})
            assert_fork_join_both_policies(client, app, mode)

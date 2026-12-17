"""Owner-authorized ordinary Sequence LEVEL versus EDGE on disposable PostgreSQL 17."""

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


def definition(trigger):
    return Graph.model_validate(
        {
            "workflow_id": "ordered-conditions-" + trigger,
            "workflow_version": 1,
            "name": "Ordered conditions " + trigger,
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "a",
                    "indicator",
                    series_id="a",
                    unit="index",
                    threshold="10",
                    freshness_seconds=10,
                ),
                node(
                    "b",
                    "indicator",
                    series_id="b",
                    unit="index",
                    threshold="10",
                    freshness_seconds=10,
                    trigger=trigger,
                ),
                node("sequence", "sequence"),
                node("out", "condition_result"),
            ],
            # Sequence's ordered conditions come from the exact pinned edge order.
            "edges": [edge("a", "sequence"), edge("b", "sequence"), edge("sequence", "out")],
        }
    )


def timeline():
    first = datetime(2026, 11, 27, 15, tzinfo=UTC)

    def sample(series, ordinal, value):
        stamp = first + timedelta(seconds=ordinal - 1)
        return Observation(
            series_id=series,
            observation_id=f"{series}-{ordinal}",
            unit="index",
            value=value,
            source_event_at=stamp,
            available_at=stamp,
            quality="fixture",
        )

    early_high, later_high = sample("b", 2, "11"), sample("b", 6, "11")
    b_samples = (
        sample("b", 1, "9"),
        early_high,
        early_high,
        early_high,
        sample("b", 5, "9"),
        later_high,
        later_high,
    )
    return tuple(
        Evaluation(
            event_id=f"sequence-{ordinal}",
            evaluation_at=first + timedelta(seconds=ordinal - 1),
            observations=(sample("a", ordinal, "11" if ordinal == 3 else "0"), b),
        )
        for ordinal, b in enumerate(b_samples, 1)
    )


EXPECTED = {
    "cross_up": (
        ("UNKNOWN", "evaluated", 0),
        ("TRUE", "evaluated", 0),
        ("FALSE", "same_observation", 1),
        ("FALSE", "same_observation", 1),
        ("FALSE", "evaluated", 1),
        ("TRUE", "evaluated", 2),
        ("FALSE", "same_observation", 2),
    ),
    "level": (
        ("FALSE", "evaluated", 0),
        ("TRUE", "evaluated", 0),
        ("TRUE", "same_observation", 1),
        ("TRUE", "same_observation", 2),
        ("FALSE", "evaluated", 2),
        ("TRUE", "evaluated", 2),
        ("TRUE", "same_observation", 2),
    ),
}


def assert_step(trigger, ordinal, run_id, event, result):
    b_truth, b_reason, stage = EXPECTED[trigger][ordinal - 1]
    b = result["nodes"]["b"]
    assert (b["raw"], b["effective"], b["reason"], b["input_refs"]) == (
        b_truth,
        b_truth,
        b_reason,
        [event.observations[1].observation_id],
    )
    assert result["nodes"]["a"]["effective"] == ("TRUE" if ordinal == 3 else "FALSE")
    state = result["state"]
    assert (state["run_id"], state["evaluation_seq"], state["reset_epoch"], state["stopped"]) == (
        run_id,
        ordinal,
        0,
        False,
    )
    assert state["evaluation_at"] == event.model_dump(mode="json")["evaluation_at"]
    memory = state["memory"]["sequence"]
    consumed = {
        0: None,
        1: canonical_sha256([0, ["a-3"]]),
        2: canonical_sha256([1, ["b-6" if trigger == "cross_up" else "b-2"]]),
    }
    assert (memory["stage"], memory["last_ref"]) == (stage, consumed[stage])
    output = "TRUE" if stage == 2 else "FALSE"
    assert result["nodes"]["sequence"]["reason"] == f"sequence:{stage}/2"
    assert result["nodes"]["sequence"]["effective"] == result["nodes"]["out"]["effective"] == output
    assert result["source_quality_ok"] is True
    assert not state["emitted"] and not state["pending"]
    assert not result["new_intents"] and not result["refresh_requests"]


def assert_ordered_conditions(client, app_dsn, dry_dsn, events):
    def ledger():
        queries = (
            "SELECT workflow_id,owner_ref,latest_version "
            "FROM control.workflows ORDER BY workflow_id",
            "SELECT workflow_id,version,checksum,definition FROM control.workflow_versions "
            "ORDER BY workflow_id,version",
            "SELECT run_id,owner_ref,workflow_id,workflow_version,status,payload,payload_hash "
            "FROM control.run_imports ORDER BY run_id",
        )
        with psycopg.connect(app_dsn) as conn:
            control = tuple(conn.execute(query).fetchall() for query in queries)
        with psycopg.connect(dry_dsn) as conn:
            runs = conn.execute(
                "SELECT run_id,owner_ref,workflow_id,workflow_version,payload_hash,definition,"
                "state,evaluation_seq,stopped FROM workflow.runs ORDER BY run_id"
            ).fetchall()
            evaluations = conn.execute(
                "SELECT run_id,event_id,evaluation_seq,input_hash,input,result "
                "FROM workflow.evaluations ORDER BY run_id,evaluation_seq"
            ).fetchall()
            observations = conn.execute(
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
        return (*control, runs, evaluations, observations, effects)

    definitions, versions, imports, runs, evaluations, observations = [], [], [], [], [], []
    retries = []
    for trigger in ("cross_up", "level"):
        graph = definition(trigger)
        record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
        saved = client.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": 0, "definition": record["data"]},
        )
        assert saved.status_code == 200 and saved.json() == record
        run_id = f"sequence-{trigger}"
        start = client.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "approval_hash": record["approval_hash"],
            },
        )
        assert start.status_code == 200 and start.json()["evaluation_seq"] == 0
        path = ROOT + "/dry-runs/" + run_id
        refs, raw, originals = {}, [], []
        for ordinal, event in enumerate(events, 1):
            body = event.model_dump(mode="json")
            response = client.post(path + "/evaluate", json=body)
            assert response.status_code == 200, response.json()
            result = response.json()
            assert_step(trigger, ordinal, run_id, event, result)
            raw.append(body)
            originals.append(result)
            evaluations.append(
                (run_id, event.event_id, ordinal, canonical_sha256(body), body, result)
            )
            for original in event.observations:
                refs[original.observation_id] = canonical_sha256(original.model_dump(mode="json"))
        detail = client.get(path + "/detail")
        assert detail.status_code == 200
        assert detail.json()["definition"] == record
        assert detail.json()["latest"] == originals[-1]
        assert detail.json()["clock"]["status"] == "manual"
        history = client.get(path + "/evaluations")
        assert history.status_code == 200 and history.json() == {
            "data": originals,
            "next_cursor": None,
        }
        pinned = client.get(ROOT + "/workflows/" + graph.workflow_id + "?version=1")
        assert pinned.status_code == 200 and pinned.json() == record

        payload = {"graph": record["data"], "children": [], "groups": []}
        digest = canonical_sha256(payload)
        definitions.append((graph.workflow_id, OWNER, 1))
        versions.append((graph.workflow_id, 1, record["approval_hash"], record["data"]))
        imports.append((run_id, OWNER, graph.workflow_id, 1, "imported", payload, digest))
        runs.append(
            (run_id, OWNER, graph.workflow_id, 1, digest, payload, originals[-1]["state"], 7, False)
        )
        observations.extend((run_id, id_, hash_) for id_, hash_ in sorted(refs.items()))
        retries.append((path, raw, originals))

    durable = (definitions, versions, imports, runs, evaluations, observations, (0, 0, 0, 0, 0))
    assert ledger() == durable
    for path, raw, originals in retries:
        for index in (1, 3, 5):
            replay = client.post(path + "/evaluate", json=raw[index])
            assert replay.status_code == 200 and replay.json() == originals[index]
        past = raw[1]
        changed = {
            **past,
            "observations": [past["observations"][0], {**past["observations"][1], "value": "9"}],
        }
        conflict = client.post(path + "/evaluate", json=changed)
        assert conflict.status_code == 409
        assert conflict.json()["error"]["message"] == "event idempotency payload mismatch"
    assert ledger() == durable


@pytest.mark.integration
def test_ordinary_sequence_uses_ordered_level_and_edge_evidence(monkeypatch):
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
            assert_ordered_conditions(client, app, dry, timeline())

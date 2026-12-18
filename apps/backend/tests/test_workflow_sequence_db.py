"""Owner-authorized direct and pinned-child Sequence on disposable PostgreSQL 17."""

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
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import (
    Evaluation,
    Graph,
    Observation,
    RunState,
    Truth,
    evaluate,
    fresh,
)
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


def sequence_ledger(app_dsn, dry_dsn):
    queries = (
        "SELECT workflow_id,owner_ref,latest_version FROM control.workflows ORDER BY workflow_id",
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


def assert_ordered_conditions(
    client, app_dsn, dry_dsn, events, *, check_step=assert_step, retry_indices=(1, 3, 5)
):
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
            check_step(trigger, ordinal, run_id, event, result)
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
            (
                run_id,
                OWNER,
                graph.workflow_id,
                1,
                digest,
                payload,
                originals[-1]["state"],
                len(events),
                False,
            )
        )
        observations.extend((run_id, id_, hash_) for id_, hash_ in sorted(refs.items()))
        retries.append((path, raw, originals))

    durable = (definitions, versions, imports, runs, evaluations, observations, (0, 0, 0, 0, 0))
    assert sequence_ledger(app_dsn, dry_dsn) == durable
    for path, raw, originals in retries:
        for index in retry_indices:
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
    assert sequence_ledger(app_dsn, dry_dsn) == durable


@pytest.fixture
def sequence_owner(monkeypatch):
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
            yield client, app, dry


@pytest.mark.integration
def test_ordinary_sequence_uses_ordered_level_and_edge_evidence(sequence_owner):
    client, app, dry = sequence_owner
    assert_ordered_conditions(client, app, dry, timeline())


def relay_definitions(held):
    base = definition("cross_up").model_dump(mode="json")
    a, b, sequence, out = base["nodes"]
    lane = "held" if held else "bare"

    def child_version(version, latch):
        return Graph.model_validate(
            {
                **base,
                "workflow_id": f"relay-child-{lane}",
                "workflow_version": version,
                "name": f"Sequence child {lane} v{version}",
                "nodes": [b, node("hold", "latch", hits=1, expires_seconds=8), out]
                if latch
                else [b, out],
                "edges": [edge("b", "hold"), edge("hold", "out")] if latch else [edge("b", "out")],
            }
        )

    child = child_version(1, held)
    parent = Graph.model_validate(
        {
            **base,
            "workflow_id": f"relay-parent-{lane}",
            "name": f"Sequence parent {lane}",
            "nodes": [
                a,
                node(
                    "relay",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                ),
                sequence,
                out,
            ],
            "edges": [edge("a", "sequence"), edge("relay", "sequence"), edge("sequence", "out")],
        }
    )
    return parent, child, child_version(2, not held)


def assert_child_relay_history(parent, initial, child, rows, *, held):
    stages = (0, 0, 1, 2, 2, 2, 2) if held else (0, 0, 1, 1, 1, 2, 2)
    last_refs = (
        None,
        canonical_sha256([0, ["a-3"]]),
        canonical_sha256(
            [
                1,
                [
                    "b-2" if held else "b-6",
                ],
            ]
        ),
    )
    prior = initial
    held_until = None
    for row, stage in zip(rows, stages, strict=True):
        _, _, ordinal, _, raw, durable = row
        event = Evaluation.model_validate(raw)
        trace = {}
        restored = evaluate(
            parent,
            prior,
            event,
            workflows={(child.workflow_id, 1): child},
            invocation_trace=trace,
        )
        assert restored.model_dump(mode="json") == durable
        child_eval = trace[("relay",)]
        assert child_eval.state == restored.state.children["relay"]
        assert child_eval.state.run_id == canonical_sha256([initial.run_id, "relay"])
        assert child_eval.state.evaluation_seq == restored.state.evaluation_seq == ordinal
        assert child_eval.state.evaluation_at == restored.state.evaluation_at == event.evaluation_at
        assert child_eval.state.reset_epoch == restored.state.reset_epoch == 0

        source = child_eval.nodes["b"]
        terminal = child_eval.nodes["out"]
        assert restored.nodes["relay"] == terminal.model_copy(
            update={"reason": "child:condition_result"}
        )
        assert terminal.input_refs == (event.observations[1].observation_id,)
        assert restored.nodes["a"].effective == (Truth.TRUE if ordinal == 3 else Truth.FALSE)

        if ordinal in (2, 6):
            assert source.raw == source.effective == terminal.effective == Truth.TRUE
            assert source.reason == "evaluated"
        if ordinal == 2 and held:
            held_until = event.evaluation_at + timedelta(seconds=8)
            memory = child_eval.state.memory["hold"]
            assert memory.hits == 1 and memory.expires == held_until
        if ordinal in (3, 4):
            assert source.raw == source.effective == Truth.FALSE
            assert source.reason == "same_observation" and source.input_refs == ("b-2",)
            result = Truth.TRUE if held else Truth.FALSE
            assert terminal.raw == terminal.effective == result
            if held:
                latch = child_eval.nodes["hold"]
                assert (latch.raw, latch.effective, latch.reason, latch.hits, latch.input_refs) == (
                    Truth.FALSE,
                    Truth.TRUE,
                    "latched",
                    1,
                    ("b-2",),
                )
                memory = child_eval.state.memory["hold"]
                assert held_until and event.evaluation_at < held_until
                assert memory.hits == 1 and memory.expires == held_until

        sequence = restored.state.memory["sequence"]
        assert (sequence.stage, sequence.last_ref) == (stage, last_refs[stage])
        output = Truth.TRUE if stage == 2 else Truth.FALSE
        assert restored.nodes["sequence"].reason == f"sequence:{stage}/2"
        assert restored.nodes["sequence"].effective == restored.nodes["out"].effective == output
        assert child_eval.source_quality_ok and restored.source_quality_ok
        assert not restored.new_intents and not restored.refresh_requests
        assert (
            not restored.state.stopped and not restored.state.pending and not restored.state.emitted
        )
        prior = restored.state


@pytest.mark.integration
def test_ordinary_sequence_consumes_only_effective_pinned_child_result(sequence_owner):
    client, app, dry = sequence_owner
    events = timeline()
    early = events[1].observations[1]
    assert events[2].observations[1] == events[3].observations[1] == early
    assert early.source_event_at == early.available_at == events[1].evaluation_at
    assert early.available_at < events[2].evaluation_at

    def saved(graph):
        return {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}

    scans, versions, imports, runs, evaluations, observations, replay_cases = (
        [],
        [],
        [],
        [],
        [],
        [],
        [],
    )
    for held in (False, True):
        parent, child, latest = relay_definitions(held)

        def publish(graph, expected):
            path = ROOT + "/workflows/" + graph.workflow_id
            record = saved(graph)
            response = client.put(
                path, json={"expected_version": expected, "definition": record["data"]}
            )
            assert response.status_code == 200 and response.json() == record
            versions.append(
                (graph.workflow_id, graph.workflow_version, record["approval_hash"], record["data"])
            )

        publish(child, 0)
        publish(parent, 0)
        run_id = parent.workflow_id + "-run"
        started = client.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": parent.workflow_id,
                "workflow_version": 1,
                "approval_hash": parent.approval_hash(),
            },
        )
        assert started.status_code == 200
        initial = RunState.model_validate(started.json())
        assert initial.run_id == run_id and initial.evaluation_seq == 0
        publish(latest, 1)  # The latest definition deliberately has the opposite latch setting.
        child_path = ROOT + "/workflows/" + child.workflow_id
        assert client.get(child_path).json() == saved(latest)
        assert client.get(child_path + "?version=1").json() == saved(child)

        path = ROOT + "/dry-runs/" + run_id
        inputs, results, refs = [], [], {}
        for ordinal, event in enumerate(events, 1):
            raw = event.model_dump(mode="json")
            response = client.post(path + "/evaluate", json=raw)
            assert response.status_code == 200, response.json()
            durable = response.json()
            inputs.append(raw)
            results.append(durable)
            evaluations.append(
                (run_id, event.event_id, ordinal, canonical_sha256(raw), raw, durable)
            )
            for item in event.observations:
                refs[item.observation_id] = canonical_sha256(item.model_dump(mode="json"))
        detail = client.get(path + "/detail")
        assert detail.status_code == 200
        assert detail.json()["definition"] == saved(parent)
        assert detail.json()["latest"] == results[-1]
        assert client.get(path + "/evaluations").json() == {"data": results, "next_cursor": None}

        payload = {"graph": saved(parent)["data"], "children": [saved(child)["data"]], "groups": []}
        digest = canonical_sha256(payload)
        scans.extend(((parent.workflow_id, OWNER, 1), (child.workflow_id, OWNER, 2)))
        imports.append((run_id, OWNER, parent.workflow_id, 1, "imported", payload, digest))
        runs.append(
            (run_id, OWNER, parent.workflow_id, 1, digest, payload, results[-1]["state"], 7, False)
        )
        observations.extend((run_id, id_, hash_) for id_, hash_ in sorted(refs.items()))
        replay_cases.append((path, parent, initial, child, held, inputs, results))

    durable = sequence_ledger(app, dry)
    assert durable == (
        sorted(scans),
        sorted(versions),
        imports,
        runs,
        evaluations,
        observations,
        (0, 0, 0, 0, 0),
    )
    for path, parent, initial, child, held, inputs, results in replay_cases:
        rows = [row for row in durable[4] if row[0] == initial.run_id]
        assert_child_relay_history(parent, initial, child, rows, held=held)
        for index in (1, 3, 5):
            retry = client.post(path + "/evaluate", json=inputs[index])
            assert retry.status_code == 200 and retry.json() == results[index]
    assert sequence_ledger(app, dry) == durable


def availability_timeline():
    start = datetime(2026, 11, 27, 15, tzinfo=UTC)
    available = start + timedelta(seconds=3)

    def sample(series, id_, value, at, release=None):
        return Observation(
            series_id=series,
            observation_id=id_,
            unit="index",
            value=value,
            source_event_at=at,
            available_at=release or at,
            quality="fixture",
        )

    delayed = sample("b", "b-delayed-high", "11", start + timedelta(seconds=1), available)
    low_at = available + timedelta(seconds=1)
    high_at = available + timedelta(seconds=2)
    frames = (
        (start, sample("b", "b-initial-low", "9", start)),
        (available - timedelta(milliseconds=1), delayed),
        (available, delayed),
        (available + timedelta(milliseconds=1), delayed),
        (low_at, sample("b", "b-fresh-low", "9", low_at)),
        (high_at, sample("b", "b-fresh-high", "11", high_at)),
    )
    return tuple(
        Evaluation(
            event_id=f"availability-{ordinal}",
            evaluation_at=at,
            observations=(
                sample("a", f"a-cut-{ordinal}", "11" if ordinal == 1 else "0", at),
                b,
            ),
        )
        for ordinal, (at, b) in enumerate(frames, 1)
    )


AVAILABILITY_RESULTS = {
    "cross_up": (
        ("UNKNOWN", "evaluated", 1, "UNKNOWN"),
        ("UNKNOWN", "invalid_input", 1, "UNKNOWN"),
        ("UNKNOWN", "evaluated", 1, "UNKNOWN"),
        ("UNKNOWN", "same_observation", 1, "UNKNOWN"),
        ("FALSE", "evaluated", 1, "FALSE"),
        ("TRUE", "evaluated", 2, "TRUE"),
    ),
    "level": (
        ("FALSE", "evaluated", 1, "FALSE"),
        ("UNKNOWN", "invalid_input", 1, "UNKNOWN"),
        ("TRUE", "evaluated", 2, "TRUE"),
        ("TRUE", "same_observation", 2, "TRUE"),
        ("FALSE", "evaluated", 2, "TRUE"),
        ("TRUE", "evaluated", 2, "TRUE"),
    ),
}


def assert_availability_step(trigger, ordinal, run_id, event, result, initial_b):
    b_truth, reason, stage, output = AVAILABILITY_RESULTS[trigger][ordinal - 1]
    source = event.observations[1]
    premature = ordinal == 2
    node_b = result["nodes"]["b"]
    assert (node_b["raw"], node_b["effective"], node_b["reason"]) == (b_truth, b_truth, reason)
    assert node_b["value"] == (None if premature else source.value)
    assert node_b["input_refs"] == ([] if premature else [source.observation_id])
    assert result["nodes"]["a"]["effective"] == ("TRUE" if ordinal == 1 else "FALSE")

    state = result["state"]
    assert (state["run_id"], state["evaluation_seq"], state["reset_epoch"], state["stopped"]) == (
        run_id,
        ordinal,
        0,
        False,
    )
    assert state["evaluation_at"] == event.model_dump(mode="json")["evaluation_at"]
    watermark = (initial_b if premature else source).model_dump(mode="json")
    assert state["watermarks"][canonical_sha256(["series", "b"])] == [
        watermark["source_event_at"],
        watermark["observation_id"],
    ]
    memory = state["memory"]["b"]
    if premature:
        assert (memory["baseline"], memory["last_value"], memory["last_ref"]) == (None, None, None)
        assert source.observation_id not in result["nodes"]["sequence"]["input_refs"]
    elif ordinal <= 4:
        assert memory["baseline"] == memory["last_value"] == source.value
        assert memory["last_ref"] == canonical_sha256([source.observation_id])

    consumed = canonical_sha256([0, ["a-cut-1"]])
    if stage == 2:
        consumed = canonical_sha256(
            [1, ["b-fresh-high" if trigger == "cross_up" else "b-delayed-high"]]
        )
    sequence = state["memory"]["sequence"]
    assert (sequence["stage"], sequence["last_ref"]) == (stage, consumed)
    assert result["nodes"]["sequence"]["reason"] == f"sequence:{stage}/2"
    assert result["nodes"]["sequence"]["effective"] == result["nodes"]["out"]["effective"] == output
    assert result["source_quality_ok"] is (not premature)
    assert not state["emitted"] and not state["pending"]
    assert not result["new_intents"] and not result["refresh_requests"]


@pytest.mark.integration
def test_ordinary_sequence_requires_source_availability_after_accepted_a(sequence_owner):
    client, app, dry = sequence_owner
    events = availability_timeline()
    initial = events[0].observations[1]
    delayed = events[1].observations[1]
    assert delayed == events[2].observations[1] == events[3].observations[1]
    assert events[0].evaluation_at < delayed.source_event_at < events[1].evaluation_at
    assert events[1].evaluation_at == delayed.available_at - timedelta(milliseconds=1)
    assert events[2].evaluation_at == delayed.available_at
    assert events[3].evaluation_at == delayed.available_at + timedelta(milliseconds=1)

    def check_step(trigger, ordinal, run_id, event, result):
        assert_availability_step(trigger, ordinal, run_id, event, result, initial)
        if ordinal != 2:
            return
        # A fresh Mode connection sees the submitted original in audit before
        # any evaluation is run at its availability boundary; it was not used.
        raw = event.model_dump(mode="json")
        with psycopg.connect(dry) as conn:
            assert conn.execute(
                "SELECT event_id,input_hash,input,result FROM workflow.evaluations "
                "WHERE run_id=%s AND evaluation_seq=2",
                (run_id,),
            ).fetchone() == (event.event_id, canonical_sha256(raw), raw, result)
            assert conn.execute(
                "SELECT content_hash FROM workflow.observation_refs "
                "WHERE run_id=%s AND observation_id=%s",
                (run_id, delayed.observation_id),
            ).fetchone() == (canonical_sha256(delayed.model_dump(mode="json")),)

    assert_ordered_conditions(
        client, app, dry, events, check_step=check_step, retry_indices=(1, 2, 3, 5)
    )


@pytest.mark.integration
def test_ordinary_sequence_reset_discards_preclose_stage_and_latch(sequence_owner):
    """A fresh next-cycle B cannot finish an A accepted before early close."""
    client, app, dry = sequence_owner
    base = definition("level").model_dump(mode="json")
    graph = Graph.model_validate(
        {
            **base,
            "workflow_id": "session-reset-sequence",
            "reset_policy": {"business_days": 1, "calendar_version": XNYS_VERSION},
            "nodes": [*base["nodes"], node("hold", "latch", hits=1)],
            "edges": [
                edge("a", "hold"),
                edge("hold", "sequence"),
                edge("b", "sequence"),
                edge("sequence", "out"),
            ],
        }
    )
    record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
    saved = client.put(
        ROOT + "/workflows/" + graph.workflow_id,
        json={"expected_version": 0, "definition": record["data"]},
    )
    assert saved.status_code == 200 and saved.json() == record

    close = datetime(2026, 11, 27, 18, tzinfo=UTC)
    opening = datetime(2026, 11, 30, 14, 30, tzinfo=UTC)
    friday = {"first_open": "2026-11-27T14:30:00Z", "last_close": "2026-11-27T18:00:00Z"}
    monday = {"first_open": "2026-11-30T14:30:00Z", "last_close": "2026-11-30T21:00:00Z"}

    def sample(series, label, value, at):
        return Observation(
            series_id=series,
            observation_id=f"{series}-{label}",
            unit="index",
            value=value,
            source_event_at=at,
            available_at=at,
            quality="fixture",
        )

    def frame(label, at, a, b):
        return Evaluation(
            event_id=label,
            evaluation_at=at,
            observations=(
                sample("a", label, a, at),
                b if isinstance(b, Observation) else sample("b", label, b, at),
            ),
        )

    new_b = sample("b", "new-b", "11", opening + timedelta(seconds=2))
    preclose = (
        frame("seed", close - timedelta(milliseconds=2), "11", "9"),
        frame("held", close - timedelta(milliseconds=1), "9", "9"),
    )
    boundary = Evaluation(event_id="close", evaluation_at=close)
    reopened = (
        frame("open", opening, "9", "11"),
        frame("new-a", opening + timedelta(seconds=1), "11", "9"),
        frame("new-b", opening + timedelta(seconds=2), "9", new_b),
        frame("repeat-b", opening + timedelta(seconds=3), "9", new_b),
    )
    # Stages consume one ordered predecessor's evidence, not the union of node refs.
    first_a = canonical_sha256([0, ["a-seed"]])
    next_a = canonical_sha256([0, ["a-new-a"]])
    next_b = canonical_sha256([1, ["b-new-b"]])
    expected = {
        "seed": (1, first_a, "TRUE", "a-seed", "FALSE"),
        "held": (1, first_a, "FALSE", "a-seed", "FALSE"),
        "open": (0, None, "FALSE", None, "FALSE"),
        "new-a": (1, next_a, "TRUE", "a-new-a", "FALSE"),
        "new-b": (2, next_b, "FALSE", "a-new-a", "TRUE"),
        "repeat-b": (2, next_b, "FALSE", "a-new-a", "TRUE"),
    }

    payload = {"graph": record["data"], "children": [], "groups": []}
    digest = canonical_sha256(payload)
    imports, runs, evaluations, observations, replays = [], [], [], [], []
    for run_id, close_frames in (("session-catch-up", ()), ("session-exact-close", (boundary,))):
        started = client.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "approval_hash": record["approval_hash"],
            },
        )
        assert started.status_code == 200 and started.json()["evaluation_seq"] == 0
        path = ROOT + "/dry-runs/" + run_id
        originals, refs = [], {}
        for ordinal, item in enumerate((*preclose, *close_frames, *reopened), 1):
            raw = item.model_dump(mode="json")
            response = client.post(path + "/evaluate", json=raw)
            assert response.status_code == 200, response.json()
            result = response.json()
            state, nodes = result["state"], result["nodes"]
            friday_frame = item.evaluation_at < close
            assert (state["run_id"], state["evaluation_seq"], state["evaluation_at"]) == (
                run_id,
                ordinal,
                raw["evaluation_at"],
            )
            assert (state["reset_epoch"], state["cycle"]) == (
                0 if friday_frame else 1,
                friday if friday_frame else monday,
            )
            assert not state["stopped"] and not state["pending"] and not state["emitted"]
            assert result["refresh_requests"] == result["new_intents"] == []
            if item == boundary:
                assert not state["memory"] and not state["watermarks"]
                assert not result["source_quality_ok"]
                assert {
                    (node["raw"], node["effective"], node["reason"], tuple(node["input_refs"]))
                    for node in nodes.values()
                } == {("UNEVALUATED", "UNEVALUATED", "outside_regular_session", ())}
            else:
                stage, stage_ref, latch_raw, held_by, output = expected[item.event_id]
                sequence, hold = state["memory"]["sequence"], state["memory"]["hold"]
                assert (sequence["stage"], sequence["last_ref"]) == (stage, stage_ref)
                assert (hold["hits"], hold["expires"], hold["last_ref"]) == (
                    int(held_by is not None),
                    None,
                    canonical_sha256([held_by]) if held_by else None,
                )
                assert (nodes["hold"]["raw"], nodes["hold"]["effective"]) == (
                    latch_raw,
                    "TRUE" if held_by else "FALSE",
                )
                assert nodes["sequence"]["reason"] == f"sequence:{stage}/2"
                assert nodes["sequence"]["effective"] == nodes["out"]["effective"] == output
                assert result["source_quality_ok"]
                a, b = raw["observations"]
                assert nodes["b"]["effective"] == ("TRUE" if b["value"] == "11" else "FALSE")
                assert nodes["b"]["input_refs"] == [b["observation_id"]]
                assert state["watermarks"] == {
                    canonical_sha256(["series", o["series_id"]]): [
                        o["source_event_at"],
                        o["observation_id"],
                    ]
                    for o in (a, b)
                }
                if item.event_id == "repeat-b":
                    assert nodes["b"]["reason"] == "same_observation"
            originals.append(result)
            evaluations.append((run_id, item.event_id, ordinal, canonical_sha256(raw), raw, result))
            refs.update((o["observation_id"], canonical_sha256(o)) for o in raw["observations"])
            if item.event_id in {"held", "close", "open", "new-b"}:
                replays.append((path, raw, result))
        history = client.get(path + "/evaluations")
        assert history.status_code == 200 and history.json() == {
            "data": originals,
            "next_cursor": None,
        }
        imports.append((run_id, OWNER, graph.workflow_id, 1, "imported", payload, digest))
        runs.append(
            (run_id, OWNER, graph.workflow_id, 1, digest, payload, state, len(originals), False)
        )
        observations.extend((run_id, id_, hash_) for id_, hash_ in sorted(refs.items()))

    durable = (
        [(graph.workflow_id, OWNER, 1)],
        [(graph.workflow_id, 1, record["approval_hash"], record["data"])],
        imports,
        runs,
        evaluations,
        observations,
        (0, 0, 0, 0, 0),
    )
    assert sequence_ledger(app, dry) == durable
    for path, body, original in replays:
        retry = client.post(path + "/evaluate", json=body)
        assert retry.status_code == 200 and retry.json() == original
    assert sequence_ledger(app, dry) == durable


@pytest.mark.integration
def test_prior_cycle_observation_first_available_at_new_open_is_audit_only(sequence_owner):
    """Exact new-open availability does not admit a prior-cycle source event."""
    client, app, dry = sequence_owner
    max_age = 86400
    graph = Graph.model_validate(
        {
            "workflow_id": "late-prior-cycle",
            "workflow_version": 1,
            "name": "Previous-cycle evidence",
            "reset_policy": {"business_days": 1, "calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "level",
                    "indicator",
                    series_id="signal",
                    unit="index",
                    threshold="10",
                    freshness_seconds=max_age,
                ),
                node("hold", "latch", hits=1),
                node("out", "condition_result"),
            ],
            "edges": [edge("level", "hold"), edge("hold", "out")],
        }
    )
    record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
    saved = client.put(
        ROOT + "/workflows/" + graph.workflow_id,
        json={"expected_version": 0, "definition": record["data"]},
    )
    assert saved.status_code == 200 and saved.json() == record

    close = datetime(2026, 11, 23, 21, tzinfo=UTC)
    opening = datetime(2026, 11, 24, 14, 30, tzinfo=UTC)
    monday = {"first_open": "2026-11-23T14:30:00Z", "last_close": "2026-11-23T21:00:00Z"}
    tuesday = {"first_open": "2026-11-24T14:30:00Z", "last_close": "2026-11-24T21:00:00Z"}

    def source(id_, at, available):
        return Observation(
            series_id="signal",
            observation_id=id_,
            unit="index",
            value="11",
            source_event_at=at,
            available_at=available,
            quality="fixture",
        )

    before_close = close - timedelta(seconds=10)
    seed = source("monday-seed", before_close, before_close)
    late_at = close - timedelta(milliseconds=1)
    late = source("monday-late", late_at, opening)
    current = source("tuesday-current", opening, opening)
    assert seed.source_event_at < late.source_event_at < close < current.source_event_at
    assert late.model_dump(exclude={"observation_id", "source_event_at"}) == current.model_dump(
        exclude={"observation_id", "source_event_at"}
    )
    assert late.available_at == current.available_at == opening
    assert in_regular_session(late_at, XNYS_VERSION)
    assert 0 < (opening - late_at).total_seconds() < max_age
    # Both meet the comparison's scalar freshness predicate in isolation.
    assert fresh(late, opening, "index", max_age) and fresh(current, opening, "index", max_age)

    seed_frame = Evaluation(
        event_id="before-close", evaluation_at=before_close, observations=(seed,)
    )
    closed = Evaluation(event_id="exact-close", evaluation_at=close)
    recovery = Evaluation(
        event_id="recovery",
        evaluation_at=opening + timedelta(milliseconds=1),
        observations=(current,),
    )
    payload = {"graph": record["data"], "children": [], "groups": []}
    digest = canonical_sha256(payload)
    mark = canonical_sha256(["series", "signal"])
    imports, runs, evaluations, observations, replays = [], [], [], [], []
    for run_id, at_open, followup in (
        ("rollover-delayed", late, (recovery,)),
        ("rollover-eligible", current, ()),
    ):
        started = client.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "approval_hash": record["approval_hash"],
            },
        )
        assert started.status_code == 200 and started.json()["evaluation_seq"] == 0
        path = ROOT + "/dry-runs/" + run_id
        opened = Evaluation(event_id="exact-open", evaluation_at=opening, observations=(at_open,))
        originals, refs = [], {}
        for ordinal, item in enumerate((seed_frame, closed, opened, *followup), 1):
            raw = item.model_dump(mode="json")
            response = client.post(path + "/evaluate", json=raw)
            assert response.status_code == 200, response.json()
            result = response.json()
            state, nodes = result["state"], result["nodes"]
            assert (state["run_id"], state["evaluation_seq"], state["evaluation_at"]) == (
                run_id,
                ordinal,
                raw["evaluation_at"],
            )
            assert (state["reset_epoch"], state["cycle"]) == (
                (0, monday) if item == seed_frame else (1, tuesday)
            )
            assert not state["stopped"] and not state["pending"] and not state["emitted"]
            assert result["refresh_requests"] == result["new_intents"] == []
            row = (run_id, item.event_id, ordinal, canonical_sha256(raw), raw, result)
            if item == closed:
                assert not state["memory"] and not state["watermarks"]
                assert not result["source_quality_ok"]
                truth, accepted = "UNEVALUATED", False
                assert nodes["level"]["reason"] == "outside_regular_session"
            else:
                original = raw["observations"][0]
                id_ = original["observation_id"]
                accepted = id_ != late.observation_id
                truth = "TRUE" if accepted else "UNKNOWN"
                assert nodes["level"]["reason"] == ("evaluated" if accepted else "invalid_input")
                value = original["value"] if accepted else None
                assert nodes["level"]["value"] == value
                assert state["memory"]["level"]["baseline"] == value
                assert state["watermarks"] == (
                    {mark: [original["source_event_at"], id_]} if accepted else {}
                )
                latch = state["memory"]["hold"]
                assert (latch["hits"], latch["armed"], latch["last_ref"], latch["expires"]) == (
                    int(accepted),
                    not accepted,
                    canonical_sha256([id_]) if accepted else None,
                    None,
                )
                refs[id_] = canonical_sha256(original)
                if not accepted:
                    # Prove the distinct raw late source was durably audited
                    # before the same run receives its valid replacement.
                    with psycopg.connect(dry) as conn:
                        assert (
                            conn.execute(
                                "SELECT run_id,event_id,evaluation_seq,input_hash,input,result "
                                "FROM workflow.evaluations WHERE run_id=%s AND evaluation_seq=%s",
                                (run_id, ordinal),
                            ).fetchone()
                            == row
                        )
                        assert conn.execute(
                            "SELECT observation_id,content_hash FROM workflow.observation_refs "
                            "WHERE run_id=%s ORDER BY observation_id",
                            (run_id,),
                        ).fetchall() == sorted(refs.items())
            allowed_refs = [raw["observations"][0]["observation_id"]] if accepted else []
            assert result["source_quality_ok"] is accepted
            assert {(n["raw"], n["effective"]) for n in nodes.values()} == {(truth, truth)}
            assert all(n["input_refs"] == allowed_refs for n in nodes.values())
            originals.append(result)
            evaluations.append(row)
            if item != recovery:
                replays.append((path, raw, result))
        history = client.get(path + "/evaluations")
        assert history.status_code == 200 and history.json() == {
            "data": originals,
            "next_cursor": None,
        }
        imports.append((run_id, OWNER, graph.workflow_id, 1, "imported", payload, digest))
        runs.append(
            (run_id, OWNER, graph.workflow_id, 1, digest, payload, state, len(originals), False)
        )
        observations.extend((run_id, id_, hash_) for id_, hash_ in sorted(refs.items()))

    durable = (
        [(graph.workflow_id, OWNER, 1)],
        [(graph.workflow_id, 1, record["approval_hash"], record["data"])],
        imports,
        runs,
        evaluations,
        observations,
        (0, 0, 0, 0, 0),
    )
    assert sequence_ledger(app, dry) == durable
    for path, body, original in replays:
        retry = client.post(path + "/evaluate", json=body)
        assert retry.status_code == 200 and retry.json() == original
    assert sequence_ledger(app, dry) == durable


@pytest.mark.integration
def test_multiday_latch_survives_close_but_continuous_wait_restarts(sequence_owner):
    """An unexpired latch does not carry its downstream Wait through closure."""
    client, app, dry = sequence_owner
    ttl, wait_seconds = 86_400, 30
    graph = Graph.model_validate(
        {
            "workflow_id": "held-across-session-close",
            "workflow_version": 1,
            "name": "Latch and regular-session Wait",
            "reset_policy": {"business_days": 5, "calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "level",
                    "indicator",
                    series_id="signal",
                    unit="index",
                    threshold="10",
                    freshness_seconds=ttl,
                ),
                node("hold", "latch", hits=1, expires_seconds=ttl),
                node("wait", "wait", seconds=wait_seconds),
                node("out", "condition_result"),
            ],
            "edges": [edge("level", "hold"), edge("hold", "wait"), edge("wait", "out")],
        }
    )
    record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
    saved = client.put(
        ROOT + "/workflows/" + graph.workflow_id,
        json={"expected_version": 0, "definition": record["data"]},
    )
    assert saved.status_code == 200 and saved.json() == record
    close = datetime(2026, 11, 30, 21, tzinfo=UTC)
    opened = datetime(2026, 12, 1, 14, 30, tzinfo=UTC)
    seeded = close - timedelta(seconds=40)
    due = opened + timedelta(seconds=wait_seconds)
    expires = seeded + timedelta(seconds=ttl)
    cycle = {"first_open": "2026-11-30T14:30:00Z", "last_close": "2026-12-04T21:00:00Z"}
    assert seeded < close < opened < due < expires

    def frame(label, at, value):
        return Evaluation(
            event_id=label,
            evaluation_at=at,
            observations=(
                Observation(
                    series_id="signal",
                    observation_id="original-" + label,
                    unit="index",
                    value=value,
                    source_event_at=at,
                    available_at=at,
                    quality="fixture",
                ),
            ),
        )

    initial = frame("seed", seeded, "11")
    preclose = frame("before-close", close - timedelta(milliseconds=1), "9")
    # The prior sample's scalar TTL alone would still allow it at reopen.
    assert fresh(preclose.observations[0], opened, "index", ttl)
    boundary = Evaluation(event_id="exact-close", evaluation_at=close)
    next_session = (
        frame("reopen", opened, "9"),
        frame("before-wait-due", due - timedelta(milliseconds=1), "9"),
        frame("wait-due", due, "9"),
    )
    expected = {
        "seed": (seeded, "FALSE"),
        "before-close": (seeded, "TRUE"),
        "reopen": (opened, "FALSE"),
        "before-wait-due": (opened, "FALSE"),
        "wait-due": (opened, "TRUE"),
    }
    payload = {"graph": record["data"], "children": [], "groups": []}
    digest = canonical_sha256(payload)
    original_hit = canonical_sha256([initial.observations[0].observation_id])
    mark = canonical_sha256(["series", "signal"])
    imports, runs, evaluations, observations, replays = [], [], [], [], []
    for run_id, boundary_frames in (
        ("held-wait-catch-up", ()),
        ("held-wait-exact-close", (boundary,)),
    ):
        started = client.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "approval_hash": record["approval_hash"],
            },
        )
        assert started.status_code == 200 and started.json()["evaluation_seq"] == 0
        path = ROOT + "/dry-runs/" + run_id
        originals, refs = [], {}
        for ordinal, item in enumerate((initial, preclose, *boundary_frames, *next_session), 1):
            raw = item.model_dump(mode="json")
            response = client.post(path + "/evaluate", json=raw)
            assert response.status_code == 200, response.json()
            result = response.json()
            state, nodes = result["state"], result["nodes"]
            assert (state["run_id"], state["evaluation_seq"], state["evaluation_at"]) == (
                run_id,
                ordinal,
                raw["evaluation_at"],
            )
            assert (state["reset_epoch"], state["cycle"]) == (0, cycle)
            assert not state["stopped"] and not state["pending"] and not state["emitted"]
            assert result["refresh_requests"] == result["new_intents"] == []
            hold = state["memory"]["hold"]
            assert (hold["hits"], hold["armed"], hold["last_ref"]) == (
                1,
                item != initial,
                original_hit,
            )
            assert datetime.fromisoformat(hold["expires"]) == expires
            if ordinal > 2:
                assert hold == originals[1]["state"]["memory"]["hold"]

            if item == boundary:
                for key in ("memory", "watermarks"):
                    assert state[key] == originals[-1]["state"][key]
                assert not result["source_quality_ok"]
                assert {(n["raw"], n["effective"], n["reason"]) for n in nodes.values()} == {
                    ("UNEVALUATED", "UNEVALUATED", "outside_regular_session")
                }
                assert all(not n["input_refs"] for n in nodes.values())
            else:
                sample = raw["observations"][0]
                id_ = sample["observation_id"]
                raw_truth = "TRUE" if item == initial else "FALSE"
                assert (nodes["level"]["raw"], nodes["level"]["effective"]) == (
                    raw_truth,
                    raw_truth,
                )
                assert (
                    nodes["hold"]["raw"],
                    nodes["hold"]["effective"],
                    nodes["hold"]["hits"],
                ) == (
                    raw_truth,
                    "TRUE",
                    1,
                )
                since, output = expected[item.event_id]
                assert datetime.fromisoformat(state["memory"]["wait"]["since"]) == since
                assert (
                    nodes["wait"]["raw"],
                    nodes["wait"]["effective"],
                    nodes["wait"]["reason"],
                ) == (
                    "TRUE",
                    output,
                    "wait",
                )
                assert nodes["out"]["effective"] == output
                assert result["source_quality_ok"]
                assert all(n["input_refs"] == [id_] for n in nodes.values())
                assert state["watermarks"] == {mark: [sample["source_event_at"], id_]}
                refs[id_] = canonical_sha256(sample)
            originals.append(result)
            evaluations.append((run_id, item.event_id, ordinal, canonical_sha256(raw), raw, result))
            if item not in (initial, next_session[-1]):
                replays.append((path, raw, result))
        detail = client.get(path + "/detail")
        assert detail.status_code == 200 and detail.json()["clock"]["status"] == "manual"
        history = client.get(path + "/evaluations")
        assert history.status_code == 200 and history.json() == {
            "data": originals,
            "next_cursor": None,
        }
        imports.append((run_id, OWNER, graph.workflow_id, 1, "imported", payload, digest))
        runs.append(
            (run_id, OWNER, graph.workflow_id, 1, digest, payload, state, len(originals), False)
        )
        observations.extend((run_id, id_, hash_) for id_, hash_ in sorted(refs.items()))

    durable = (
        [(graph.workflow_id, OWNER, 1)],
        [(graph.workflow_id, 1, record["approval_hash"], record["data"])],
        imports,
        runs,
        evaluations,
        observations,
        (0, 0, 0, 0, 0),
    )
    assert sequence_ledger(app, dry) == durable
    for path, body, original in replays:
        retry = client.post(path + "/evaluate", json=body)
        assert retry.status_code == 200 and retry.json() == original
    assert sequence_ledger(app, dry) == durable


@pytest.mark.integration
def test_parent_interrupt_stays_terminal_when_pinned_child_is_unknown(sequence_owner):
    """Independent parent Stop does not depend on a ready pinned child input."""
    client, app, dry = sequence_owner
    policy = {"business_days": 1, "calendar_version": XNYS_VERSION}

    def condition(id_, series, threshold="10"):
        return node(
            id_,
            "indicator",
            series_id=series,
            unit="index",
            threshold=threshold,
            freshness_seconds=10,
        )

    def child_version(version):
        return Graph.model_validate(
            {
                "workflow_id": "interrupt-child",
                "workflow_version": version,
                "name": "Child input revision",
                "reset_policy": policy,
                "nodes": [
                    condition("signal", f"child-v{version}"),
                    node("out", "condition_result"),
                ],
                "edges": [edge("signal", "out")],
            }
        )

    child, latest = child_version(1), child_version(2)
    branch_names = ("true", "false", "unknown")
    parent = Graph.model_validate(
        {
            "workflow_id": "interrupt-parent",
            "workflow_version": 1,
            "name": "Independent Stop with pinned child",
            "reset_policy": policy,
            "nodes": [
                node(
                    "child",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                ),
                node("select", "branch"),
                *(node("on-" + port, "condition_result") for port in branch_names),
                condition("halt", "halt", "1"),
                node("interrupt", "stop"),
            ],
            "edges": [
                edge("child", "select"),
                *(edge("select", "on-" + port, port) for port in branch_names),
                edge("halt", "interrupt"),
            ],
        }
    )

    versions = []

    def publish(graph, expected):
        record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
        saved = client.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": expected, "definition": record["data"]},
        )
        assert saved.status_code == 200 and saved.json() == record
        versions.append(
            (graph.workflow_id, graph.workflow_version, record["approval_hash"], record["data"])
        )
        return record

    pinned = publish(child, 0)
    parent_pin = publish(parent, 0)
    latest_pin = publish(latest, 1)
    child_url = ROOT + "/workflows/" + child.workflow_id
    assert latest_pin["approval_hash"] != pinned["approval_hash"]
    for path, version in ((child_url, latest_pin), (child_url + "?version=1", pinned)):
        response = client.get(path)
        assert response.status_code == 200 and response.json() == version

    start_at = datetime(2026, 11, 27, 15, tzinfo=UTC)

    def frame(label, offset, halt, series, value):
        at = start_at + timedelta(seconds=offset)
        return Evaluation(
            event_id=label,
            evaluation_at=at,
            observations=tuple(
                Observation(
                    series_id=series_id,
                    observation_id=id_,
                    unit="index",
                    value=sample,
                    source_event_at=at,
                    available_at=at,
                    quality="fixture",
                )
                for series_id, id_, sample in (
                    ("halt", f"{label}-halt-{halt}", halt),
                    (series, f"{label}-{series}", value),
                )
            ),
        )

    seed = frame("seed", 0, "0", "child-v1", "9")
    missing = frame("missing-pinned", 1, "0", "child-v2", "11")
    terminal = frame("missing-pinned", 1, "1", "child-v2", "11")
    recovery = frame("fresh-pinned", 2, "0", "child-v1", "11")
    assert missing.observations[1] == terminal.observations[1]
    # This observation would actually make the latest definition TRUE.
    other = evaluate(latest, RunState(run_id="counterfactual"), missing)
    assert other.source_quality_ok and other.nodes["out"].effective == Truth.TRUE
    assert other.nodes["out"].input_refs == (missing.observations[1].observation_id,)

    payload = {"graph": parent_pin["data"], "children": [pinned["data"]], "groups": []}
    digest = canonical_sha256(payload)
    halt_mark = canonical_sha256(["series", "halt"])
    pinned_mark = canonical_sha256(["series", "child-v1"])
    imports, runs, evaluations, observations, replays = [], [], [], [], []
    control_id, stopped_id = "nested-interrupt-control", "nested-interrupt-stopped"
    for run_id, events in (
        (control_id, (seed, missing, recovery)),
        (stopped_id, (seed, terminal)),
    ):
        started = client.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": parent.workflow_id,
                "workflow_version": 1,
                "approval_hash": parent_pin["approval_hash"],
            },
        )
        assert started.status_code == 200 and started.json()["evaluation_seq"] == 0
        path = ROOT + "/dry-runs/" + run_id
        originals, refs = [], []
        for ordinal, item in enumerate(events, 1):
            raw = item.model_dump(mode="json")
            response = client.post(path + "/evaluate", json=raw)
            assert response.status_code == 200, response.json()
            result = response.json()
            state, nodes = result["state"], result["nodes"]
            halt_sample, child_sample = raw["observations"]
            stopped = item == terminal
            unknown = ordinal == 2
            child_truth = "UNKNOWN" if unknown else "FALSE" if item == seed else "TRUE"
            child_refs = [] if unknown else [child_sample["observation_id"]]
            assert result["source_quality_ok"] is (not unknown)
            assert result["refresh_requests"] == result["new_intents"] == []
            assert not state["pending"] and not state["emitted"]
            assert (
                state["run_id"],
                state["evaluation_seq"],
                state["evaluation_at"],
                state["stopped"],
                state["stop_reason"],
            ) == (run_id, ordinal, raw["evaluation_at"], stopped, "interrupt" if stopped else None)
            halt_truth = "TRUE" if stopped else "FALSE"
            for name in ("halt", "interrupt"):
                assert (
                    nodes[name]["raw"],
                    nodes[name]["effective"],
                    nodes[name]["input_refs"],
                ) == (
                    halt_truth,
                    halt_truth,
                    [halt_sample["observation_id"]],
                )
            assert nodes["child"]["reason"] == "child:condition_result"
            for name in ("child", "select"):
                assert (
                    nodes[name]["raw"],
                    nodes[name]["effective"],
                    nodes[name]["input_refs"],
                ) == (
                    child_truth,
                    child_truth,
                    child_refs,
                )
            assert nodes["select"]["selected_port"] is None
            # The terminal evaluation retains pure condition projections.
            # Stop does not depend on them, and prevents subsequent evaluation.
            for port in branch_names:
                branch = nodes["on-" + port]
                assert branch["effective"] == ("TRUE" if port.upper() == child_truth else "SKIPPED")
            nested = state["children"]["child"]
            assert (nested["run_id"], nested["evaluation_seq"], nested["evaluation_at"]) == (
                canonical_sha256([run_id, "child"]),
                ordinal,
                raw["evaluation_at"],
            )
            assert not nested["stopped"]  # A nested condition state, not a separately managed run.
            accepted_pin = seed.observations[1].model_dump(mode="json") if unknown else child_sample
            watermark = [accepted_pin["source_event_at"], accepted_pin["observation_id"]]
            assert nested["watermarks"] == {pinned_mark: watermark}
            assert state["watermarks"] == {
                pinned_mark: watermark,
                halt_mark: [halt_sample["source_event_at"], halt_sample["observation_id"]],
            }
            if unknown:
                assert nested["memory"]["signal"]["last_ref"] is None
            originals.append(result)
            evaluations.append((run_id, item.event_id, ordinal, canonical_sha256(raw), raw, result))
            refs.extend(
                (run_id, o["observation_id"], canonical_sha256(o)) for o in raw["observations"]
            )
            if item != recovery:
                replays.append((path, raw, result))

        if run_id == stopped_id:
            blocked = client.post(path + "/evaluate", json=recovery.model_dump(mode="json"))
            assert (
                blocked.status_code == 409 and blocked.json()["error"]["message"] == "run stopped"
            )
        detail = client.get(path + "/detail")
        assert detail.status_code == 200 and detail.json()["definition"] == parent_pin
        assert detail.json()["latest"] == originals[-1]
        history = client.get(path + "/evaluations")
        assert history.status_code == 200 and history.json() == {
            "data": originals,
            "next_cursor": None,
        }
        imports.append((run_id, OWNER, parent.workflow_id, 1, "imported", payload, digest))
        runs.append(
            (
                run_id,
                OWNER,
                parent.workflow_id,
                1,
                digest,
                payload,
                state,
                len(originals),
                state["stopped"],
            )
        )
        observations.extend(sorted(refs))

    durable = (
        [(child.workflow_id, OWNER, 2), (parent.workflow_id, OWNER, 1)],
        sorted(versions),
        imports,
        runs,
        evaluations,
        observations,
        (0, 0, 0, 0, 1),
    )
    assert sequence_ledger(app, dry) == durable
    for path, body, original in replays:
        retry = client.post(path + "/evaluate", json=body)
        assert retry.status_code == 200 and retry.json() == original
    assert sequence_ledger(app, dry) == durable
    with psycopg.connect(dry) as conn:
        assert conn.execute("SELECT run_id,reason FROM workflow.stop_audit").fetchall() == [
            (stopped_id, "interrupt")
        ]


@pytest.mark.integration
def test_gated_sibling_call_builds_its_own_pinned_child_baseline(sequence_owner):
    """Two paths through the same saved child never share progress."""
    client, app, dry = sequence_owner
    policy = {"business_days": 1, "calendar_version": XNYS_VERSION}
    child = Graph.model_validate(
        {
            "workflow_id": "sibling-crossing-child",
            "workflow_version": 1,
            "name": "Sibling crossing evidence",
            "reset_policy": policy,
            "nodes": [
                node(
                    "cross",
                    "indicator",
                    series_id="signal",
                    unit="index",
                    threshold="10",
                    freshness_seconds=10,
                    trigger="cross_up",
                ),
                node("hold", "latch", hits=1, expires_seconds=60),
                node("out", "condition_result"),
            ],
            "edges": [edge("cross", "hold"), edge("hold", "out")],
        }
    )
    pin = {
        "workflow_id": child.workflow_id,
        "workflow_version": 1,
        "approval_hash": child.approval_hash(),
    }
    parent = Graph.model_validate(
        {
            "workflow_id": "sibling-gated-parent",
            "workflow_version": 1,
            "name": "Independent call path state",
            "reset_policy": policy,
            "nodes": [
                node("enable", "indicator", series_id="enable", unit="index", threshold="1"),
                node("left", "workflow_condition", **pin),
                node("right", "workflow_condition", **pin),
                node("left-out", "condition_result"),
                node("right-out", "condition_result"),
            ],
            "edges": [
                edge("enable", "right", target_port="activation"),
                edge("left", "left-out"),
                edge("right", "right-out"),
            ],
        }
    )
    versions = []
    for graph in (child, parent):
        record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
        saved = client.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": 0, "definition": record["data"]},
        )
        assert saved.status_code == 200 and saved.json() == record
        versions.append((graph.workflow_id, 1, record["approval_hash"], record["data"]))

    run_id = "sibling-path-isolation"
    path = ROOT + "/dry-runs/" + run_id
    started = client.post(
        ROOT + "/dry-runs",
        json={
            "run_id": run_id,
            "workflow_id": parent.workflow_id,
            "workflow_version": 1,
            "approval_hash": parent.approval_hash(),
        },
    )
    assert started.status_code == 200
    initial = RunState.model_validate(started.json())
    assert initial.run_id == run_id and initial.evaluation_seq == 0
    payload = {"graph": versions[1][3], "children": [versions[0][3]], "groups": []}
    digest = canonical_sha256(payload)
    with psycopg.connect(app) as conn:
        assert conn.execute(
            "SELECT child_id,child_version FROM control.workflow_references "
            "WHERE workflow_id=%s AND workflow_version=1",
            (parent.workflow_id,),
        ).fetchall() == [(child.workflow_id, 1)]

    start = datetime(2026, 11, 27, 15, tzinfo=UTC)
    values = (("0", "9"), ("0", "11"), ("1", "11"), ("1", "9"), ("1", "11"), ("0", "11"))
    # Each entry denotes inner raw crossing and the child's declared output.
    expected = (
        (("UNKNOWN", "UNKNOWN"), None),
        (("TRUE", "TRUE"), None),
        (("FALSE", "TRUE"), ("UNKNOWN", "UNKNOWN")),
        (("FALSE", "TRUE"), ("FALSE", "FALSE")),
        (("TRUE", "TRUE"), ("TRUE", "TRUE")),
        (("FALSE", "TRUE"), None),
    )
    originals, evaluations, observations = [], [], []
    for ordinal, (enabled, value) in enumerate(values, 1):
        at = start + timedelta(seconds=ordinal - 1)
        event = Evaluation(
            event_id=f"sibling-{ordinal}",
            evaluation_at=at,
            observations=tuple(
                Observation(
                    series_id=series,
                    observation_id=f"{series}-{ordinal}",
                    unit="index",
                    value=reading,
                    source_event_at=at,
                    available_at=at,
                    quality="fixture",
                )
                for series, reading in (("enable", enabled), ("signal", value))
            ),
        )
        raw = event.model_dump(mode="json")
        response = client.post(path + "/evaluate", json=raw)
        assert response.status_code == 200, response.json()
        result = response.json()
        assert result["state"]["evaluation_seq"] == ordinal and not result["state"]["stopped"]
        assert not result["state"]["emitted"] and not result["state"]["pending"]
        assert result["new_intents"] == result["refresh_requests"] == []
        originals.append(result)
        evaluations.append((run_id, event.event_id, ordinal, canonical_sha256(raw), raw, result))
        observations.extend(
            (run_id, o["observation_id"], canonical_sha256(o)) for o in raw["observations"]
        )
    history = client.get(path + "/evaluations")
    assert history.status_code == 200 and history.json() == {"data": originals, "next_cursor": None}

    durable = sequence_ledger(app, dry)
    assert durable == (
        [(child.workflow_id, OWNER, 1), (parent.workflow_id, OWNER, 1)],
        versions,
        [(run_id, OWNER, parent.workflow_id, 1, "imported", payload, digest)],
        [(run_id, OWNER, parent.workflow_id, 1, digest, payload, originals[-1]["state"], 6, False)],
        evaluations,
        sorted(observations),
        (0, 0, 0, 0, 0),
    )
    stored = durable[2][0][5]
    imported_parent = Graph.model_validate(stored["graph"])
    imported_child = Graph.model_validate(stored["children"][0])
    prior = initial
    for row, (left, right) in zip(durable[4], expected, strict=True):
        _, _, ordinal, _, raw, result = row
        event = Evaluation.model_validate(raw)
        trace = {}
        replay = evaluate(
            imported_parent,
            prior,
            event,
            workflows={(child.workflow_id, 1): imported_child},
            invocation_trace=trace,
        )
        assert replay.model_dump(mode="json") == result
        assert replay.state.reset_epoch == 0
        assert replay.source_quality_ok is (right is not None)
        assert set(trace) == ({("left",), ("right",)} if right else {("left",)})
        assert set(replay.state.children) == {p[0] for p in trace}
        signal_id = event.observations[1].observation_id
        for key, expected_child in (("left", left), ("right", right)):
            wrapper = replay.nodes[key]
            out = replay.nodes[key + "-out"]
            if expected_child is None:
                assert (wrapper.effective, wrapper.reason, wrapper.input_refs) == (
                    Truth.SKIPPED,
                    "inactive",
                    (),
                )
                assert out.effective == Truth.SKIPPED
                continue
            raw_truth, latched_truth = map(Truth, expected_child)
            invocation = trace[(key,)]
            assert invocation.source_quality_ok
            assert invocation.state == replay.state.children[key]
            assert invocation.state.run_id == canonical_sha256([run_id, key])
            assert invocation.state.evaluation_seq == ordinal - (2 if key == "right" else 0)
            assert invocation.state.evaluation_at == event.evaluation_at
            source, latch = invocation.nodes["cross"], invocation.nodes["hold"]
            assert (source.raw, source.effective, source.input_refs) == (
                raw_truth,
                raw_truth,
                (signal_id,),
            )
            assert (latch.raw, latch.effective) == (raw_truth, latched_truth)
            assert (wrapper.effective, wrapper.input_refs) == (latched_truth, (signal_id,))
            assert wrapper.reason == "child:condition_result" and out.effective == latched_truth
            crossing = invocation.state.memory["cross"]
            assert source.reason == "evaluated"
            assert crossing.baseline == ("9" if key == "left" else "11")
            assert crossing.last_value == event.observations[1].value
            assert crossing.last_ref == canonical_sha256([signal_id])
            first_hit = 2 if key == "left" else 5
            filled = ordinal >= first_hit
            memory = invocation.state.memory["hold"]
            # A later physical crossing updates A's dedupe ref at saturation,
            # but neither adds a hit nor extends A's original deadline.
            last_cross = 5 if ordinal >= 5 else first_hit
            assert latch.hits == memory.hits == int(filled)
            assert memory.last_ref == (
                canonical_sha256([f"signal-{last_cross}"]) if filled else None
            )
            assert memory.expires == (
                start + timedelta(seconds=first_hit - 1 + 60) if filled else None
            )
        if ordinal == 6:
            hold = replay.state.children["left"].memory["hold"]
            prior_hold = prior.children["left"].memory["hold"]
            assert hold == prior_hold.model_copy(update={"armed": True})
        prior = RunState.model_validate(result["state"])

    for index in (1, 2, 4, 5):
        _, _, _, _, raw, result = durable[4][index]
        retry = client.post(path + "/evaluate", json=raw)
        assert retry.status_code == 200 and retry.json() == result
    assert sequence_ledger(app, dry) == durable


@pytest.mark.integration
def test_ordinary_switch_does_not_fall_through_unknown_earliest_case(sequence_owner):
    client, app, dry = sequence_owner
    terminals = {
        "case_1": "first-out",
        "case_2": "second-out",
        "default": "default-out",
        "unknown": "diagnostic-out",
    }
    graph = Graph.model_validate(
        {
            "workflow_id": "s212-switch-priority",
            "workflow_version": 1,
            "name": "Ordered Switch with missing first input",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *(
                    node(
                        key,
                        "indicator",
                        series_id=key,
                        unit="index",
                        threshold="10",
                        freshness_seconds=10,
                    )
                    for key in ("a", "b")
                ),
                node("switch", "switch", case_count=2),
                *(node(id_, "condition_result") for id_ in terminals.values()),
            ],
            # Serialization must not decide CASE priority.
            "edges": [
                edge("b", "switch", target_port="case_2"),
                edge("a", "switch", target_port="case_1"),
                *(edge("switch", id_, port) for port, id_ in terminals.items()),
            ],
        }
    )
    record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
    assert [(e.source_node_id, e.target_port) for e in graph.edges[:2]] == [
        ("b", "case_2"),
        ("a", "case_1"),
    ]
    definition_path = ROOT + "/workflows/" + graph.workflow_id
    saved = client.put(definition_path, json={"expected_version": 0, "definition": record["data"]})
    assert saved.status_code == 200 and saved.json() == record

    run_id = "s212-ordered-switch"
    path = ROOT + "/dry-runs/" + run_id
    started = client.post(
        ROOT + "/dry-runs",
        json={
            "run_id": run_id,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": record["approval_hash"],
        },
    )
    initial = RunState(run_id=run_id)
    assert started.status_code == 200 and started.json() == initial.model_dump(mode="json")

    originals, rows, refs = [], [], []
    start = datetime(2026, 11, 27, 15, tzinfo=UTC)
    for seq, (a, b, selected) in enumerate(
        ((None, "11", "unknown"), ("9", "11", "case_2"), ("9", "9", "default")), 1
    ):
        stamp = start + timedelta(seconds=seq - 1)
        assert in_regular_session(stamp, XNYS_VERSION)
        observations = tuple(
            Observation(
                series_id=key,
                observation_id=f"s212-{key}-{seq}",
                unit="index",
                value=value,
                source_event_at=stamp,
                available_at=stamp,
                quality="fixture",
            )
            for key, value in (("b", b), ("a", a))
            if value is not None
        )
        assert all(fresh(item, stamp, "index", 10) for item in observations)
        event = Evaluation(
            event_id=f"s212-eval-{seq}", evaluation_at=stamp, observations=observations
        )
        raw = event.model_dump(mode="json")
        response = client.post(path + "/evaluate", json=raw)
        assert response.status_code == 200, response.json()
        result = response.json()
        nodes, state = result["nodes"], result["state"]
        assert (state["run_id"], state["evaluation_seq"], state["evaluation_at"]) == (
            run_id,
            seq,
            raw["evaluation_at"],
        )
        assert not state["stopped"] and state["reset_epoch"] == 0
        assert not state["emitted"] and not state["pending"]
        assert result["new_intents"] == result["refresh_requests"] == []
        assert result["source_quality_ok"] is (a is not None)

        provided = {item["series_id"]: item for item in raw["observations"]}
        assert list(provided) == (["b"] if a is None else ["b", "a"])
        for key, value in (("a", a), ("b", b)):
            evaluated = nodes[key]
            truth = "UNKNOWN" if value is None else "TRUE" if value == "11" else "FALSE"
            assert (
                evaluated["raw"],
                evaluated["effective"],
                evaluated["value"],
                evaluated["reason"],
                evaluated["input_refs"],
            ) == (
                truth,
                truth,
                value,
                "invalid_input" if value is None else "evaluated",
                [] if value is None else [provided[key]["observation_id"]],
            )
        assert state["watermarks"] == {
            canonical_sha256(["series", key]): [item["source_event_at"], item["observation_id"]]
            for key, item in provided.items()
        }
        ordered_refs = [provided[key]["observation_id"] for key in ("a", "b") if key in provided]
        decision = "UNKNOWN" if selected == "unknown" else "TRUE"
        switch = nodes["switch"]
        assert (
            switch["raw"],
            switch["effective"],
            switch["selected_port"],
            switch["reason"],
            switch["input_refs"],
        ) == (decision, decision, selected, f"switch:{selected}", ordered_refs)
        # A TRUE terminal identifies the selected path (including diagnostics),
        # not the Switch decision, source quality or any authority to act.
        for port, terminal in terminals.items():
            output = nodes[terminal]
            truth = "TRUE" if port == selected else "SKIPPED"
            assert (output["raw"], output["effective"], output["reason"], output["input_refs"]) == (
                truth,
                truth,
                "condition_result" if port == selected else "unselected_path",
                ordered_refs if port == selected else [],
            )

        originals.append(result)
        rows.append((run_id, event.event_id, seq, canonical_sha256(raw), raw, result))
        refs.extend(
            (run_id, item["observation_id"], canonical_sha256(item)) for item in raw["observations"]
        )

    payload = {"graph": record["data"], "groups": [], "children": []}
    digest = canonical_sha256(payload)
    ledger = sequence_ledger(app, dry)
    assert ledger == (
        [(graph.workflow_id, OWNER, 1)],
        [(graph.workflow_id, 1, record["approval_hash"], record["data"])],
        [(run_id, OWNER, graph.workflow_id, 1, "imported", payload, digest)],
        [(run_id, OWNER, graph.workflow_id, 1, digest, payload, originals[-1]["state"], 3, False)],
        rows,
        sorted(refs),
        (0, 0, 0, 0, 0),
    )

    def extra_rows():
        with psycopg.connect(dry) as conn:
            timestamps = conn.execute(
                "SELECT event_id,committed_at FROM workflow.evaluations ORDER BY evaluation_seq"
            ).fetchall()
            effects = conn.execute(
                "SELECT (SELECT count(*) FROM workflow.worker_pool),"
                "(SELECT count(*) FROM workflow.refresh_snapshots),"
                "(SELECT count(*) FROM workflow.market_captures)"
            ).fetchone()
        return timestamps, effects

    extra = extra_rows()
    assert len(extra[0]) == 3 and all(at is not None for _, at in extra[0])
    assert extra[1] == (0, 0, 0)
    pinned = client.get(definition_path, params={"version": 1})
    assert pinned.status_code == 200 and pinned.json() == record
    detail = client.get(path + "/detail")
    assert detail.status_code == 200 and detail.headers["Cache-Control"] == "no-store"
    assert (
        detail.json()["definition"] == record and detail.json()["state"] == originals[-1]["state"]
    )
    assert detail.json()["latest"] == originals[-1] and detail.json()["clock"]["status"] == "manual"
    history = {"data": originals, "next_cursor": None}
    read = client.get(path + "/evaluations")
    assert read.status_code == 200 and read.json() == history

    imported = Graph.model_validate(ledger[2][0][5]["graph"])
    prior = initial
    for _, _, _, _, raw, result in ledger[4]:
        rebuilt = evaluate(imported, prior, Evaluation.model_validate(raw))
        assert rebuilt.model_dump(mode="json") == result
        prior = RunState.model_validate(result["state"])
        retry = client.post(path + "/evaluate", json=raw)
        assert retry.status_code == 200 and retry.json() == result
    first = rows[0][4]
    changed = {**first, "observations": [{**first["observations"][0], "value": "9"}]}
    assert canonical_sha256(changed) != rows[0][3]
    conflict = client.post(path + "/evaluate", json=changed)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["message"] == "event idempotency payload mismatch"
    assert client.get(path + "/evaluations").json() == history
    assert client.get(path + "/detail").json() == detail.json()
    assert sequence_ledger(app, dry) == ledger and extra_rows() == extra


@pytest.mark.integration
def test_ordinary_pinned_loop_completion_stops_at_exact_timeout(sequence_owner):
    """The same qualified original completes just before, but not at, the deadline."""
    client, app, dry = sequence_owner
    policy = {"business_days": 1, "calendar_version": XNYS_VERSION}

    def body(version, threshold):
        return Graph.model_validate(
            {
                "workflow_id": "s214-loop-body",
                "workflow_version": version,
                "name": "Pinned loop body",
                "reset_policy": policy,
                "nodes": [
                    node(
                        "signal",
                        "indicator",
                        series_id="signal",
                        unit="index",
                        threshold=threshold,
                        freshness_seconds=10,
                    ),
                    node("out", "condition_result"),
                ],
                "edges": [edge("signal", "out")],
            }
        )

    child, newer = body(1, "10"), body(2, "25")
    parent = Graph.model_validate(
        {
            "workflow_id": "s214-loop-parent",
            "workflow_version": 1,
            "name": "Condition-only loop cutoff",
            "reset_policy": policy,
            "nodes": [
                node(
                    "loop",
                    "controlled_loop",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                    iterations=2,
                    timeout_seconds=3,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("loop", "out")],
        }
    )
    records, versions = {}, []
    for graph in (child, newer, parent):
        record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
        saved = client.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": graph.workflow_version - 1, "definition": record["data"]},
        )
        assert saved.status_code == 200 and saved.json() == record
        records[graph.approval_hash()] = record
        versions.append(
            (graph.workflow_id, graph.workflow_version, graph.approval_hash(), record["data"])
        )

    child_url = ROOT + "/workflows/" + child.workflow_id
    current = client.get(child_url)
    older = client.get(child_url, params={"version": 1})
    assert (current.status_code, current.json()) == (200, records[newer.approval_hash()])
    assert (older.status_code, older.json()) == (200, records[child.approval_hash()])
    parent_pin = records[parent.approval_hash()]
    payload = {"graph": parent_pin["data"], "groups": [], "children": [older.json()["data"]]}
    digest = canonical_sha256(payload)

    start = datetime(2026, 11, 27, 15, tzinfo=UTC)
    deadline = start + timedelta(seconds=3)
    ms = timedelta(milliseconds=1)
    before = deadline - ms
    stamps = (
        start,
        start + timedelta(seconds=1),
        deadline - 2 * ms,
        deadline + timedelta(seconds=1),
    )
    observations = tuple(
        Observation(
            series_id="signal",
            observation_id=f"s214-signal-{seq}",
            unit="index",
            value=value,
            source_event_at=stamp,
            available_at=before if seq == 3 else stamp,
            quality="fixture",
        )
        for seq, (stamp, value) in enumerate(zip(stamps, ("11", "9", "11", "12"), strict=True), 1)
    )
    assert in_regular_session(deadline, XNYS_VERSION)
    final_high = observations[2]
    assert final_high.available_at == before
    assert all(fresh(final_high, cut, "index", 10) for cut in (before, deadline))
    losing_pin = evaluate(
        newer,
        RunState(run_id="s214-v2-control"),
        Evaluation(event_id="s214-e3", evaluation_at=before, observations=(final_high,)),
    )
    assert losing_pin.source_quality_ok and losing_pin.nodes["out"].effective == Truth.FALSE

    mark = canonical_sha256(["series", "signal"])
    evidence = [canonical_sha256([o.observation_id]) for o in observations]
    imports, runs, rows, originals, reads = [], [], [], [], []
    for lane, cut in (("before", before), ("exact", deadline)):
        run_id = f"s214-{lane}"
        path = ROOT + "/dry-runs/" + run_id
        started = client.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": parent.workflow_id,
                "workflow_version": 1,
                "approval_hash": parent.approval_hash(),
            },
        )
        prior = RunState(run_id=run_id)
        assert (started.status_code, started.json()) == (200, prior.model_dump(mode="json"))
        invocation = canonical_sha256([run_id, 0, "loop", "s214-e1"])
        second_child_id = canonical_sha256([invocation, 1])
        history = []
        for seq, (stamp, sample) in enumerate(
            zip((start, stamps[1], cut, stamps[3]), observations, strict=True), 1
        ):
            assert in_regular_session(stamp, XNYS_VERSION) and fresh(sample, stamp, "index", 10)
            event = Evaluation(event_id=f"s214-e{seq}", evaluation_at=stamp, observations=(sample,))
            raw = event.model_dump(mode="json")
            response = client.post(path + "/evaluate", json=raw)
            assert response.status_code == 200, response.json()
            result = response.json()
            state, nodes = result["state"], result["nodes"]
            after = RunState.model_validate(state)
            assert (after.run_id, after.evaluation_seq, after.evaluation_at, after.reset_epoch) == (
                run_id,
                seq,
                stamp,
                0,
            )
            assert not after.stopped and not after.pending and not after.emitted
            assert result["refresh_requests"] == result["new_intents"] == []
            original = raw["observations"][0]
            # The root admits the immutable original before the Loop-specific deadline.
            assert state["watermarks"] == {
                mark: [original["source_event_at"], sample.observation_id]
            }
            originals.append((run_id, sample.observation_id, canonical_sha256(original)))
            expired = lane == "exact" and seq >= 3
            stage = 2 if lane == "before" and seq >= 3 else 1
            refs = [] if expired else [sample.observation_id]
            truth = "UNKNOWN" if expired else "TRUE" if stage == 2 else "FALSE"
            loop = nodes["loop"]
            assert (
                loop["raw"],
                loop["effective"],
                loop["reason"],
                loop["hits"],
                loop["input_refs"],
            ) == (
                "UNKNOWN" if expired else "FALSE" if seq == 2 else "TRUE",
                truth,
                "loop_timeout" if expired else f"loop:{stage}/2",
                stage,
                refs,
            )
            out = nodes["out"]
            assert (out["raw"], out["effective"], out["input_refs"]) == (truth, truth, refs)
            assert result["source_quality_ok"] is not expired
            memory = after.memory["loop"]
            assert (memory.stage, memory.since, memory.loop_invocation, memory.loop_seen_refs) == (
                stage,
                start,
                invocation,
                (evidence[0], evidence[2]) if stage == 2 else (evidence[0],),
            )
            if seq == 1:
                assert not after.children
            elif expired:
                # At the deadline, discard the live second child without resetting the loop.
                assert not after.children and memory == prior.memory["loop"]
            elif seq == 4:
                # A later fresh check does not replace the final child checkpoint.
                assert after.children == prior.children and memory == prior.memory["loop"]
            else:
                assert set(after.children) == {"loop"}
                inner = after.children["loop"]
                assert (inner.run_id, inner.evaluation_seq, inner.evaluation_at) == (
                    second_child_id,
                    seq - 1,
                    stamp,
                )
                assert inner.watermarks == {mark: (sample.source_event_at, sample.observation_id)}
                assert (inner.memory["signal"].last_ref, inner.memory["signal"].last_value) == (
                    evidence[seq - 1],
                    sample.value,
                )
            prior = after
            history.append(result)
            rows.append((run_id, event.event_id, seq, canonical_sha256(raw), raw, result))

        detail = client.get(path + "/detail")
        assert detail.status_code == 200 and detail.headers["Cache-Control"] == "no-store"
        assert detail.json()["definition"] == parent_pin and detail.json()["state"] == state
        assert (
            detail.json()["latest"] == history[-1] and detail.json()["clock"]["status"] == "manual"
        )
        page = client.get(path + "/evaluations")
        assert (page.status_code, page.json()) == (200, {"data": history, "next_cursor": None})
        reads.append((path, detail.json(), page.json()))
        imports.append((run_id, OWNER, parent.workflow_id, 1, "imported", payload, digest))
        runs.append((run_id, OWNER, parent.workflow_id, 1, digest, payload, state, 4, False))

    a, b = rows[2][4], rows[6][4]
    assert (
        a["evaluation_at"] != b["evaluation_at"] and {**a, "evaluation_at": b["evaluation_at"]} == b
    )
    ledger = sequence_ledger(app, dry)
    assert ledger == (
        [(child.workflow_id, OWNER, 2), (parent.workflow_id, OWNER, 1)],
        versions,
        imports,
        runs,
        rows,
        sorted(originals),
        (0, 0, 0, 0, 0),
    )

    def supplemental():
        with psycopg.connect(app) as conn:
            pins = conn.execute(
                "SELECT workflow_id,workflow_version,child_id,child_version "
                "FROM control.workflow_references ORDER BY workflow_id,workflow_version,child_id"
            ).fetchall()
        with psycopg.connect(dry) as conn:
            committed = conn.execute(
                "SELECT run_id,event_id,committed_at FROM workflow.evaluations "
                "ORDER BY run_id,evaluation_seq"
            ).fetchall()
            effects = conn.execute(
                "SELECT (SELECT count(*) FROM workflow.worker_pool),"
                "(SELECT count(*) FROM workflow.refresh_snapshots),"
                "(SELECT count(*) FROM workflow.market_captures)"
            ).fetchone()
        return pins, committed, effects

    extra = supplemental()
    assert extra[0] == [(parent.workflow_id, 1, child.workflow_id, 1)]
    assert len(extra[1]) == 8 and all(at is not None for _, _, at in extra[1])
    assert extra[2] == (0, 0, 0)
    for run_id, _, _, _, raw, result in rows:
        replay = client.post(ROOT + "/dry-runs/" + run_id + "/evaluate", json=raw)
        assert (replay.status_code, replay.json()) == (200, result)
    conflict = client.post(ROOT + "/dry-runs/s214-exact/evaluate", json=a)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["message"] == "event idempotency payload mismatch"
    for path, detail, page in reads:
        assert client.get(path + "/detail").json() == detail
        assert client.get(path + "/evaluations").json() == page
    assert sequence_ledger(app, dry) == ledger and supplemental() == extra

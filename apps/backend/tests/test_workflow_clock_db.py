"""Actual PG17 claims, fencing, independent CLI worker and authority changes."""

import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_workflow_core import NOW, edge, event, graph_data, nested_wait_graph, node
from test_workflow_db import IMAGE, ISSUER, ORIGIN, OWNER, ROOT, SCOPES
from test_workflow_loop import loop_graph
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import NY, XNYS_VERSION, Cycle, bounds, business_expiry
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.workflow_clock_cli import run_once
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.sessions import create_session


def assert_pinned_two_session_latch(client, app, dry):
    """Ordinary, durable historical fixture evaluations; no wall Clock enrollment."""
    policy = {"business_days": 20, "calendar_version": XNYS_VERSION}

    def indicator(id_):
        return node(
            id_, "indicator", series_id="signal", unit="index", threshold="10", freshness_seconds=5
        )

    def child_version(version, sessions):
        return Graph.model_validate(
            {
                "workflow_id": "two-session-child",
                "workflow_version": version,
                "name": "Pinned business expiry",
                "reset_policy": policy,
                "nodes": [
                    indicator("c"),
                    node("l", "latch", hits=1, expires_business_days=sessions),
                    node("out", "condition_result"),
                ],
                "edges": [edge("c", "l"), edge("l", "out")],
            }
        )

    child = child_version(1, 2)
    newer = child_version(2, 3)
    assert child.approval_hash() != newer.approval_hash()
    parent = Graph.model_validate(
        {
            "workflow_id": "two-session-parent",
            "workflow_version": 1,
            "name": "Pinned parent with independent indicator",
            "reset_policy": policy,
            "nodes": [
                node(
                    "child",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                ),
                indicator("continuous"),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("child", "both"), edge("continuous", "both"), edge("both", "out")],
        }
    )

    def save(g, expected):
        response = client.put(
            ROOT + "/workflows/" + g.workflow_id,
            json={"expected_version": expected, "definition": g.model_dump(mode="json")},
        )
        assert response.status_code == 200, response.json()
        assert response.json() == {
            "data": g.model_dump(mode="json"),
            "approval_hash": g.approval_hash(),
        }

    save(child, 0)
    save(parent, 0)
    run_id = "two-session-pinned"
    path = ROOT + "/dry-runs/" + run_id
    created = client.post(
        ROOT + "/dry-runs",
        json={
            "run_id": run_id,
            "workflow_id": parent.workflow_id,
            "workflow_version": 1,
            "approval_hash": parent.approval_hash(),
        },
    )
    assert created.status_code == 200, created.json()
    assert created.json()["evaluation_seq"] == 0
    payload = {
        "graph": parent.model_dump(mode="json"),
        "children": [child.model_dump(mode="json")],
        "groups": [],
    }
    digest = canonical_sha256(payload)

    def assert_imported_pin():
        with psycopg.connect(app) as c:
            assert c.execute(
                "SELECT owner_ref,workflow_id,workflow_version,status,payload,payload_hash "
                "FROM control.run_imports WHERE run_id=%s",
                (run_id,),
            ).fetchone() == (OWNER, parent.workflow_id, 1, "imported", payload, digest)
            assert c.execute(
                "SELECT child_id,child_version FROM control.workflow_references "
                "WHERE workflow_id=%s AND workflow_version=1 ORDER BY child_id",
                (parent.workflow_id,),
            ).fetchall() == [(child.workflow_id, 1)]

    assert_imported_pin()
    wednesday = datetime(2026, 11, 25, 15, tzinfo=UTC)
    cut = datetime(2026, 11, 27, 18, tzinfo=UTC)
    monday = datetime(2026, 11, 30, 15, tzinfo=UTC)
    deadline = datetime(2026, 12, 1, 21, tzinfo=UTC)
    assert bounds(date(2026, 11, 26), XNYS_VERSION) is None
    assert bounds(cut.date(), XNYS_VERSION) == (cut.replace(hour=14, minute=30), cut)
    assert bounds(deadline.date(), XNYS_VERSION) == (
        deadline.replace(hour=14, minute=30),
        deadline,
    )
    cycle = {"first_open": "2026-11-25T14:30:00Z", "last_close": "2026-12-23T21:00:00Z"}
    cuts = (
        (wednesday, "11", "TRUE", 1, False, cut),
        (cut - timedelta(milliseconds=1), "11", "TRUE", 1, False, cut),
        (cut, None, "UNEVALUATED", 1, False, cut),
        (monday, "11", "FALSE", 0, False, None),
        (monday + timedelta(seconds=1), "9", "FALSE", 0, True, None),
        (monday + timedelta(seconds=2), "11", "TRUE", 1, False, deadline),
    )
    inputs, originals, refs = [], [], []
    for seq, (at, value, effective, hits, armed, expires) in enumerate(cuts, 1):
        obs = ()
        if value is not None:
            observation = Observation(
                series_id="signal",
                observation_id=f"xnys-observation-{seq}",
                unit="index",
                value=value,
                source_event_at=at,
                available_at=at,
                quality="fixture",
            )
            obs = (observation,)
            refs.append(
                (observation.observation_id, canonical_sha256(observation.model_dump(mode="json")))
            )
        e = Evaluation(event_id=f"xnys-session-{seq}", evaluation_at=at, observations=obs)
        raw = e.model_dump(mode="json")
        response = client.post(path + "/evaluate", json=raw)
        assert response.status_code == 200, response.json()
        result = response.json()
        state = result["state"]
        nested = state["children"]["child"]
        memory = nested["memory"]["l"]
        assert state["evaluation_seq"] == seq
        assert nested["evaluation_seq"] == seq - (seq >= 3)
        assert nested["run_id"] == canonical_sha256([run_id, "child"])
        assert datetime.fromisoformat(state["evaluation_at"]) == at
        assert state["cycle"] == nested["cycle"] == cycle
        assert state["reset_epoch"] == nested["reset_epoch"] == 0 and not state["stopped"]
        assert state["pending"] == {} and state["emitted"] == []
        assert result["refresh_requests"] == result["new_intents"] == []
        assert (
            result["nodes"]["child"]["effective"]
            == result["nodes"]["out"]["effective"]
            == effective
        )
        stored_expiry = (
            None if memory["expires"] is None else datetime.fromisoformat(memory["expires"])
        )
        assert (memory["hits"], memory["armed"], stored_expiry) == (hits, armed, expires)
        if value is None:
            # Exact close is outside [open, close); no child call or clearance here.
            assert nested == originals[-1]["state"]["children"]["child"]
            assert not result["source_quality_ok"]
            assert {(v["raw"], v["effective"], v["reason"]) for v in result["nodes"].values()} == {
                ("UNEVALUATED", "UNEVALUATED", "outside_regular_session")
            }
        else:
            raw_truth = "TRUE" if value == "11" else "FALSE"
            assert result["source_quality_ok"]
            assert result["nodes"]["continuous"]["raw"] == raw_truth
            assert nested["memory"]["c"]["last_raw"] == raw_truth
        inputs.append(raw)
        originals.append(result)
        if seq == 1:
            save(newer, 1)
            latest = client.get(ROOT + "/workflows/" + child.workflow_id)
            assert latest.status_code == 200 and latest.json() == {
                "data": newer.model_dump(mode="json"),
                "approval_hash": newer.approval_hash(),
            }
            assert_imported_pin()

    def ledger():
        with psycopg.connect(dry) as c:
            return (
                c.execute(
                    "SELECT owner_ref,workflow_id,workflow_version,payload_hash,definition,state,"
                    "evaluation_seq,stopped FROM workflow.runs WHERE run_id=%s",
                    (run_id,),
                ).fetchone(),
                c.execute(
                    "SELECT event_id,evaluation_seq,input_hash,input,result "
                    "FROM workflow.evaluations WHERE run_id=%s ORDER BY evaluation_seq",
                    (run_id,),
                ).fetchall(),
                c.execute(
                    "SELECT observation_id,content_hash FROM workflow.observation_refs "
                    "WHERE run_id=%s ORDER BY observation_id",
                    (run_id,),
                ).fetchall(),
                c.execute(
                    "SELECT (SELECT count(*) FROM workflow.intents),"
                    "(SELECT count(*) FROM workflow.refresh_generations),"
                    "(SELECT count(*) FROM workflow.event_inbox),"
                    "(SELECT count(*) FROM workflow.clock_schedules)"
                ).fetchone(),
            )

    run, records, observations, writes = ledger()
    assert run == (OWNER, parent.workflow_id, 1, digest, payload, originals[-1]["state"], 6, False)
    assert records == [
        (raw["event_id"], seq, canonical_sha256(raw), raw, original)
        for seq, (raw, original) in enumerate(zip(inputs, originals, strict=True), 1)
    ]
    assert observations == refs
    assert writes == (0, 0, 0, 0)
    # Replay an old eligible event and the exact-close observation-free row
    # after Monday's rearm. An altered payload under the same event ID must fail.
    for idx in (1, 2):
        replay = client.post(path + "/evaluate", json=inputs[idx])
        assert replay.status_code == 200 and replay.json() == originals[idx]
    modified = {**inputs[1], "observations": [{**inputs[1]["observations"][0], "value": "9"}]}
    assert client.post(path + "/evaluate", json=modified).status_code == 409
    assert ledger() == (run, records, observations, writes)
    assert_imported_pin()
    retained = client.get(ROOT + "/workflows/" + child.workflow_id + "?version=1")
    assert retained.status_code == 200 and retained.json() == {
        "data": child.model_dump(mode="json"),
        "approval_hash": child.approval_hash(),
    }
    history = client.get(path + "/evaluations")
    assert history.status_code == 200 and history.json() == {"data": originals, "next_cursor": None}


def assert_managed_two_session_child_catchup(client, app, dry):
    """Consume one due historical schedule with the real Mode clock and pinned child."""
    with psycopg.connect(dry) as conn:
        sampled = store.db_now(conn)
    today = sampled.astimezone(NY).date()
    completed = []
    for days_ago in range(10):
        day = today - timedelta(days=days_ago)
        session = bounds(day, XNYS_VERSION)
        if session and session[1] < sampled:
            completed.append(session)
            if len(completed) == 2:
                break
    assert len(completed) == 2
    second, first = completed
    attained = first[0] + timedelta(minutes=30)
    due = second[1]
    assert first[0] < attained < first[1] < second[0] < due < sampled
    policy = {"business_days": 20, "calendar_version": XNYS_VERSION}

    def child_version(version, sessions):
        return Graph.model_validate(
            {
                "workflow_id": "managed-two-session-child",
                "workflow_version": version,
                "name": "Managed pinned two-session expiry",
                "reset_policy": policy,
                "nodes": [
                    node("level", "indicator", series_id="signal", unit="index", threshold="10"),
                    node("hold", "latch", hits=1, expires_business_days=sessions),
                    node("out", "condition_result"),
                ],
                "edges": [edge("level", "hold"), edge("hold", "out")],
            }
        )

    child, newer = child_version(1, 2), child_version(2, 20)
    parent = Graph.model_validate(
        {
            "workflow_id": "managed-two-session-parent",
            "workflow_version": 1,
            "name": "Managed pinned child expiry",
            "reset_policy": policy,
            "nodes": [
                node(
                    "child",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("child", "out")],
        }
    )

    def publish(graph, expected):
        record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
        saved = client.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": expected, "definition": record["data"]},
        )
        assert saved.status_code == 200 and saved.json() == record
        return record

    pinned = publish(child, 0)
    root = publish(parent, 0)
    latest = publish(newer, 1)
    child_url = ROOT + "/workflows/" + child.workflow_id
    assert pinned["approval_hash"] != latest["approval_hash"]
    assert client.get(child_url).json() == latest
    assert client.get(child_url + "?version=1").json() == pinned

    run_id = "clock-two-session-catch-up"
    path = ROOT + "/dry-runs/" + run_id
    created = client.post(
        ROOT + "/dry-runs",
        json={
            "run_id": run_id,
            "workflow_id": parent.workflow_id,
            "workflow_version": 1,
            "approval_hash": root["approval_hash"],
        },
    )
    assert created.status_code == 200 and created.json()["evaluation_seq"] == 0
    obs = Observation(
        series_id="signal",
        observation_id="clock-business-attainment",
        unit="index",
        value="11",
        source_event_at=attained,
        available_at=attained,
        quality="fixture",
    )
    event = Evaluation(event_id="business-attained", evaluation_at=attained, observations=(obs,))
    raw = event.model_dump(mode="json")
    seed = client.post(path + "/evaluate", json=raw)
    assert seed.status_code == 200, seed.json()
    awarded = seed.json()
    assert awarded["source_quality_ok"] and awarded["nodes"]["out"]["effective"] == "TRUE"
    assert awarded["new_intents"] == awarded["refresh_requests"] == []
    prior = awarded["state"]
    nested = prior["children"]["child"]
    hold = nested["memory"]["hold"]
    assert (hold["hits"], hold["armed"], hold["last_ref"]) == (
        1,
        False,
        canonical_sha256([obs.observation_id]),
    )
    assert datetime.fromisoformat(hold["expires"]) == due
    cycle_end = datetime.fromisoformat(prior["cycle"]["last_close"])
    assert datetime.fromisoformat(prior["cycle"]["first_open"]) == first[0]
    assert (
        business_expiry(attained, 20, XNYS_VERSION, Cycle.model_validate(prior["cycle"]))
        == cycle_end
    )
    assert prior["cycle"] == nested["cycle"] and prior["reset_epoch"] == nested["reset_epoch"] == 0
    assert due < sampled < cycle_end

    imported = {"graph": root["data"], "children": [pinned["data"]], "groups": []}
    digest = canonical_sha256(imported)

    def pin_and_auth():
        with psycopg.connect(app) as conn:
            assert conn.execute(
                "SELECT owner_ref,workflow_id,workflow_version,status,payload,payload_hash "
                "FROM control.run_imports WHERE run_id=%s",
                (run_id,),
            ).fetchone() == (OWNER, parent.workflow_id, 1, "imported", imported, digest)
            return conn.execute(
                "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s", (OWNER,)
            ).fetchone()[0]

    auth_version = pin_and_auth()
    denied = client.post(path + "/clock")
    assert denied.status_code == 409
    assert denied.json()["error"]["message"] == "wall clock requires a recent real-time fixture run"
    assert client.get(path + "/clock").json()["status"] == "manual"
    # Reconstruct only the persisted schedule for the historical fixture.
    # Its due time is derived by the existing scheduler, not written as N=2 here.
    with psycopg.connect(dry) as conn:
        payload, state = store._run(conn, OWNER, run_id, digest)
        assert payload.graph == parent and payload.children == (child,)
        assert state.model_dump(mode="json") == prior
        conn.execute(
            "INSERT INTO workflow.clock_schedules(run_id,auth_version,status,next_due) "
            "VALUES (%s,%s,'active',%s)",
            (run_id, auth_version, cycle_end),
        )
        store._reschedule_clock(conn, state, payload)

    def snapshot():
        with psycopg.connect(dry) as conn:
            return (
                conn.execute(
                    "SELECT state,evaluation_seq,stopped FROM workflow.runs WHERE run_id=%s",
                    (run_id,),
                ).fetchone(),
                conn.execute(
                    "SELECT event_id,evaluation_seq,input_hash,input,result "
                    "FROM workflow.evaluations WHERE run_id=%s ORDER BY evaluation_seq",
                    (run_id,),
                ).fetchall(),
                conn.execute(
                    "SELECT observation_id,content_hash FROM workflow.observation_refs "
                    "WHERE run_id=%s",
                    (run_id,),
                ).fetchall(),
                conn.execute(
                    "SELECT status,auth_version,fence,next_due,last_tick,"
                    "lease_owner,lease_until,reason "
                    "FROM workflow.clock_schedules WHERE run_id=%s",
                    (run_id,),
                ).fetchone(),
                conn.execute(
                    "SELECT (SELECT count(*) FROM workflow.intents),"
                    "(SELECT count(*) FROM workflow.refresh_generations),"
                    "(SELECT count(*) FROM workflow.refresh_snapshots),"
                    "(SELECT count(*) FROM workflow.event_inbox),"
                    "(SELECT count(*) FROM workflow.stop_audit),"
                    "(SELECT count(*) FROM workflow.worker_pool)"
                ).fetchone(),
            )

    baseline = (
        (prior, 1, False),
        [(event.event_id, 1, canonical_sha256(raw), raw, awarded)],
        [(obs.observation_id, canonical_sha256(obs.model_dump(mode="json")))],
        ("active", auth_version, 1, due, None, None, None, None),
        (0, 0, 0, 0, 0, 0),
    )
    assert snapshot() == baseline
    assert client.get(path + "/clock").json()["due_now"] is True
    with psycopg.connect(dry) as conn:
        before = store.db_now(conn)
    assert run_once(app, dry, "managed-two-session-catch-up") == "active"
    with psycopg.connect(dry) as conn:
        after = store.db_now(conn)

    durable = snapshot()
    records = durable[1]
    assert len(records) == 2
    _, _, _, raw_tick, transition = records[1]
    at = datetime.fromisoformat(raw_tick["evaluation_at"])
    assert due < before <= at <= after < cycle_end
    tick_id = store.CLOCK_PREFIX + canonical_sha256([run_id, due.isoformat(), 1])
    assert raw_tick == Evaluation(event_id=tick_id, evaluation_at=at).model_dump(mode="json")

    clock_time = raw_tick["evaluation_at"]
    expected = {
        **prior,
        "evaluation_at": clock_time,
        "evaluation_seq": 2,
        "children": {
            "child": {
                **nested,
                "evaluation_at": clock_time,
                "evaluation_seq": 2,
                "memory": {**nested["memory"], "hold": {**hold, "hits": 0, "expires": None}},
            }
        },
    }
    assert transition["state"] == expected
    assert not transition["source_quality_ok"]
    assert transition["refresh_requests"] == transition["new_intents"] == []
    assert {
        id_: (node["raw"], node["effective"], node["reason"], node["input_refs"])
        for id_, node in transition["nodes"].items()
    } == {
        "child": ("UNEVALUATED", "UNEVALUATED", "clock_child_transition", []),
        "out": ("UNEVALUATED", "UNEVALUATED", "clock_only", []),
    }
    assert durable == (
        (expected, 2, False),
        [*baseline[1], (tick_id, 2, canonical_sha256(raw_tick), raw_tick, transition)],
        baseline[2],
        ("active", auth_version, 3, cycle_end, at, None, None, None),
        baseline[4],
    )
    assert run_once(app, dry, "managed-two-session-catch-up") == "idle"
    history = client.get(path + "/evaluations")
    assert history.status_code == 200 and history.json() == {
        "data": [awarded, transition],
        "next_cursor": None,
    }
    assert client.get(path + "/clock").json()["due_now"] is False
    assert snapshot() == durable and pin_and_auth() == auth_version
    print(
        f"N=2 pinned Clock: attained={attained} second_close={due} db_tick={at} reset={cycle_end}"
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "scenario", ["worker", "business-two-session", "managed-business-two-session"]
)
def test_clock_worker_lease_recovery_and_stop(monkeypatch, scenario):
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
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES),
            )
        with psycopg.connect(app) as c:
            sid, csrf = create_session(c, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
        with TestClient(create_app(), base_url=ORIGIN) as client:
            client.cookies.set("__Host-autoaxe-sid", sid)
            client.cookies.set("__Host-autoaxe-csrf", csrf)
            client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})
            if scenario == "business-two-session":
                assert_pinned_two_session_latch(client, app, dry)
                return
            if scenario == "managed-business-two-session":
                assert_managed_two_session_child_catchup(client, app, dry)
                return
            data = graph_data()
            data["reset_policy"]["calendar_version"] = XNYS_VERSION
            graph = Graph.model_validate(data)
            assert (
                client.put(
                    ROOT + "/workflows/" + graph.workflow_id,
                    json={"expected_version": 0, "definition": graph.model_dump(mode="json")},
                ).status_code
                == 200
            )

            def start(id_):
                assert (
                    client.post(
                        ROOT + "/dry-runs",
                        json={
                            "run_id": id_,
                            "workflow_id": graph.workflow_id,
                            "workflow_version": 1,
                            "approval_hash": graph.approval_hash(),
                        },
                    ).status_code
                    == 200
                )
                return ROOT + "/dry-runs/" + id_

            manual = start("manual-clock")
            assert client.get(manual + "/clock").json()["status"] == "manual"
            assert (
                client.post(manual + "/evaluate", json=event(0).model_dump(mode="json")).status_code
                == 200
            )
            assert client.post(manual + "/clock").status_code == 409
            url = start("worker-run")
            assert client.post(url + "/clock", headers={"X-CSRF-Token": "wrong"}).status_code == 403
            enrolled = client.post(url + "/clock")
            assert enrolled.status_code == 200, enrolled.json()
            assert enrolled.json()["status"] == "active"
            assert client.post(url + "/clock").json() == enrolled.json()
            assert (
                client.post(url + "/evaluate", json=event(0).model_dump(mode="json")).status_code
                == 409
            )

            def claim(i):
                with psycopg.connect(dry) as c:
                    return store.claim_clock(c, f"worker-{i}", lease_seconds=2)

            with ThreadPoolExecutor(max_workers=2) as pool:
                leases = list(pool.map(claim, (1, 2)))
            assert sum(x is not None for x in leases) == 1
            old = next(x for x in leases if x is not None)
            assert old.run_id == "worker-run"
            # Lease expiry is governed by PostgreSQL clock_timestamp(), not
            # the host process sleep duration. Observe the actual persisted
            # lease and due time before asserting fencing/reacquisition.
            deadline = time.monotonic() + 10
            with psycopg.connect(dry) as c:
                while True:
                    expired, due, owner, fence = c.execute(
                        "SELECT lease_until<=clock_timestamp(),next_due<=clock_timestamp(),"
                        "lease_owner,fence FROM workflow.clock_schedules WHERE run_id=%s",
                        (old.run_id,),
                    ).fetchone()
                    assert owner == old.worker and fence == old.fence and due
                    if expired:
                        break
                    assert time.monotonic() < deadline, (
                        "database lease did not expire within bounded observation"
                    )
                    time.sleep(0.05)
            with psycopg.connect(dry) as c:
                replacement = store.claim_clock(c, "replacement")
            assert replacement and replacement.fence > old.fence
            with psycopg.connect(dry) as c, pytest.raises(store.Conflict, match="lease stale"):
                store.consume_clock(c, old, authorized=True)
            with psycopg.connect(app) as a:
                assert store.check_clock_authority(a, replacement)
                with psycopg.connect(dry) as c:
                    assert store.consume_clock(c, replacement, authorized=True).status == "active"
            state = client.get(url).json()
            assert state["evaluation_seq"] == 1 and not state["emitted"]
            assert client.get(url + "/clock").json()["last_tick"] == state["evaluation_at"]
            assert client.get(manual).json()["evaluation_seq"] == 1
            assert (
                client.post(
                    url + "/evaluate",
                    json={**event(1).model_dump(mode="json"), "event_id": "clock:forged"},
                ).status_code
                == 409
            )
            with psycopg.connect(dry) as c:
                assert store.claim_clock(c, "idle") is None
                assert c.execute(
                    "SELECT count(*) FROM workflow.evaluations "
                    "WHERE run_id='worker-run' AND event_id LIKE 'clock:%'"
                ).fetchone() == (1,)
            stop = start("stop-worker")
            assert client.post(stop + "/clock").status_code == 200
            with psycopg.connect(dry) as c:
                lease = store.claim_clock(c, "stop-race")
            assert lease and lease.run_id == "stop-worker"
            assert client.post(stop + "/stop").json()["stopped"]
            with psycopg.connect(dry) as c, pytest.raises(store.Conflict, match="lease stale"):
                store.consume_clock(c, lease, authorized=True)
            assert client.get(stop + "/clock").json()["status"] == "stopped"
            cli = start("cli-worker")
            assert client.post(cli + "/clock").status_code == 200
            process = subprocess.run(
                [sys.executable, "-m", "autoaxe.entrypoints.workflow_clock_cli", "--once"],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            assert process.returncode == 0, process.stderr
            assert process.stdout.strip() == "clock worker: active"
            assert client.get(cli).json()["evaluation_seq"] == 1
            assert client.get(ROOT + "/dry-runs").json()["active_definitions"] == 0
            with psycopg.connect(dry) as c:
                store.worker_pulse(c, "clock", 2)
            overview = client.get(ROOT + "/dry-runs?limit=1")
            assert overview.status_code == 200, overview.json()
            assert overview.json()["active_definitions"] == 1
            assert overview.json()["active_runs"] == 2
            assert overview.json()["next_cursor"] is not None
            assert overview.json()["clock_pool_healthy"] is True
            with psycopg.connect(dry) as c:
                c.execute(
                    "UPDATE workflow.worker_pool SET "
                    "last_poll_at=clock_timestamp()-interval '2 min',"
                    "healthy_until=clock_timestamp()-interval '1 min' WHERE kind='clock'"
                )
            assert client.get(ROOT + "/dry-runs").json()["active_runs"] == 0
            # Reconstruct an already-enrolled run after an extended outage.
            # Direct fixture SQL is deliberate: public enrollment rejects historical
            # replay, and no production clock is modified by this test.
            outage = start("outage-worker")
            with psycopg.connect(dry) as c:
                db_at = store.db_now(c)
            day = db_at.astimezone(NY).date() - timedelta(days=1)
            for _ in range(10):
                session = bounds(day, XNYS_VERSION)
                if session is not None:
                    break
                day -= timedelta(days=1)
            else:
                pytest.fail("no prior reviewed session")
            prior = session[1] - timedelta(seconds=30)
            offset = int((prior - NOW).total_seconds())
            pending = client.post(outage + "/evaluate", json=event(offset).model_dump(mode="json"))
            assert pending.status_code == 200 and pending.json()["refresh_requests"]
            deadline = pending.json()["refresh_requests"][0]["deadline_at"]
            with psycopg.connect(dry) as c:
                c.execute(
                    "INSERT INTO workflow.clock_schedules(run_id,auth_version,status,next_due) "
                    "VALUES ('outage-worker',%s,'active',%s)",
                    (old.auth_version, deadline),
                )
            assert run_once(app, dry, "outage-recovery") == "active"
            recovered = client.get(outage).json()
            assert recovered["reset_epoch"] >= 1 and recovered["evaluation_seq"] == 2
            assert not recovered["memory"] and not recovered["pending"] and not recovered["emitted"]
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT status,finished_seq FROM workflow.refresh_generations "
                    "WHERE run_id='outage-worker'"
                ).fetchone() == ("expired", 2)
            # Keep the actual DB-clock integration deterministic across the
            # host's current trading hours: replay a prior regular session
            # inside a 20-session cycle and reconstruct a missed clock poll.
            # This is disposable fixture SQL, not public historical enrollment.
            for path in (url, cli, outage):
                assert client.post(path + "/stop").json()["stopped"]
            parent, children = nested_wait_graph()
            child = next(iter(children.values()))
            policy = {"business_days": 20, "calendar_version": XNYS_VERSION}
            child = Graph.model_validate({**child.model_dump(mode="json"), "reset_policy": policy})
            parent_body = parent.model_dump(mode="json")
            parent_body["reset_policy"] = policy
            for node_body in parent_body["nodes"]:
                if node_body["node_type"] == "workflow_condition":
                    node_body["config"]["approval_hash"] = child.approval_hash()
            parent = Graph.model_validate(parent_body)
            for definition in (child, parent):
                assert (
                    client.put(
                        ROOT + "/workflows/" + definition.workflow_id,
                        json={
                            "expected_version": 0,
                            "definition": definition.model_dump(mode="json"),
                        },
                    ).status_code
                    == 200
                )
            nested_id = "nested-clock-worker"
            nested_url = ROOT + "/dry-runs/" + nested_id
            assert (
                client.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": nested_id,
                        "workflow_id": parent.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": parent.approval_hash(),
                    },
                ).status_code
                == 200
            )
            evaluated = client.post(
                nested_url + "/evaluate", json=event(offset).model_dump(mode="json")
            )
            assert evaluated.status_code == 200, evaluated.json()
            nested_state = evaluated.json()["state"]
            latch = nested_state["children"]["child"]["memory"]["l"]
            assert latch["hits"] == 1
            assert nested_state["memory"]["wait"]["since"] is not None
            with psycopg.connect(app) as c:
                digest = store.check_import(c, OWNER, nested_id)
            with psycopg.connect(dry) as c:
                payload, state = store._run(c, OWNER, nested_id, digest)
                c.execute(
                    "INSERT INTO workflow.clock_schedules(run_id,auth_version,status,next_due) "
                    "VALUES (%s,%s,'active',%s)",
                    (nested_id, old.auth_version, state.cycle.last_close),
                )
                # Actual rescheduling from the pinned Imported child map, not
                # a manually supplied child deadline.
                store._reschedule_clock(c, state, payload)
                due = c.execute(
                    "SELECT next_due FROM workflow.clock_schedules WHERE run_id=%s",
                    (nested_id,),
                ).fetchone()[0]
                assert due == prior + timedelta(seconds=10)
            assert run_once(app, dry, "nested-expiry-recovery") == "active"
            persisted = client.get(nested_url).json()
            assert persisted["evaluation_seq"] == 2
            assert persisted["reset_epoch"] == nested_state["reset_epoch"]
            assert persisted["children"]["child"]["memory"]["l"]["hits"] == 0
            assert persisted["memory"]["wait"]["since"] is None
            assert not persisted["emitted"] and not persisted["pending"]
            assert client.post(nested_url + "/stop").json()["stopped"]
            # An unfinished controlled loop must schedule its pinned body's
            # earlier latch expiry, then catch up the loop timeout after an
            # outage without a new market observation or duplicate iteration.
            body_data = child.model_dump(mode="json")
            body_data["workflow_id"] = "loop-clock-body"
            body_data["nodes"].append(node("body-wait", "wait", seconds=20))
            body_data["edges"] = [edge("c", "l"), edge("l", "body-wait"), edge("body-wait", "out")]
            body = Graph.model_validate(body_data)
            loop = Graph.model_validate(
                {
                    **loop_graph(body, timeout=30).model_dump(mode="json"),
                    "workflow_id": "loop-clock-parent",
                    "reset_policy": policy,
                }
            )
            for definition in (body, loop):
                saved_definition = client.put(
                    ROOT + "/workflows/" + definition.workflow_id,
                    json={"expected_version": 0, "definition": definition.model_dump(mode="json")},
                )
                assert saved_definition.status_code == 200, saved_definition.json()
            loop_id = "loop-clock-worker"
            loop_url = ROOT + "/dry-runs/" + loop_id
            started = client.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": loop_id,
                    "workflow_id": loop.workflow_id,
                    "workflow_version": 1,
                    "approval_hash": loop.approval_hash(),
                },
            )
            assert started.status_code == 200, started.json()
            evaluated = client.post(
                loop_url + "/evaluate", json=event(offset - 60).model_dump(mode="json")
            )
            assert evaluated.status_code == 200, evaluated.json()
            original = evaluated.json()["state"]
            assert original["memory"]["loop"]["stage"] == 0
            assert original["children"]["loop"]["memory"]["l"]["hits"] == 1
            with psycopg.connect(app) as c:
                digest = store.check_import(c, OWNER, loop_id)
            with psycopg.connect(dry) as c:
                payload, state = store._run(c, OWNER, loop_id, digest)
                c.execute(
                    "INSERT INTO workflow.clock_schedules(run_id,auth_version,status,next_due) "
                    "VALUES (%s,%s,'active',%s)",
                    (loop_id, old.auth_version, state.cycle.last_close),
                )
                store._reschedule_clock(c, state, payload)
                assert c.execute(
                    "SELECT next_due FROM workflow.clock_schedules WHERE run_id=%s", (loop_id,)
                ).fetchone()[0] == prior - timedelta(seconds=50)
            assert run_once(app, dry, "loop-timeout-recovery") == "active"
            recovered_loop = client.get(loop_url).json()
            assert recovered_loop["evaluation_seq"] == 2
            assert recovered_loop["reset_epoch"] == original["reset_epoch"]
            assert recovered_loop["memory"]["loop"] == original["memory"]["loop"]
            assert not recovered_loop["children"] and not recovered_loop["emitted"]
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT result->'nodes'->'loop'->>'reason' FROM workflow.evaluations "
                    "WHERE run_id=%s AND evaluation_seq=2",
                    (loop_id,),
                ).fetchone() == ("clock_loop_timeout",)
                assert c.execute(
                    "SELECT next_due>clock_timestamp() FROM workflow.clock_schedules "
                    "WHERE run_id=%s",
                    (loop_id,),
                ).fetchone() == (True,)
            assert client.post(loop_url + "/stop").json()["stopped"]
            # Both new expiry modes use the pinned child's calendar/config,
            # not the latest registry version or the host's local time.
            for suffix, expiry, expected in (
                (
                    "absolute",
                    {"expires_at": (prior + timedelta(seconds=10)).isoformat()},
                    prior + timedelta(seconds=10),
                ),
                ("business", {"expires_business_days": 1}, session[1]),
            ):
                raw_child = child.model_dump(mode="json")
                raw_child["workflow_id"] = "expiry-child-" + suffix
                for n in raw_child["nodes"]:
                    if n["node_type"] == "latch":
                        n["config"] = {"hits": 1, **expiry}
                expiry_child = Graph.model_validate(raw_child)
                raw_parent = parent.model_dump(mode="json")
                raw_parent["workflow_id"] = "expiry-parent-" + suffix
                for n in raw_parent["nodes"]:
                    if n["node_type"] == "workflow_condition":
                        n["config"] = {
                            "workflow_id": expiry_child.workflow_id,
                            "workflow_version": 1,
                            "approval_hash": expiry_child.approval_hash(),
                        }
                expiry_parent = Graph.model_validate(raw_parent)
                for definition in (expiry_child, expiry_parent):
                    saved_definition = client.put(
                        ROOT + "/workflows/" + definition.workflow_id,
                        json={
                            "expected_version": 0,
                            "definition": definition.model_dump(mode="json"),
                        },
                    )
                    assert saved_definition.status_code == 200, saved_definition.json()
                run_id = "expiry-clock-" + suffix
                path = ROOT + "/dry-runs/" + run_id
                created = client.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": run_id,
                        "workflow_id": expiry_parent.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": expiry_parent.approval_hash(),
                    },
                )
                assert created.status_code == 200, created.json()
                initial = client.post(
                    path + "/evaluate", json=event(offset).model_dump(mode="json")
                )
                assert initial.status_code == 200, initial.json()
                original = initial.json()["state"]
                assert original["children"]["child"]["memory"]["l"]["hits"] == 1
                with psycopg.connect(app) as c:
                    digest = store.check_import(c, OWNER, run_id)
                with psycopg.connect(dry) as c:
                    payload, state = store._run(c, OWNER, run_id, digest)
                    c.execute(
                        "INSERT INTO workflow.clock_schedules(run_id,auth_version,status,next_due) "
                        "VALUES (%s,%s,'active',%s)",
                        (run_id, old.auth_version, state.cycle.last_close),
                    )
                    store._reschedule_clock(c, state, payload)
                    assert (
                        c.execute(
                            "SELECT next_due FROM workflow.clock_schedules WHERE run_id=%s",
                            (run_id,),
                        ).fetchone()[0]
                        == expected
                    )
                # A newer version cannot alter the active imported child.
                revised = expiry_child.model_copy(
                    update={"workflow_version": 2, "name": "New version"}
                )
                child_url = ROOT + "/workflows/" + expiry_child.workflow_id
                assert (
                    client.put(
                        child_url,
                        json={"expected_version": 1, "definition": revised.model_dump(mode="json")},
                    ).status_code
                    == 200
                )
                assert client.delete(child_url + "/versions/1").status_code == 409
                with ThreadPoolExecutor(max_workers=2) as pool:
                    leases = list(pool.map(claim, (1, 2)))
                assert sum(x is not None for x in leases) == 1
                lease = next(x for x in leases if x is not None)
                assert lease.run_id == run_id
                with psycopg.connect(app) as a:
                    assert store.check_clock_authority(a, lease)
                    with psycopg.connect(dry) as c:
                        assert store.consume_clock(c, lease, authorized=True).status == "active"
                with psycopg.connect(dry) as c, pytest.raises(store.Conflict, match="lease stale"):
                    store.consume_clock(c, lease, authorized=True)
                after = client.get(path).json()
                assert (
                    after["evaluation_seq"] == 2 and after["reset_epoch"] == original["reset_epoch"]
                )
                assert after["children"]["child"]["memory"]["l"]["hits"] == 0
                assert after["memory"]["wait"]["since"] is None and not after["emitted"]
                history = client.get(path + "/evaluations").json()["data"]
                assert history[0]["state"] == original and len(history) == 2
                assert client.post(path + "/stop").json()["stopped"]
            rev = start("revoked-worker")
            assert client.post(rev + "/clock").status_code == 200
            with psycopg.connect(admin, dbname="autoaxe_app") as c:
                c.execute(
                    "UPDATE identity.user_grants SET auth_version=auth_version+1 "
                    "WHERE subject_ref=%s",
                    (OWNER,),
                )
            assert run_once(app, dry, "revoked-check") == "failed"
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT status,reason FROM workflow.clock_schedules "
                    "WHERE run_id='revoked-worker'"
                ).fetchone() == ("failed", "authority_changed")
                assert c.execute("SELECT count(*) FROM workflow.intents").fetchone() == (0,)
                assert c.execute(
                    "SELECT evaluation_seq FROM workflow.runs WHERE run_id='stop-worker'"
                ).fetchone() == (0,)

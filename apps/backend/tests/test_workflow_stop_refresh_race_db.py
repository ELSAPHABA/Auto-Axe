"""Ordinary Stop versus consumption of an already staged synthetic Refresh."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from threading import Event
from time import monotonic, sleep

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_workflow_core import event, graph_data
from test_workflow_db import ISSUER, ORIGIN, OWNER, ROOT
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.sessions import create_session


def mode_rows(conn, run_id):
    queries = {
        "run": "SELECT state,evaluation_seq,stopped FROM workflow.runs WHERE run_id=%s",
        "evaluations": (
            "SELECT event_id,evaluation_seq,input_hash,input,result,committed_at "
            "FROM workflow.evaluations WHERE run_id=%s ORDER BY evaluation_seq"
        ),
        "references": (
            "SELECT observation_id,content_hash FROM workflow.observation_refs "
            "WHERE run_id=%s ORDER BY observation_id"
        ),
        "generations": (
            "SELECT generation,node_id,request,created_seq,status,finished_seq,reason "
            "FROM workflow.refresh_generations WHERE run_id=%s ORDER BY generation"
        ),
        "snapshots": (
            "SELECT generation,event_id,input_hash,input,recorded_at "
            "FROM workflow.refresh_snapshots WHERE run_id=%s ORDER BY generation"
        ),
        "intents": (
            "SELECT intent_id,node_id,evaluation_seq,payload FROM workflow.intents "
            "WHERE run_id=%s ORDER BY evaluation_seq"
        ),
        "stop_audit": "SELECT reason,created_at FROM workflow.stop_audit WHERE run_id=%s",
    }
    return {
        **{key: conn.execute(query, (run_id,)).fetchall() for key, query in queries.items()},
        "other_effects": conn.execute(
            "SELECT (SELECT count(*) FROM workflow.event_inbox),"
            "(SELECT count(*) FROM workflow.clock_schedules),"
            "(SELECT count(*) FROM workflow.worker_pool),"
            "(SELECT count(*) FROM workflow.market_captures)"
        ).fetchone(),
    }


def source_refs(*inputs):
    return sorted(
        (sample["observation_id"], canonical_sha256(sample))
        for frame in inputs
        for sample in frame["observations"]
    )


def signed_post(credentials, path, **kwargs):
    sid, csrf = credentials
    with TestClient(create_app(), base_url=ORIGIN) as actor:
        actor.cookies.set(SESSION_COOKIE, sid)
        actor.cookies.set(CSRF_COOKIE, csrf)
        actor.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})
        return actor.post(path, **kwargs)


@pytest.mark.integration
@pytest.mark.parametrize("first_to_lock", ("stop", "consume"), ids=("stop-first", "consume-first"))
def test_ordinary_stop_serializes_with_staged_refresh_consumption(
    monkeypatch, sequence_owner, first_to_lock
):
    owner, app, dry = sequence_owner
    definition = {
        **graph_data(),
        "workflow_id": "s226-ordinary-staged-consume",
        "reset_policy": {"calendar_version": XNYS_VERSION},
    }
    graph = Graph.model_validate(definition)
    wire = graph.model_dump(mode="json")
    pin = {"data": wire, "approval_hash": graph.approval_hash()}
    workflow_url = ROOT + "/workflows/" + graph.workflow_id
    saved = owner.put(workflow_url, json={"expected_version": 0, "definition": wire})
    assert (saved.status_code, saved.json()) == (200, pin)
    run_id = "s226-" + first_to_lock + "-first"
    run_url = ROOT + "/dry-runs/" + run_id
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": run_id,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": pin["approval_hash"],
        },
    )
    assert started.status_code == 200 and started.json()["evaluation_seq"] == 0
    assert all(in_regular_session(event(i).evaluation_at, XNYS_VERSION) for i in (0, 1))
    raw0 = event(0).model_dump(mode="json")
    initial = owner.post(run_url + "/evaluate", json=raw0)
    assert initial.status_code == 200, initial.json()
    result1 = initial.json()
    [request] = result1["refresh_requests"]
    generation = request["generation"]
    assert request["node_id"] == "intent"
    assert result1["source_quality_ok"] and not result1["state"]["stopped"]
    assert result1["nodes"]["intent"]["reason"] == "refresh_requested"
    assert not result1["new_intents"] and result1["state"]["pending"] == {"intent": request}
    ack = {"generation": generation, "status": "completed"}
    raw1 = event(1, refresh=ack).model_dump(mode="json")
    refresh_body = {"status": "completed", "event": event(1).model_dump(mode="json")}
    refresh_url = run_url + "/refresh/" + generation
    stop_url = run_url + "/stop"

    refresh_session = (owner.cookies.get(SESSION_COOKIE), owner.cookies.get(CSRF_COOKIE))
    with psycopg.connect(app) as conn:
        stop_session = create_session(conn, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
    assert all(refresh_session) and stop_session[0] != refresh_session[0]
    app_before = sequence_ledger(app, dry)[:3]

    actor = ContextVar("s226_mode_actor", default=None)
    permit_consume, consume_entered, held, release = Event(), Event(), Event(), Event()
    entered = {name: Event() for name in ("consume", "stop")}
    run_pids = {name: [] for name in entered}
    stage_pids, consume_pids, provisional, honored = [], [], [], []
    original_run = store._run
    original_stage = store.stage_fixture_refresh
    original_consume = store.consume_fixture_refresh
    original_stop = store.stop_run

    def identity(conn):
        return conn.info.backend_pid, conn.info.dbname, conn.info.user

    def mark_run(conn, principal, rid, digest):
        who = actor.get()
        if rid == run_id and who is not None:
            run_pids[who].append(identity(conn))
            entered[who].set()
        return original_run(conn, principal, rid, digest)

    def mark_stage(conn, principal, rid, *args, **kwargs):
        result = original_stage(conn, principal, rid, *args, **kwargs)
        if rid == run_id:
            stage_pids.append(identity(conn))
        return result

    def complete(who, operation, conn, principal, rid, *args, **kwargs):
        if rid != run_id:
            return operation(conn, principal, rid, *args, **kwargs)
        context = actor.set(who)
        try:
            result = operation(conn, principal, rid, *args, **kwargs)
            if who == first_to_lock:
                # The original operation returned; its actual Mode transaction is still open.
                provisional.append(mode_rows(conn, rid))
                held.set()
                honored.append(release.wait(5))
            return result
        finally:
            actor.reset(context)

    def mark_consume(conn, principal, rid, *args, **kwargs):
        if rid == run_id:
            consume_pids.append(identity(conn))
            # The normal HTTP handler closed its separate stage transaction already.
            consume_entered.set()
            honored.append(permit_consume.wait(5))
        return complete("consume", original_consume, conn, principal, rid, *args, **kwargs)

    def mark_stop(conn, principal, rid, *args, **kwargs):
        return complete("stop", original_stop, conn, principal, rid, *args, **kwargs)

    with psycopg.connect(dry, autocommit=True) as observer:
        before = mode_rows(observer, run_id)
        assert before["run"] == [(result1["state"], 1, False)]
        [(e0, seq, input_hash, stored0, output0, committed0)] = before["evaluations"]
        assert (e0, seq, input_hash, stored0, output0) == (
            raw0["event_id"],
            1,
            canonical_sha256(raw0),
            raw0,
            result1,
        )
        assert committed0 is not None
        assert before["references"] == source_refs(raw0)
        assert before["generations"] == [(generation, "intent", request, 1, "pending", None, None)]
        assert before["snapshots"] == before["intents"] == before["stop_audit"] == []
        assert before["other_effects"] == (0, 0, 0, 0)
        with monkeypatch.context() as probes, ThreadPoolExecutor(max_workers=2) as workers:
            probes.setattr(store, "_run", mark_run)
            probes.setattr(store, "stage_fixture_refresh", mark_stage)
            probes.setattr(store, "consume_fixture_refresh", mark_consume)
            probes.setattr(store, "stop_run", mark_stop)
            refresh = workers.submit(signed_post, refresh_session, refresh_url, json=refresh_body)
            try:
                assert consume_entered.wait(4), (
                    "ordinary Refresh never reached the consume boundary"
                )
                staged = mode_rows(observer, run_id)
                [(key, evt, digest, body, recorded)] = staged["snapshots"]
                assert (key, evt, digest, body) == (
                    generation,
                    raw1["event_id"],
                    canonical_sha256(raw1),
                    raw1,
                )
                assert recorded is not None and staged == {
                    **before,
                    "snapshots": staged["snapshots"],
                }
                assert len(stage_pids) == len(consume_pids) == 1
                assert stage_pids[0][0] != consume_pids[0][0]
                assert not any(entered[name].is_set() for name in entered)
                if first_to_lock == "stop":
                    stop = workers.submit(signed_post, stop_session, stop_url)
                    assert held.wait(4), "ordinary Stop did not reach its uncommitted result"
                    permit_consume.set()
                    waiter = "consume"
                else:
                    permit_consume.set()
                    assert held.wait(4), (
                        "ordinary Refresh consumption did not reach its uncommitted result"
                    )
                    stop = workers.submit(signed_post, stop_session, stop_url)
                    waiter = "stop"

                deadline = monotonic() + 3.5
                assert entered[waiter].wait(max(0, deadline - monotonic()))
                holder_pid = run_pids[first_to_lock][0][0]
                waiter_pid = run_pids[waiter][0][0]
                assert (
                    len({holder_pid, waiter_pid, stage_pids[0][0], observer.info.backend_pid}) == 4
                )
                while monotonic() < deadline:
                    blocked = observer.execute(
                        "SELECT datname,usename,wait_event_type,pg_blocking_pids(pid),"
                        "strpos(query,'FROM workflow.runs') > 0 AND strpos(query,'FOR UPDATE') > 0 "
                        "FROM pg_stat_activity WHERE pid=%s",
                        (waiter_pid,),
                    ).fetchone()
                    if blocked == (
                        "autoaxe_dry_run",
                        "autoaxe_dry_run_runtime",
                        "Lock",
                        [holder_pid],
                        True,
                    ):
                        break
                    sleep(0.025)
                else:
                    pytest.fail(
                        "the second ordinary operation did not wait on the first Mode run lock"
                    )
                assert not stop.done() and not refresh.done()
                assert mode_rows(observer, run_id) == staged
            finally:
                permit_consume.set()
                release.set()
            stopped_reply, refreshed_reply = stop.result(timeout=5), refresh.result(timeout=5)
        after = mode_rows(observer, run_id)

    assert honored == [True, True] and len(provisional) == 1
    assert run_pids["consume"] == [consume_pids[0], consume_pids[0]]
    assert len(run_pids["stop"]) == 1
    assert all(
        db == "autoaxe_dry_run" and role == "autoaxe_dry_run_runtime"
        for _, db, role in [*stage_pids, *run_pids["consume"], *run_pids["stop"]]
    )
    assert stopped_reply.status_code == 200
    [(reason, stop_time)] = after["stop_audit"]
    assert reason == "operator" and stop_time is not None
    history = [result1]
    if first_to_lock == "stop":
        assert refreshed_reply.status_code == 409
        assert refreshed_reply.json()["error"]["message"] == "run stopped"
        expected = {
            **staged,
            "generations": [(generation, "intent", request, 1, "canceled", None, "operator_stop")],
            "stop_audit": [("operator", stop_time)],
        }
        assert provisional[0] == after
    else:
        assert refreshed_reply.status_code == 200, refreshed_reply.json()
        result2 = refreshed_reply.json()
        history.append(result2)
        assert result2["source_quality_ok"] and not result2["state"]["stopped"]
        assert not result2["refresh_requests"] and not result2["state"]["pending"]
        [intent] = result2["new_intents"]
        assert intent["external_order_allowed"] is False
        assert (
            intent["refresh_generation"],
            intent["mode"],
            result2["state"]["evaluation_seq"],
        ) == (
            generation,
            "DRY_RUN",
            2,
        )
        assert result2["nodes"]["intent"]["reason"] == "dry_run_intent"
        second_committed = after["evaluations"][1][-1]
        assert second_committed is not None
        expected = {
            **staged,
            "evaluations": [
                *staged["evaluations"],
                (raw1["event_id"], 2, canonical_sha256(raw1), raw1, result2, second_committed),
            ],
            "references": source_refs(raw0, raw1),
            "generations": [(generation, "intent", request, 1, "completed", 2, "dry_run_intent")],
            "intents": [(intent["intent_id"], "intent", 2, intent)],
            "stop_audit": [("operator", stop_time)],
        }
        assert provisional[0] == {
            **after,
            "run": [(result2["state"], 2, False)],
            "stop_audit": [],
        }

    current = {**history[-1]["state"], "stopped": True, "stop_reason": "operator", "pending": {}}
    assert stopped_reply.json() == current
    assert after == {**expected, "run": [(current, len(history), True)]}
    assert sequence_ledger(app, dry)[:3] == app_before

    def readback():
        detail = owner.get(run_url + "/detail")
        page = owner.get(run_url + "/evaluations")
        assert detail.status_code == page.status_code == 200
        view = detail.json()
        assert (view["definition"], view["state"], view["latest"]) == (pin, current, history[-1])
        assert page.json() == {"data": history, "next_cursor": None}
        return view, page.json()

    views = readback()
    e0_retry = owner.post(run_url + "/evaluate", json=raw0)
    assert (e0_retry.status_code, e0_retry.json()) == (200, result1)
    repeat_stop = owner.post(stop_url)
    assert (repeat_stop.status_code, repeat_stop.json()) == (200, current)
    repeat_refresh = owner.post(refresh_url, json=refresh_body)
    if first_to_lock == "stop":
        assert repeat_refresh.status_code == 409
        before_error = refreshed_reply.json()["error"]
        replay_error = repeat_refresh.json()["error"]
        # Request correlation is per HTTP call, unlike the stable conflict semantics.
        assert before_error["request_id"] and replay_error["request_id"]
        assert {k: v for k, v in replay_error.items() if k != "request_id"} == {
            k: v for k, v in before_error.items() if k != "request_id"
        }
    else:
        assert (repeat_refresh.status_code, repeat_refresh.json()) == (200, history[-1])
    assert readback() == views and sequence_ledger(app, dry)[:3] == app_before
    with psycopg.connect(dry, autocommit=True) as observer:
        assert mode_rows(observer, run_id) == after

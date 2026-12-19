"""Two ordinary operator Stops serialize on the same disposable Mode run row."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from time import monotonic, sleep

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from test_workflow_browser import typed_roundtrip_rows
from test_workflow_core import edge, node
from test_workflow_db import ISSUER, OWNER, ROOT
from test_workflow_retirement_release_browser import assert_disposable
from test_workflow_sequence_db import sequence_owner as sequence_owner
from test_workflow_stop_refresh_race_db import mode_rows, signed_post, source_refs

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.sessions import create_session

RUN = "s285-duplicate-operator-stop"
PATH = ROOT + "/dry-runs/" + RUN
T = datetime(2026, 11, 27, 15, tzinfo=UTC)
GRAPH = Graph.model_validate(
    {
        "workflow_id": "s285-condition-only",
        "workflow_version": 1,
        "name": "S285 ordinary same-run Stop",
        "reset_policy": {"calendar_version": XNYS_VERSION},
        "nodes": [
            node(
                "signal",
                "indicator",
                series_id="s285-synthetic",
                unit="index",
                operator="GTE",
                threshold="10",
                trigger="level",
                freshness_seconds=20,
            ),
            node("hold", "latch", hits=1, expires_seconds=30),
            node("out", "condition_result"),
        ],
        "edges": [edge("signal", "hold"), edge("hold", "out")],
    }
)
ROW_SELECTOR = (
    "SELECT definition,state,evaluation_seq,stopped FROM workflow.runs "
    "WHERE run_id=$1 AND owner_ref=$2 AND payload_hash=$3 FOR UPDATE"
)


def seed():
    assert in_regular_session(T, XNYS_VERSION)
    return Evaluation(
        event_id="s285-first",
        evaluation_at=T,
        observations=(
            Observation(
                observation_id="s285-original",
                series_id="s285-synthetic",
                unit="index",
                value="11",
                source_event_at=T,
                available_at=T,
                quality="fixture",
            ),
        ),
    ).model_dump(mode="json")


@pytest.mark.integration
def test_ordinary_concurrent_operator_stops_share_one_terminal_record(monkeypatch, sequence_owner):
    owner, app, mode = sequence_owner
    assert_disposable(app, mode)
    workflow = ROOT + "/workflows/" + GRAPH.workflow_id
    data, approval = GRAPH.model_dump(mode="json"), GRAPH.approval_hash()
    definition = {"data": data, "approval_hash": approval}
    saved = owner.put(workflow, json={"expected_version": 0, "definition": data})
    assert (saved.status_code, saved.json()) == (200, definition)
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": GRAPH.workflow_id,
            "workflow_version": 1,
            "approval_hash": approval,
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=RUN).model_dump(mode="json"),
    )
    wire = seed()
    evaluated = owner.post(PATH + "/evaluate", json=wire)
    assert (evaluated.status_code, evaluated.headers["cache-control"]) == (200, "no-store")
    first = evaluated.json()
    state = first["state"]
    assert (state["run_id"], state["evaluation_seq"], state["evaluation_at"], state["stopped"]) == (
        RUN,
        1,
        wire["evaluation_at"],
        False,
    )
    assert state["stop_reason"] is None and first["source_quality_ok"]
    assert not state["pending"] and not state["emitted"]
    assert first["new_intents"] == first["refresh_requests"] == []
    assert all(n["raw"] == n["effective"] == "TRUE" for n in first["nodes"].values())
    assert state["memory"]["hold"]["hits"] == 1 and state["memory"]["hold"]["expires"] is not None
    terminal = {**state, "stopped": True, "stop_reason": "operator"}
    payload = {"graph": data, "groups": [], "children": []}
    digest = canonical_sha256(payload)

    with psycopg.connect(app) as conn:
        expiry = datetime.now(UTC) + timedelta(hours=1)
        a_sid, b_sid = (create_session(conn, OWNER, ISSUER, expiry) for _ in range(2))
    assert all(a_sid) and all(b_sid)
    assert len({a_sid[0], b_sid[0], owner.cookies.get(SESSION_COOKIE)}) == 3
    assert len({a_sid[1], b_sid[1], owner.cookies.get(CSRF_COOKIE)}) == 3

    app_before, mode_before = typed_roundtrip_rows(app, mode)
    [pin] = app_before["run_imports"]
    assert (pin["run_id"], pin["status"], pin["payload"], pin["payload_hash"]) == (
        RUN,
        "imported",
        payload,
        digest,
    )
    [run] = mode_before["runs"]
    assert (run["run_id"], run["owner_ref"], run["definition"], run["payload_hash"]) == (
        RUN,
        OWNER,
        payload,
        digest,
    )
    assert (run["evaluation_seq"], run["state"], run["stopped"]) == (1, state, False)
    assert not any(
        rows
        for name, rows in mode_before.items()
        if name not in {"runs", "evaluations", "observation_refs"}
    )

    entered, held, release = Event(), Event(), Event()
    actor_pids, in_transaction, provisional = {}, {}, {}
    original_stop = store.stop_run

    def observe_stop(conn, principal, run_id, pin_hash, **kwargs):
        if run_id != RUN:
            return original_stop(conn, principal, run_id, pin_hash, **kwargs)
        # B is submitted only after A has completed the uncommitted original store call.
        actor = "B" if held.is_set() else "A"
        assert actor not in actor_pids and (principal, run_id, pin_hash) == (OWNER, RUN, digest)
        assert (conn.info.dbname, conn.info.user, conn.autocommit) == (
            "autoaxe_dry_run",
            "autoaxe_dry_run_runtime",
            False,
        )
        assert conn.execute(
            "SELECT current_setting('transaction_isolation'),current_setting('statement_timeout')"
        ).fetchone() == ("read committed", "5s")
        actor_pids[actor] = conn.info.backend_pid
        if actor == "B":
            entered.set()
        result = original_stop(conn, principal, run_id, pin_hash, **kwargs)
        in_transaction[actor] = conn.info.transaction_status == TransactionStatus.INTRANS
        provisional[actor] = mode_rows(conn, run_id)
        if actor == "A":
            held.set()
            assert release.wait(4.5), "fixture did not promptly release the original Mode holder"
        return result

    with psycopg.connect(mode, autocommit=True) as observer:
        pg = observer.execute(
            "SELECT current_setting('server_version_num')::int/10000,"
            "current_setting('transaction_isolation')"
        ).fetchone()
        assert pg == (17, "read committed")
        before = mode_rows(observer, RUN)
        assert before["run"] == [(state, 1, False)]
        [(event_id, seq, raw_hash, raw_input, result, committed)] = before["evaluations"]
        assert (event_id, seq, raw_hash, raw_input, result) == (
            wire["event_id"],
            1,
            canonical_sha256(wire),
            wire,
            first,
        )
        assert committed is not None
        assert before["references"] == source_refs(wire)
        assert before["generations"] == before["snapshots"] == before["intents"] == []
        assert before["stop_audit"] == [] and before["other_effects"] == (0, 0, 0, 0)

        with monkeypatch.context() as witness, ThreadPoolExecutor(max_workers=2) as workers:
            witness.setattr(store, "stop_run", observe_stop)
            request_a = workers.submit(signed_post, a_sid, PATH + "/stop")
            try:
                assert held.wait(4), "first owner Stop never reached its uncommitted result"
                [(reason, stop_at)] = provisional["A"]["stop_audit"]
                assert reason == "operator" and stop_at is not None and stop_at > committed
                assert provisional["A"] == {
                    **before,
                    "run": [(terminal, 1, True)],
                    "stop_audit": [("operator", stop_at)],
                }
                assert in_transaction["A"] and not request_a.done()
                assert mode_rows(observer, RUN) == before

                request_b = workers.submit(signed_post, b_sid, PATH + "/stop")
                deadline = monotonic() + 3.5
                assert entered.wait(max(0, deadline - monotonic())), (
                    "second authorized request never entered its actual Mode Stop"
                )
                holder, waiter = (actor_pids[key] for key in ("A", "B"))
                observer_pid = observer.info.backend_pid
                assert len({holder, waiter, observer_pid}) == 3
                while monotonic() < deadline:
                    activity = observer.execute(
                        "SELECT datname,usename,wait_event_type,pg_blocking_pids(pid),query "
                        "FROM pg_stat_activity WHERE pid=%s",
                        (waiter,),
                    ).fetchone()
                    if activity and activity[:4] == (
                        "autoaxe_dry_run",
                        "autoaxe_dry_run_runtime",
                        "Lock",
                        [holder],
                    ):
                        assert " ".join(activity[4].split()) == ROW_SELECTOR
                        break
                    sleep(0.025)
                else:
                    pytest.fail("the second ordinary Stop never waited on the first Mode run")
                assert not request_a.done() and not request_b.done()
                assert mode_rows(observer, RUN) == before
            finally:
                release.set()
            reply_a, reply_b = request_a.result(timeout=5), request_b.result(timeout=5)
        after = mode_rows(observer, RUN)

    assert in_transaction == {"A": True, "B": True}
    for reply in (reply_a, reply_b):
        assert reply.request.method == "POST" and reply.request.content == b""
        assert (reply.status_code, reply.headers["cache-control"], reply.json()) == (
            200,
            "no-store",
            terminal,
        )
        assert reply.headers["x-request-id"]
    assert reply_a.content == reply_b.content
    assert reply_a.headers["x-request-id"] != reply_b.headers["x-request-id"]
    assert after == provisional["A"] == provisional["B"]

    app_after, mode_after = typed_roundtrip_rows(app, mode)
    assert app_after == app_before
    [audit] = mode_after["stop_audit"]
    assert (audit["run_id"], audit["reason"], datetime.fromisoformat(audit["created_at"])) == (
        RUN,
        "operator",
        stop_at,
    )
    assert mode_after == {
        **mode_before,
        "runs": [{**run, "state": terminal, "stopped": True}],
        "stop_audit": [audit],
    }
    detail = owner.get(PATH + "/detail")
    assert detail.status_code == 200
    assert (detail.json()["definition"], detail.json()["state"], detail.json()["latest"]) == (
        definition,
        terminal,
        first,
    )
    history = owner.get(PATH + "/evaluations")
    assert (history.status_code, history.headers["cache-control"], history.json()) == (
        200,
        "no-store",
        {"data": [first], "next_cursor": None},
    )
    pinned = owner.get(workflow, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, definition)
    assert typed_roundtrip_rows(app, mode) == (app_after, mode_after)
    print(
        f"S285 witnessed Mode PG{pg[0]} {pg[1]} holder={holder} waiter={waiter} "
        f"observer={observer_pid} blockers=[{holder}] exact_selector=true; "
        "precommit active E1/zero audits; two exact bodyless 200/no-store, distinct IDs/one audit"
    )

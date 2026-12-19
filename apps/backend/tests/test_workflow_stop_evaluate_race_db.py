"""Ordinary synchronous evaluation and operator Stop serialize on the same Mode run."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from json import loads
from threading import Event
from time import monotonic, sleep

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from test_workflow_browser import typed_roundtrip_rows
from test_workflow_core import edge, node
from test_workflow_db import ISSUER, OWNER, ROOT
from test_workflow_duplicate_stop_race_db import ROW_SELECTOR
from test_workflow_retirement_release_browser import assert_disposable
from test_workflow_sequence_db import sequence_owner as sequence_owner
from test_workflow_stop_refresh_race_db import mode_rows, signed_post, source_refs

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.sessions import create_session

T = datetime(2026, 11, 27, 15, tzinfo=UTC)
SERIES = "s287-synthetic"
GRAPH = Graph.model_validate(
    {
        "workflow_id": "s287-condition-only",
        "workflow_version": 1,
        "name": "S287 ordinary evaluation and Stop",
        "reset_policy": {"calendar_version": XNYS_VERSION},
        "nodes": [
            node(
                "signal",
                "indicator",
                series_id=SERIES,
                unit="index",
                operator="GTE",
                threshold="10",
                trigger="level",
                freshness_seconds=20,
            ),
            node("out", "condition_result"),
        ],
        "edges": [edge("signal", "out")],
    }
)


def frame(seq, value):
    at = T + timedelta(seconds=seq - 1)
    assert in_regular_session(at, XNYS_VERSION)
    return Evaluation(
        event_id=f"s287-event-{seq}",
        evaluation_at=at,
        observations=(
            Observation(
                observation_id=f"s287-source-{seq}",
                series_id=SERIES,
                unit="index",
                value=value,
                source_event_at=at,
                available_at=at,
                quality="fixture",
            ),
        ),
    ).model_dump(mode="json")


def assert_active_result(result, run_id, wire, seq, truth):
    state = result["state"]
    assert (state["run_id"], state["evaluation_seq"], state["evaluation_at"], state["stopped"]) == (
        run_id,
        seq,
        wire["evaluation_at"],
        False,
    )
    assert state["stop_reason"] is None and result["source_quality_ok"]
    assert not state["pending"] and not state["emitted"] and not state.get("action_activations")
    assert result["new_intents"] == result["refresh_requests"] == []
    assert set(result["nodes"]) == {"signal", "out"}
    [obs] = wire["observations"]
    for result_node in result["nodes"].values():
        assert (result_node["raw"], result_node["effective"], result_node["input_refs"]) == (
            truth,
            truth,
            [obs["observation_id"]],
        )
    assert result["nodes"]["signal"]["value"] == obs["value"]


def assert_error(reply):
    assert (reply.status_code, reply.headers["cache-control"]) == (409, "no-store")
    request_id = reply.headers["x-request-id"]
    assert request_id and reply.json() == {
        "error": {
            "code": "HTTP_409",
            "message": "run stopped",
            "reason": "run stopped",
            "request_id": request_id,
            "retryable": False,
        }
    }


def assert_row(row, wire, seq, result):
    event_id, ordinal, input_hash, saved, response, committed_at = row
    assert (event_id, ordinal, input_hash, saved, response) == (
        wire["event_id"],
        seq,
        canonical_sha256(wire),
        wire,
        result,
    )
    assert committed_at is not None
    return committed_at


def assert_blocked(observer, holder, waiter, deadline):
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
            return
        sleep(0.025)
    pytest.fail("no exact Mode run-row blocker observed before the original timeout")


@pytest.mark.integration
@pytest.mark.parametrize("winner", ("stop", "evaluate"), ids=("stop-first", "evaluate-first"))
def test_ordinary_synchronous_evaluation_and_stop_share_run_lock(
    monkeypatch, sequence_owner, winner
):
    owner, app, mode = sequence_owner
    assert_disposable(app, mode)
    run_id = f"s287-{winner}-first"
    run_url = ROOT + "/dry-runs/" + run_id
    workflow_url = ROOT + "/workflows/" + GRAPH.workflow_id
    data, approval = GRAPH.model_dump(mode="json"), GRAPH.approval_hash()
    definition = {"data": data, "approval_hash": approval}
    saved = owner.put(workflow_url, json={"expected_version": 0, "definition": data})
    assert (saved.status_code, saved.json()) == (200, definition)
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": run_id,
            "workflow_id": GRAPH.workflow_id,
            "workflow_version": 1,
            "approval_hash": approval,
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=run_id).model_dump(mode="json"),
    )
    first_wire, second_wire = frame(1, "11"), frame(2, "9")
    first_reply = owner.post(run_url + "/evaluate", json=first_wire)
    assert (first_reply.status_code, first_reply.headers["cache-control"]) == (200, "no-store")
    first = first_reply.json()
    assert_active_result(first, run_id, first_wire, 1, "TRUE")

    payload = {"graph": data, "groups": [], "children": []}
    digest = canonical_sha256(payload)
    with psycopg.connect(app) as conn:
        expiry = datetime.now(UTC) + timedelta(hours=1)
        [grant_version] = conn.execute(
            "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s", (OWNER,)
        ).fetchone()
        credentials = {
            kind: create_session(conn, OWNER, ISSUER, expiry) for kind in ("stop", "evaluate")
        }
    for index, cookie in enumerate((SESSION_COOKIE, CSRF_COOKIE)):
        values = {owner.cookies.get(cookie), *(cred[index] for cred in credentials.values())}
        assert len(values) == 3 and all(values)

    app_before, mode_before = typed_roundtrip_rows(app, mode)
    [pin] = app_before["run_imports"]
    assert (pin["run_id"], pin["status"], pin["payload"], pin["payload_hash"]) == (
        run_id,
        "imported",
        payload,
        digest,
    )
    [run] = mode_before["runs"]
    assert (run["run_id"], run["owner_ref"], run["definition"], run["payload_hash"]) == (
        run_id,
        OWNER,
        payload,
        digest,
    )
    assert not any(
        rows
        for table, rows in mode_before.items()
        if table not in {"runs", "evaluations", "observation_refs"}
    )

    loser = "evaluate" if winner == "stop" else "stop"
    entered, held, release = Event(), Event(), Event()
    pids, original = {}, {"stop": store.stop_run, "evaluate": store.commit_evaluation}
    private = {}

    def observe(kind, conn, principal, rid, pin_hash, *args, **kwargs):
        operation = original[kind]
        if rid != run_id:
            return operation(conn, principal, rid, pin_hash, *args, **kwargs)
        assert kind not in pids and (principal, rid, pin_hash) == (OWNER, run_id, digest)
        if kind == "evaluate":
            assert len(args) == 1 and args[0].model_dump(mode="json") == second_wire
            assert kwargs.get("inbox_lease") is None and kwargs.get("auth_version") == grant_version
        else:
            assert not args and not kwargs
        assert (conn.info.dbname, conn.info.user, conn.autocommit) == (
            "autoaxe_dry_run",
            "autoaxe_dry_run_runtime",
            False,
        )
        assert conn.execute(
            "SELECT current_setting('transaction_isolation'),current_setting('statement_timeout')"
        ).fetchone() == ("read committed", "5s")
        pids[kind] = conn.info.backend_pid
        if kind == loser:
            entered.set()
        result = operation(conn, principal, rid, pin_hash, *args, **kwargs)
        assert conn.info.transaction_status == TransactionStatus.INTRANS
        if kind == winner:
            # The real store returned, but the handler has not yet left the normal Mode context.
            private.update(rows=mode_rows(conn, rid), reply=result.model_dump(mode="json"))
            private["deadline"] = monotonic() + 3.5
            held.set()
            assert release.wait(4.5), "fixture did not release the uncommitted Mode holder"
        return result

    def submit(workers, kind):
        options = {"json": second_wire} if kind == "evaluate" else {}
        return workers.submit(signed_post, credentials[kind], f"{run_url}/{kind}", **options)

    with psycopg.connect(mode, autocommit=True) as observer:
        pg = observer.execute(
            "SELECT current_setting('server_version_num')::int/10000,"
            "current_setting('transaction_isolation')"
        ).fetchone()
        assert pg == (17, "read committed")
        before = mode_rows(observer, run_id)
        assert before["run"] == [(first["state"], 1, False)]
        [old] = before["evaluations"]
        first_at = assert_row(old, first_wire, 1, first)
        assert before["references"] == source_refs(first_wire)
        assert before["generations"] == before["snapshots"] == before["intents"] == []
        assert before["stop_audit"] == [] and before["other_effects"] == (0, 0, 0, 0)
        with monkeypatch.context() as probes, ThreadPoolExecutor(max_workers=2) as workers:
            probes.setattr(store, "stop_run", lambda *a, **kw: observe("stop", *a, **kw))
            probes.setattr(
                store, "commit_evaluation", lambda *a, **kw: observe("evaluate", *a, **kw)
            )
            leading = submit(workers, winner)
            try:
                assert held.wait(4), "leader never reached the real uncommitted Mode result"
                assert not leading.done() and mode_rows(observer, run_id) == before
                trailing = submit(workers, loser)
                deadline = private["deadline"]
                assert entered.wait(max(0, deadline - monotonic())), "follower never entered Mode"
                holder, waiter, reader = pids[winner], pids[loser], observer.info.backend_pid
                assert len({holder, waiter, reader}) == 3
                assert_blocked(observer, holder, waiter, deadline)
                assert not leading.done() and not trailing.done()
                assert mode_rows(observer, run_id) == before
            finally:
                release.set()
            replies = {winner: leading.result(timeout=5), loser: trailing.result(timeout=5)}
        after = mode_rows(observer, run_id)

    eval_reply, stop_reply = replies["evaluate"], replies["stop"]
    assert eval_reply.request.method == stop_reply.request.method == "POST"
    assert loads(eval_reply.request.content) == second_wire and stop_reply.request.content == b""
    ids = {reply.headers["x-request-id"] for reply in (eval_reply, stop_reply)}
    assert len(ids) == 2 and all(ids)
    [(reason, stop_at)] = after["stop_audit"]
    assert reason == "operator" and stop_at is not None and stop_at > first_at
    history = [first]
    expected = before.copy()
    if winner == "stop":
        assert_error(eval_reply)
        assert private["rows"] == after and private["reply"] == stop_reply.json()
    else:
        assert (eval_reply.status_code, eval_reply.headers["cache-control"]) == (200, "no-store")
        second = eval_reply.json()
        assert_active_result(second, run_id, second_wire, 2, "FALSE")
        original_first, new = after["evaluations"]
        second_at = assert_row(new, second_wire, 2, second)
        assert original_first == old and first_at < second_at < stop_at
        history.append(second)
        expected.update(evaluations=[old, new], references=source_refs(first_wire, second_wire))
        assert private["reply"] == second
        assert private["rows"] == {**expected, "run": [(second["state"], 2, False)]}
    latest = history[-1]
    terminal = {**latest["state"], "stopped": True, "stop_reason": "operator"}
    assert (stop_reply.status_code, stop_reply.headers["cache-control"], stop_reply.json()) == (
        200,
        "no-store",
        terminal,
    )
    assert after == {
        **expected,
        "run": [(terminal, len(history), True)],
        "stop_audit": [("operator", stop_at)],
    }

    app_after, mode_after = typed_roundtrip_rows(app, mode)
    assert app_after == app_before
    [audit] = mode_after["stop_audit"]
    assert (audit["run_id"], audit["reason"], datetime.fromisoformat(audit["created_at"])) == (
        run_id,
        "operator",
        stop_at,
    )
    changed = {
        "runs": [{**run, "evaluation_seq": len(history), "state": terminal, "stopped": True}],
        "stop_audit": [audit],
    }
    if winner == "evaluate":
        for table in ("evaluations", "observation_refs"):
            assert len(mode_after[table]) == 2 and mode_before[table][0] in mode_after[table]
            changed[table] = mode_after[table]
    assert mode_after == {**mode_before, **changed}

    first_replay = owner.post(run_url + "/evaluate", json=first_wire)
    assert (
        first_replay.status_code,
        first_replay.headers["cache-control"],
        first_replay.json(),
    ) == (
        200,
        "no-store",
        first,
    )
    assert typed_roundtrip_rows(app, mode) == (app_after, mode_after)
    second_replay = owner.post(run_url + "/evaluate", json=second_wire)
    if winner == "stop":
        assert_error(second_replay)
    else:
        assert (
            second_replay.status_code,
            second_replay.headers["cache-control"],
            second_replay.json(),
        ) == (200, "no-store", latest)

    detail = owner.get(run_url + "/detail")
    page = owner.get(run_url + "/evaluations")
    retained = owner.get(workflow_url, params={"version": 1})
    for reply in (detail, page, retained):
        assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (definition, terminal, latest)
    assert page.json() == {"data": history, "next_cursor": None}
    assert retained.json() == definition
    assert typed_roundtrip_rows(app, mode) == (app_after, mode_after)
    with psycopg.connect(mode, autocommit=True) as observer:
        assert mode_rows(observer, run_id) == after
    print(
        f"S287 {winner}-first PG{pg[0]} {pg[1]} holder={holder} waiter={waiter} "
        f"observer={reader} blockers=[{holder}] exact_selector=true; "
        f"precommit E1/zero audit; evaluate={eval_reply.status_code} stop=200 "
        f"final=#{len(history)} refs={len(after['references'])} audit=1 E1_replay=200"
    )

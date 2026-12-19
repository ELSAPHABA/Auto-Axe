"""An ordinary rejected logical cut leaves its exact fresh reference uncommitted."""

from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from traceback import walk_tb

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from test_workflow_browser import typed_roundtrip_rows
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_retirement_release_browser import assert_disposable
from test_workflow_sequence_db import sequence_owner as sequence_owner
from test_workflow_stop_evaluate_race_db import assert_active_result, assert_row
from test_workflow_stop_refresh_race_db import mode_rows, source_refs

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState, fresh
from autoaxe.infrastructure import workflow_store as store

RUN = "s290-ordinary"
T = datetime(2026, 11, 27, 15, tzinfo=UTC)
MS = timedelta(milliseconds=1)
SERIES = "s290-fixture-signal"
TTL = 20


def definition():
    return Graph.model_validate(
        {
            "workflow_id": "s290-evaluation-cut",
            "workflow_version": 1,
            "name": "S290 ordinary logical evaluation cut",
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
                    freshness_seconds=TTL,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "out")],
        }
    )


def attempts():
    first = Evaluation(
        event_id="s290-e1",
        evaluation_at=T,
        observations=(
            Observation(
                observation_id="s290-source-1",
                series_id=SERIES,
                unit="index",
                value="11",
                source_event_at=T - timedelta(seconds=1),
                available_at=T - timedelta(seconds=1),
                quality="fixture",
            ),
        ),
    )
    second_source = Observation(
        observation_id="s290-source-2",
        series_id=SERIES,
        unit="index",
        value="9",
        source_event_at=T - 250 * MS,
        available_at=T - 100 * MS,
        quality="fixture",
    )
    return first, {
        label: Evaluation(event_id="s290-e2", evaluation_at=cut, observations=(second_source,))
        for label, cut in (("earlier", T - MS), ("equal", T), ("corrected", T + MS))
    }


def assert_422(reply):
    assert (reply.status_code, reply.headers["cache-control"]) == (422, "no-store")
    request_id = reply.headers["x-request-id"]
    assert request_id and reply.json() == {
        "error": {
            "code": "HTTP_422",
            "message": "invalid strategy state or input",
            "reason": "invalid strategy state or input",
            "retryable": False,
            "request_id": request_id,
        }
    }
    return request_id


@pytest.mark.integration
def test_ordinary_nonincreasing_evaluation_cut_rolls_back_same_fresh_reference(
    monkeypatch, sequence_owner
):
    owner, app, mode = sequence_owner
    assert_disposable(app, mode)
    graph = definition()
    definition_path = ROOT + "/workflows/" + graph.workflow_id
    run_path = ROOT + "/dry-runs/" + RUN
    evaluate_path = run_path + "/evaluate"
    data, approval = graph.model_dump(mode="json"), graph.approval_hash()
    record = {"data": data, "approval_hash": approval}
    saved = owner.put(definition_path, json={"expected_version": 0, "definition": data})
    assert (saved.status_code, saved.json()) == (200, record)
    started = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": approval,
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=RUN).model_dump(mode="json"),
    )

    initial, variants = attempts()
    first_wire = initial.model_dump(mode="json")
    wires = {label: event.model_dump(mode="json") for label, event in variants.items()}
    [old_source] = initial.observations
    [new_source] = variants["corrected"].observations
    [raw] = wires["corrected"]["observations"]
    assert (
        old_source.source_event_at < new_source.source_event_at < new_source.available_at < T - MS
    )
    for event in (initial, *variants.values()):
        [sample] = event.observations
        assert fresh(sample, event.evaluation_at, "index", TTL)
        assert all(
            in_regular_session(at, XNYS_VERSION)
            for at in (sample.source_event_at, sample.available_at, event.evaluation_at)
        )
    assert all(
        wire == {**wires["corrected"], "evaluation_at": wire["evaluation_at"]}
        for wire in wires.values()
    )
    assert len({canonical_sha256(wire) for wire in wires.values()}) == 3
    assert old_source.observation_id != new_source.observation_id

    first_reply = owner.post(evaluate_path, json=first_wire)
    assert (first_reply.status_code, first_reply.headers["cache-control"]) == (200, "no-store")
    first = first_reply.json()
    assert_active_result(first, RUN, first_wire, 1, "TRUE")
    series_key = canonical_sha256(["series", SERIES])
    assert first["state"]["watermarks"] == {
        series_key: [first_wire["observations"][0]["source_event_at"], old_source.observation_id]
    }

    pin = {"graph": data, "children": [], "groups": []}
    digest = canonical_sha256(pin)
    app_before, mode_before = typed_roundtrip_rows(app, mode)
    [imported] = app_before["run_imports"]
    assert (
        imported["run_id"],
        imported["status"],
        imported["payload"],
        imported["payload_hash"],
    ) == (
        RUN,
        "imported",
        pin,
        digest,
    )
    [run] = mode_before["runs"]
    assert (run["run_id"], run["owner_ref"], run["definition"], run["payload_hash"]) == (
        RUN,
        OWNER,
        pin,
        digest,
    )
    assert not any(
        rows
        for table, rows in mode_before.items()
        if table not in {"runs", "evaluations", "observation_refs"}
    )

    original_commit, original_reference, pure = (
        store.commit_evaluation,
        store._reference,
        store.evaluate,
    )
    scoped_call = ContextVar("s290_rejected_cut", default=None)
    trace, ids = [], []
    cuts = {variants[key].evaluation_at: key for key in ("earlier", "equal")}
    with psycopg.connect(mode, autocommit=True) as observer:
        assert observer.execute(
            "SELECT current_setting('server_version_num')::int/10000"
        ).fetchone() == (17,)
        before = mode_rows(observer, RUN)
        assert before["run"] == [(first["state"], 1, False)]
        [old] = before["evaluations"]
        first_at = assert_row(old, first_wire, 1, first)
        assert before["references"] == source_refs(first_wire)
        assert before["generations"] == before["snapshots"] == before["intents"] == []
        assert not before["stop_audit"] and before["other_effects"] == (0, 0, 0, 0)
        private = {**before, "references": source_refs(first_wire, wires["corrected"])}

        def witness_reference(conn, run_id, ref, body):
            scope = scoped_call.get()
            if scope is None or run_id != RUN:
                return original_reference(conn, run_id, ref, body)
            label, active_connection = scope
            assert conn is active_connection and (ref, body) == (new_source.observation_id, raw)
            assert mode_rows(conn, RUN) == before
            result = original_reference(conn, run_id, ref, body)
            assert conn.info.transaction_status == TransactionStatus.INTRANS
            # This connection can see the genuine uncommitted reference, not a new evaluation.
            assert mode_rows(conn, RUN) == private
            trace.append((label, "reference", conn.info.backend_pid))
            return result

        def witness_commit(conn, principal, run_id, pin_hash, event, **kwargs):
            if run_id != RUN or event.event_id != variants["corrected"].event_id:
                return original_commit(conn, principal, run_id, pin_hash, event, **kwargs)
            label = cuts[event.evaluation_at]
            assert (principal, pin_hash, event) == (OWNER, digest, variants[label])
            assert kwargs.get("inbox_lease") is None
            assert (conn.info.dbname, conn.info.user, conn.autocommit) == (
                "autoaxe_dry_run",
                "autoaxe_dry_run_runtime",
                False,
            )
            assert conn.info.backend_pid != observer.info.backend_pid
            token = scoped_call.set((label, conn))
            try:
                return original_commit(conn, principal, run_id, pin_hash, event, **kwargs)
            except ValueError as error:
                assert str(error) == "evaluation time must increase"
                codes = [frame.f_code for frame, _ in walk_tb(error.__traceback__)]
                assert codes[-2:] == [original_commit.__code__, pure.__code__]
                assert conn.info.transaction_status == TransactionStatus.INTRANS
                assert trace[-1] == (label, "reference", conn.info.backend_pid)
                assert mode_rows(conn, RUN) == private
                trace.append((label, "strict-time", conn.info.backend_pid))
                raise
            finally:
                scoped_call.reset(token)

        with monkeypatch.context() as witness:
            witness.setattr(store, "_reference", witness_reference)
            witness.setattr(store, "commit_evaluation", witness_commit)
            for rejects, label in enumerate(("earlier", "equal"), 1):
                reply = owner.post(evaluate_path, json=wires[label])
                ids.append(assert_422(reply))
                assert len(trace) == 2 * rejects
                assert [item[:2] for item in trace[-2:]] == [
                    (label, "reference"),
                    (label, "strict-time"),
                ]
                assert trace[-2][2] == trace[-1][2]
                # The normal handler exited its transaction; an independent connection sees E1.
                assert mode_rows(observer, RUN) == before
                assert typed_roundtrip_rows(app, mode) == (app_before, mode_before)
        assert len(set(ids)) == 2
        assert store._reference is original_reference and store.commit_evaluation is original_commit

        second_reply = owner.post(evaluate_path, json=wires["corrected"])
        assert (second_reply.status_code, second_reply.headers["cache-control"]) == (
            200,
            "no-store",
        )
        second = second_reply.json()
        assert_active_result(second, RUN, wires["corrected"], 2, "FALSE")
        assert second["state"]["watermarks"] == {
            series_key: [raw["source_event_at"], new_source.observation_id]
        }
        after = mode_rows(observer, RUN)
        retained, new = after["evaluations"]
        second_at = assert_row(new, wires["corrected"], 2, second)
        assert retained == old and second_at > first_at
        assert after == {
            **private,
            "run": [(second["state"], 2, False)],
            "evaluations": [old, new],
        }

    app_after, mode_after = typed_roundtrip_rows(app, mode)
    assert app_after == app_before
    changed = {
        "runs": [{**run, "evaluation_seq": 2, "state": second["state"]}],
    }
    for table in ("evaluations", "observation_refs"):
        assert len(mode_after[table]) == 2 and mode_before[table][0] in mode_after[table]
        changed[table] = mode_after[table]
    assert mode_after == {**mode_before, **changed}

    old_replay = owner.post(evaluate_path, json=first_wire)
    assert (old_replay.status_code, old_replay.headers["cache-control"], old_replay.json()) == (
        200,
        "no-store",
        first,
    )
    history = owner.get(run_path + "/evaluations")
    detail = owner.get(run_path + "/detail")
    retained = owner.get(definition_path, params={"version": 1})
    for reply in (history, detail, retained):
        assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
    assert history.json() == {"data": [first, second], "next_cursor": None}
    assert retained.json() == record
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (record, second["state"], second)
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    assert typed_roundtrip_rows(app, mode) == (app_after, mode_after)
    with psycopg.connect(mode, autocommit=True) as observer:
        assert mode_rows(observer, RUN) == after
    print(
        "S290 earlier and equal cuts: paired genuine provisional reference + strict core "
        "time ValueError + HTTP422 + independent unchanged E1; corrected +1ms reused "
        "exact event/ref IDs and wrote #2/one reference; exact E1 replay retains current #2."
    )

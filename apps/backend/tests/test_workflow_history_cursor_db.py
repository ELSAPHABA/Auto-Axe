"""Ascending ordinary evaluation cursors continue across a separately committed append."""

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_workflow_core import edge, node
from test_workflow_db import ISSUER, ORIGIN, OWNER, ROOT
from test_workflow_member_quorum_db import group_and_clock_ledgers
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE
from autoaxe.infrastructure.sessions import create_session


@pytest.mark.integration
def test_ordinary_evaluation_cursor_continues_after_separate_append(sequence_owner):
    reader, app, dry = sequence_owner
    graph = Graph.model_validate(
        {
            "workflow_id": "s253-ordinary-evaluation-cursor",
            "workflow_version": 1,
            "name": "S253 ordinary evaluation cursor",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "signal",
                    "indicator",
                    series_id="s253-fixture-signal",
                    unit="index",
                    operator="GTE",
                    threshold="10",
                    trigger="level",
                    freshness_seconds=5,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "out")],
        }
    )
    definition = graph.model_dump(mode="json")
    record = {"data": definition, "approval_hash": graph.approval_hash()}
    workflow_url = ROOT + "/workflows/" + graph.workflow_id
    saved = reader.put(workflow_url, json={"expected_version": 0, "definition": definition})
    assert (saved.status_code, saved.json()) == (200, record)

    run_id = "s253-history"
    path = ROOT + "/dry-runs/" + run_id
    pin = {"graph": definition, "children": [], "groups": []}
    pin_hash = canonical_sha256(pin)
    initial = RunState(run_id=run_id).model_dump(mode="json")
    started = reader.post(
        ROOT + "/dry-runs",
        json={
            "run_id": run_id,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": record["approval_hash"],
        },
    )
    assert (started.status_code, started.json()) == (200, initial)

    t0 = datetime(2026, 11, 27, 15, tzinfo=UTC)
    originals, evaluation_rows, source_rows = [], [], []

    def append(client, seq, value, truth):
        at = t0 + timedelta(seconds=seq - 1)
        event_id = f"s253-event-{seq}"
        observation = Observation(
            series_id="s253-fixture-signal",
            observation_id=f"s253-ref-{seq}",
            unit="index",
            value=value,
            source_event_at=at,
            available_at=at,
            quality="fixture",
        )
        body = Evaluation(
            event_id=event_id, evaluation_at=at, observations=(observation,)
        ).model_dump(mode="json")
        response = client.post(path + "/evaluate", json=body)
        assert (response.status_code, response.headers["cache-control"]) == (200, "no-store")
        result = response.json()
        state = result["state"]
        assert (state["run_id"], state["evaluation_seq"], state["evaluation_at"]) == (
            run_id,
            seq,
            body["evaluation_at"],
        )
        assert not state["stopped"] and state["reset_epoch"] == 0
        assert not any(
            state.get(key) for key in ("children", "pending", "emitted", "action_activations")
        )
        assert result["source_quality_ok"] is True
        assert result["new_intents"] == result["refresh_requests"] == []
        assert result["nodes"]["signal"]["value"] == value
        for id_ in ("signal", "out"):
            n = result["nodes"][id_]
            assert (n["raw"], n["effective"], n["input_refs"]) == (
                truth,
                truth,
                [observation.observation_id],
            )
        originals.append(result)
        evaluation_rows.append((run_id, event_id, seq, canonical_sha256(body), body, result))
        source_rows.append(
            (run_id, observation.observation_id, canonical_sha256(body["observations"][0]))
        )

    def durable():
        rows = sequence_ledger(app, dry)
        assert rows == (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, record["approval_hash"], definition)],
            [(run_id, OWNER, graph.workflow_id, 1, "imported", pin, pin_hash)],
            [
                (
                    run_id,
                    OWNER,
                    graph.workflow_id,
                    1,
                    pin_hash,
                    pin,
                    originals[-1]["state"],
                    len(originals),
                    False,
                )
            ],
            evaluation_rows,
            source_rows,
            (0, 0, 0, 0, 0),
        )
        aux = group_and_clock_ledgers(app, dry)
        assert aux[:4] == ([], [], [], (0, 0)) and aux[5] == (0, 0, 0)
        assert [r[:3] for r in aux[4]] == [r[:3] for r in evaluation_rows]
        assert all(r[3] is not None for r in aux[4])
        return rows, aux

    def page(after, expected, next_cursor=None):
        response = reader.get(path + "/evaluations", params={"after": after, "limit": 2})
        assert (response.status_code, response.headers["cache-control"], response.json()) == (
            200,
            "no-store",
            {"data": expected, "next_cursor": next_cursor},
        )
        return response

    for seq, (value, truth) in enumerate((("8", "FALSE"), ("11", "TRUE"), ("9", "FALSE")), 1):
        append(reader, seq, value, truth)
    before = durable()
    first = page(0, originals[:2], 2)
    cursor = first.json()["next_cursor"]
    page(3, [])
    assert durable() == before

    # A different legitimate same-owner session commits only after the first request settled.
    with psycopg.connect(app) as conn:
        sid, csrf = create_session(conn, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
    distinct = sid != reader.cookies.get(SESSION_COOKIE) and csrf != reader.cookies.get(CSRF_COOKIE)
    assert distinct
    with TestClient(create_app(), base_url=ORIGIN) as writer:
        writer.cookies.set(SESSION_COOKIE, sid)
        writer.cookies.set(CSRF_COOKIE, csrf)
        writer.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})
        append(writer, 4, "12", "TRUE")

    after = durable()
    assert after[0][4][:-1] == before[0][4] and after[0][5][:-1] == before[0][5]
    assert after[1][4][:-1] == before[1][4]
    continued = page(cursor, originals[2:])
    assert [
        r["state"]["evaluation_seq"] for r in [*first.json()["data"], *continued.json()["data"]]
    ] == [
        1,
        2,
        3,
        4,
    ]
    assert page(0, originals[:2], 2).content == first.content
    page(3, originals[3:])
    page(4, [])
    pinned = reader.get(workflow_url, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, record)
    detail = reader.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    detail_body = detail.json()
    assert (detail_body["definition"], detail_body["state"], detail_body["latest"]) == (
        record,
        originals[-1]["state"],
        originals[-1],
    )
    assert detail_body["clock"]["status"] == "manual" and not detail_body["committed_enrolled"]
    assert durable() == after

    for _, _, _, _, body, result in evaluation_rows:
        replay = reader.post(path + "/evaluate", json=body)
        assert (replay.status_code, replay.headers["cache-control"], replay.json()) == (
            200,
            "no-store",
            result,
        )
    assert page(0, originals[:2], 2).content == first.content
    assert page(cursor, originals[2:]).content == continued.content
    page(4, [])
    assert reader.get(path + "/detail").content == detail.content
    assert durable() == after

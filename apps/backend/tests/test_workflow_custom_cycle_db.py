"""Ordinary condition-only reset and business latch at the same reviewed DST boundary."""

from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import (
    XNYS_VERSION,
    Cycle,
    bounds,
    business_expiry,
    in_regular_session,
    new_cycle,
)
from autoaxe.domain.workflow_core import (
    Evaluation,
    Graph,
    Memory,
    Observation,
    RunState,
    evaluate,
    fresh,
)

RUN_ID = "s240-ordinary-dst"
DAYS = 3
START = datetime(2026, 10, 30, 15, tzinfo=UTC)
MONDAY = datetime(2026, 11, 2, 20, 30, tzinfo=UTC)
CLOSE = datetime(2026, 11, 3, 21, tzinfo=UTC)
OPEN = datetime(2026, 11, 4, 14, 30, tzinfo=UTC)
MS = timedelta(milliseconds=1)
OLD = Cycle(first_open=datetime(2026, 10, 30, 13, 30, tzinfo=UTC), last_close=CLOSE)
NEW = Cycle(first_open=OPEN, last_close=datetime(2026, 11, 6, 21, tzinfo=UTC))


def assert_calendar():
    assert bounds(START.date(), XNYS_VERSION) == (
        OLD.first_open,
        datetime(2026, 10, 30, 20, tzinfo=UTC),
    )
    assert all(bounds(day, XNYS_VERSION) is None for day in (date(2026, 10, 31), date(2026, 11, 1)))
    for offset in range(5):
        day = MONDAY + timedelta(days=offset)
        assert bounds(day.date(), XNYS_VERSION) == (
            day.replace(hour=14),
            day.replace(hour=21, minute=0),
        )
    assert new_cycle(START, DAYS, XNYS_VERSION) == OLD
    assert new_cycle(CLOSE, DAYS, XNYS_VERSION) == NEW
    assert business_expiry(START, DAYS, XNYS_VERSION, OLD) == CLOSE


def make_graph():
    return Graph.model_validate(
        {
            "workflow_id": "s240-custom-cycle",
            "workflow_version": 1,
            "name": "Three pinned sessions across fall DST",
            "reset_policy": {"calendar_version": XNYS_VERSION, "business_days": DAYS},
            "nodes": [
                node(
                    "signal",
                    "indicator",
                    series_id="s240-signal",
                    unit="index",
                    threshold="10",
                    trigger="level",
                    freshness_seconds=10,
                ),
                node("held", "latch", hits=1, expires_business_days=DAYS),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "held"), edge("held", "out")],
        }
    )


def frames():
    cuts = (
        (START, "11"),
        (MONDAY, "9"),
        (CLOSE - MS, "9"),
        (CLOSE, "11"),
        (CLOSE + MS, None),
        (OPEN, "9"),
    )
    for seq, (cut, value) in enumerate(cuts, 1):
        samples = ()
        if value is not None:
            # The #4 source itself is inside the regular session; its availability is at the cutoff.
            source_at = cut - timedelta(microseconds=500) if seq == 4 else cut
            sample = Observation(
                series_id="s240-signal",
                observation_id=f"s240-original-{seq}",
                unit="index",
                value=value,
                source_event_at=source_at,
                available_at=cut,
                quality="fixture",
            )
            assert in_regular_session(source_at, XNYS_VERSION)
            assert fresh(sample, cut, "index", 10)
            samples = (sample,)
        assert in_regular_session(cut, XNYS_VERSION) is (seq not in {4, 5})
        yield Evaluation(event_id=f"s240-e{seq}", evaluation_at=cut, observations=samples)


def assert_result(raw, result, seq):
    nodes, state = result["nodes"], result["state"]
    in_old = seq <= 3
    assert (state["run_id"], state["evaluation_seq"], state["evaluation_at"]) == (
        RUN_ID,
        seq,
        raw["evaluation_at"],
    )
    assert (state["reset_epoch"], state["cycle"]) == (
        0 if in_old else 1,
        (OLD if in_old else NEW).model_dump(mode="json"),
    )
    assert not any(
        state[name] for name in ("stopped", "pending", "emitted", "refresh_attempted", "children")
    )
    assert not state.get("action_activations")  # Omitted on the wire when empty.
    assert result["refresh_requests"] == result["new_intents"] == []
    assert set(nodes) == {"signal", "held", "out"}

    if seq in {4, 5}:
        assert not result["source_quality_ok"] and not state["memory"] and not state["watermarks"]
        for item in nodes.values():
            assert (
                item["raw"],
                item["effective"],
                item["reason"],
                item["input_refs"],
                item["hits"],
            ) == (
                "UNEVALUATED",
                "UNEVALUATED",
                "outside_regular_session",
                [],
                0,
            )
        return

    [sample] = raw["observations"]
    value = sample["value"]
    refs = [sample["observation_id"]]
    assert result["source_quality_ok"]
    assert state["watermarks"] == {
        canonical_sha256(["series", sample["series_id"]]): [sample["source_event_at"], *refs]
    }
    raw_truth = "TRUE" if seq == 1 else "FALSE"
    held_truth = "TRUE" if in_old else "FALSE"
    signal, held, final = (nodes[name] for name in ("signal", "held", "out"))
    assert (signal["raw"], signal["effective"], signal["reason"], signal["value"]) == (
        raw_truth,
        raw_truth,
        "evaluated",
        value,
    )
    assert (held["raw"], held["effective"], held["reason"], held["hits"]) == (
        raw_truth,
        held_truth,
        "latched",
        1 if in_old else 0,
    )
    assert (final["raw"], final["effective"], final["reason"]) == (
        held_truth,
        held_truth,
        "condition_result",
    )
    assert signal["input_refs"] == held["input_refs"] == final["input_refs"] == refs
    expected_memory = (
        Memory(
            hits=1,
            expires=CLOSE,
            last_ref=canonical_sha256(["s240-original-1"]),
            armed=seq != 1,
        )
        if in_old
        else Memory()
    )
    assert state["memory"]["held"] == expected_memory.model_dump(mode="json")


def committed_times_and_effects(dry):
    with psycopg.connect(dry) as conn:
        commits = conn.execute(
            "SELECT run_id,event_id,evaluation_seq,committed_at FROM workflow.evaluations "
            "ORDER BY run_id,evaluation_seq"
        ).fetchall()
        effects = conn.execute(
            "SELECT (SELECT count(*) FROM workflow.worker_pool),"
            "(SELECT count(*) FROM workflow.refresh_snapshots),"
            "(SELECT count(*) FROM workflow.market_captures)"
        ).fetchone()
    return commits, effects


@pytest.mark.integration
def test_ordinary_custom_cycle_resets_business_latch_at_fall_dst_cutoff(sequence_owner):
    client, app, dry = sequence_owner
    assert_calendar()
    graph = make_graph()
    definition = graph.model_dump(mode="json")
    record = {"data": definition, "approval_hash": graph.approval_hash()}
    definition_path = ROOT + "/workflows/" + graph.workflow_id
    saved = client.put(definition_path, json={"expected_version": 0, "definition": definition})
    assert (saved.status_code, saved.json()) == (200, record)
    initial = RunState(run_id=RUN_ID)
    started = client.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN_ID,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": record["approval_hash"],
        },
    )
    assert (started.status_code, started.json()) == (200, initial.model_dump(mode="json"))
    payload = {"graph": definition, "groups": [], "children": []}
    digest = canonical_sha256(payload)
    path = ROOT + "/dry-runs/" + RUN_ID
    rows, originals, refs = [], [], []
    checkpoint = committed_times_and_effects(dry)
    assert checkpoint == ([], (0, 0, 0))
    for seq, event in enumerate(frames(), 1):
        raw = event.model_dump(mode="json")
        response = client.post(path + "/evaluate", json=raw)
        assert response.status_code == 200, response.json()
        result = response.json()
        assert_result(raw, result, seq)
        rows.append((RUN_ID, event.event_id, seq, canonical_sha256(raw), raw, result))
        originals.append(result)
        refs.extend(
            (RUN_ID, sample["observation_id"], canonical_sha256(sample))
            for sample in raw["observations"]
        )
        ledger = sequence_ledger(app, dry)
        assert ledger == (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, record["approval_hash"], definition)],
            [(RUN_ID, OWNER, graph.workflow_id, 1, "imported", payload, digest)],
            [(RUN_ID, OWNER, graph.workflow_id, 1, digest, payload, result["state"], seq, False)],
            rows,
            sorted(refs),
            (0, 0, 0, 0, 0),
        )
        commits, effects = current = committed_times_and_effects(dry)
        assert effects == (0, 0, 0) and commits[:-1] == checkpoint[0]
        assert (
            len(commits) == seq and commits[-1][:3] == rows[-1][:3] and commits[-1][3] is not None
        )
        checkpoint = current

        if seq == 4:
            # The boundary result is already committed; retry the same bytes before advancing.
            assert refs[-1][1] == "s240-original-4"
            retry = client.post(path + "/evaluate", json=raw)
            assert (retry.status_code, retry.json()) == (200, result)
            assert (
                sequence_ledger(app, dry) == ledger and committed_times_and_effects(dry) == current
            )
        if seq == 5:
            before = originals[3]["state"]
            assert result["state"] == {
                **before,
                "evaluation_seq": 5,
                "evaluation_at": raw["evaluation_at"],
            }
            assert not raw["observations"] and len(refs) == 4

    assert len(rows) == 6 and len(refs) == 5
    assert [r["state"]["reset_epoch"] for r in originals] == [0, 0, 0, 1, 1, 1]
    pinned = client.get(definition_path, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, record)
    detail = client.get(path + "/detail")
    assert detail.status_code == 200 and detail.headers["cache-control"] == "no-store"
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        record,
        originals[-1]["state"],
        originals[-1],
    )
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    history = {"data": originals, "next_cursor": None}
    page = client.get(path + "/evaluations")
    assert (page.status_code, page.json()) == (200, history)

    imported = Graph.model_validate(ledger[2][0][5]["graph"])
    prior = initial
    for _, _, _, _, raw, original in ledger[4]:
        rebuilt = evaluate(imported, prior, Evaluation.model_validate(raw))
        assert rebuilt.model_dump(mode="json") == original
        prior = rebuilt.state
        retry = client.post(path + "/evaluate", json=raw)
        assert (retry.status_code, retry.json()) == (200, original)
    assert client.get(path + "/detail").json() == view
    assert client.get(path + "/evaluations").json() == history
    assert sequence_ledger(app, dry) == ledger and committed_times_and_effects(dry) == checkpoint

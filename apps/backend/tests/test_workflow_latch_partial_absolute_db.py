"""A fixed absolute cutoff precedes a would-be second ordinary Latch hit."""

from datetime import UTC, datetime, timedelta

import pytest
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_member_quorum_db import group_and_clock_ledgers
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.types import utc_string
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState

T = datetime(2026, 11, 27, 15, tzinfo=UTC)
DEADLINE = T + timedelta(seconds=10)
SERIES = "s255-fixture-signal"


def definition():
    return Graph.model_validate(
        {
            "workflow_id": "s255-absolute-partial",
            "workflow_version": 1,
            "name": "S255 fixed absolute partial latch",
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
                node("hold", "latch", hits=2, expires_at=utc_string(DEADLINE)),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "hold"), edge("hold", "out")],
        }
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "at_cutoff",
    [pytest.param(False, id="one-ms-before"), pytest.param(True, id="at-fixed-cutoff")],
)
def test_ordinary_absolute_cutoff_precedes_second_latch_hit(sequence_owner, at_cutoff):
    owner, app, dry = sequence_owner
    graph = definition()
    graph_body = graph.model_dump(mode="json")
    record = {"data": graph_body, "approval_hash": graph.approval_hash()}
    url = ROOT + "/workflows/" + graph.workflow_id
    saved = owner.put(url, json={"expected_version": 0, "definition": graph_body})
    assert (saved.status_code, saved.json()) == (200, record)
    pin = {"graph": graph_body, "children": [], "groups": []}
    pin_hash = canonical_sha256(pin)

    run_id = "s255-fixed-partial"
    path = ROOT + "/dry-runs/" + run_id
    start = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": run_id,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": record["approval_hash"],
        },
    )
    assert (start.status_code, start.json()) == (
        200,
        RunState(run_id=run_id).model_dump(mode="json"),
    )

    # Independent databases see the same three observations; only the final evaluation cut differs.
    low_at = T + timedelta(seconds=1)
    high_at = DEADLINE - timedelta(milliseconds=2)
    last_cut = DEADLINE - timedelta(milliseconds=0 if at_cutoff else 1)
    cuts = ((T, T, "11", "TRUE"), (low_at, low_at, "9", "FALSE"), (last_cut, high_at, "11", "TRUE"))
    expected_hits = (1, 1, 0 if at_cutoff else 2)
    rows, refs, results, prior_commits = [], [], [], []
    for seq, (at, stamp, value, truth) in enumerate(cuts, 1):
        assert in_regular_session(stamp, XNYS_VERSION) and in_regular_session(at, XNYS_VERSION)
        assert timedelta() <= at - stamp < timedelta(seconds=20)
        ref = f"s255-observation-{seq}"
        raw = Evaluation(
            event_id=f"s255-event-{seq}",
            evaluation_at=at,
            observations=(
                Observation(
                    series_id=SERIES,
                    observation_id=ref,
                    unit="index",
                    value=value,
                    quality="fixture",
                    source_event_at=stamp,
                    available_at=stamp,
                ),
            ),
        ).model_dump(mode="json")
        accepted = owner.post(path + "/evaluate", json=raw)
        assert (accepted.status_code, accepted.headers["cache-control"]) == (200, "no-store")
        result = accepted.json()
        state = result["state"]
        assert (
            state["run_id"],
            state["evaluation_seq"],
            state["evaluation_at"],
            state["reset_epoch"],
        ) == (run_id, seq, raw["evaluation_at"], 0)
        assert not state["stopped"] and not any(
            state.get(key)
            for key in ("children", "pending", "emitted", "refresh_attempted", "action_activations")
        )
        assert result["source_quality_ok"] is True
        assert result["new_intents"] == result["refresh_requests"] == []
        assert state["watermarks"] == {
            canonical_sha256(["series", SERIES]): [utc_string(stamp), ref]
        }
        signal, latch, out = (result["nodes"][name] for name in ("signal", "hold", "out"))
        assert (signal["raw"], signal["effective"], signal["reason"], signal["value"]) == (
            truth,
            truth,
            "evaluated",
            value,
        )
        expired = seq == 3 and at_cutoff
        hits = expected_hits[seq - 1]
        effective = "TRUE" if hits == 2 else "FALSE"
        assert (latch["raw"], latch["effective"], latch["reason"], latch["hits"]) == (
            truth,
            effective,
            "latch_absolute_expired" if expired else "latched",
            hits,
        )
        assert (out["raw"], out["effective"], out["reason"]) == (
            effective,
            effective,
            "condition_result",
        )
        assert signal["input_refs"] == latch["input_refs"] == out["input_refs"] == [ref]
        memory = state["memory"]["hold"]
        assert (memory["hits"], memory["expires"]) == (
            hits,
            None if expired else utc_string(DEADLINE),
        )
        # The accepted scalar observation is not a consumed Latch hit at the absolute cutoff.
        last_counted = ref if seq == 3 and not expired else "s255-observation-1"
        assert memory["last_ref"] == canonical_sha256([last_counted])
        if seq in (1, 2):
            assert memory["armed"] is (seq == 2)

        results.append(result)
        rows.append((run_id, raw["event_id"], seq, canonical_sha256(raw), raw, result))
        refs.append((run_id, ref, canonical_sha256(raw["observations"][0])))
        durable = sequence_ledger(app, dry)
        assert durable == (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, record["approval_hash"], graph_body)],
            [(run_id, OWNER, graph.workflow_id, 1, "imported", pin, pin_hash)],
            [(run_id, OWNER, graph.workflow_id, 1, pin_hash, pin, state, seq, False)],
            rows,
            refs,
            (0, 0, 0, 0, 0),
        )
        aux = group_and_clock_ledgers(app, dry)
        assert aux[:4] == ([], [], [], (0, 0)) and aux[5] == (0, 0, 0)
        assert len(aux[4]) == seq and aux[4][:-1] == prior_commits
        assert aux[4][-1][:3] == rows[-1][:3] and aux[4][-1][3] is not None
        prior_commits = aux[4]

    pinned = owner.get(url, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, record)
    detail = owner.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        record,
        results[-1]["state"],
        results[-1],
    )
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    history = owner.get(path + "/evaluations")
    assert (history.status_code, history.headers["cache-control"], history.json()) == (
        200,
        "no-store",
        {"data": results, "next_cursor": None},
    )
    for _, _, _, _, body, result in rows:
        replay = owner.post(path + "/evaluate", json=body)
        assert (replay.status_code, replay.headers["cache-control"], replay.json()) == (
            200,
            "no-store",
            result,
        )
    assert owner.get(path + "/detail").content == detail.content
    assert owner.get(path + "/evaluations").content == history.content
    assert sequence_ledger(app, dry) == durable and group_and_clock_ledgers(app, dry) == aux

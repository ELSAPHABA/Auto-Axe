"""A nested scalar TTL gap restarts the ordinary parent's continuous Wait."""

from datetime import UTC, datetime, timedelta

import psycopg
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
SERIES = "s247-fixture-signal"
SECONDS = 5


def pinned_definitions():
    common = {"workflow_version": 1, "reset_policy": {"calendar_version": XNYS_VERSION}}
    child = Graph.model_validate(
        {
            **common,
            "workflow_id": "s247-child",
            "name": "Same-valued five-second child source",
            "nodes": [
                node(
                    "signal",
                    "indicator",
                    series_id=SERIES,
                    unit="index",
                    threshold="10",
                    trigger="level",
                    freshness_seconds=SECONDS,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "out")],
        }
    )
    parent = Graph.model_validate(
        {
            **common,
            "workflow_id": "s247-parent",
            "name": "Parent five-second continuous Wait",
            "nodes": [
                node(
                    "child",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                ),
                node("wait", "wait", seconds=SECONDS),
                node("out", "condition_result"),
            ],
            "edges": [edge("child", "wait"), edge("wait", "out")],
        }
    )
    return child, parent


def timeline(lane):
    gap = lane == "gap"
    second_ms = 5001 if gap else 5000
    replacement_cut = T + timedelta(milliseconds=second_ms)
    first = Observation(
        series_id=SERIES,
        observation_id="s247-first",
        value="11",
        unit="index",
        source_event_at=T,
        available_at=T,
        quality="fixture",
    )
    replacement = Observation.model_validate(
        {
            **first.model_dump(mode="python"),
            "observation_id": f"s247-{lane}-replacement",
            "source_event_at": replacement_cut,
            "available_at": replacement_cut,
        }
    )
    assert (replacement_cut - T > timedelta(seconds=SECONDS)) is gap
    since = replacement_cut if gap else T
    frames = [(0, first, T, "FALSE"), (second_ms, replacement, since, "FALSE" if gap else "TRUE")]
    if gap:
        frames.extend([(10000, replacement, since, "FALSE"), (10001, replacement, since, "TRUE")])
    for seq, (ms, observation, baseline, wait) in enumerate(frames, 1):
        at = T + timedelta(milliseconds=ms)
        stamp = observation.source_event_at
        assert stamp is not None and stamp <= observation.available_at <= at
        assert at - stamp <= timedelta(seconds=SECONDS)
        assert in_regular_session(at, XNYS_VERSION) and in_regular_session(stamp, XNYS_VERSION)
        yield (
            Evaluation(
                event_id=f"s247-{lane}-e{seq}", evaluation_at=at, observations=(observation,)
            ),
            utc_string(baseline),
            wait,
        )


def assert_wait_output(run_id, seq, raw, result, since, outcome):
    state, nodes = result["state"], result["nodes"]
    assert (
        state["run_id"],
        state["evaluation_seq"],
        state["evaluation_at"],
        state["reset_epoch"],
    ) == (run_id, seq, raw["evaluation_at"], 0)
    assert (state["stopped"], state["stop_reason"]) == (False, None)
    assert result["new_intents"] == result["refresh_requests"] == []
    assert result["source_quality_ok"] is True
    assert set(nodes) == {"child", "wait", "out"}
    [obs] = raw["observations"]
    refs = [obs["observation_id"]]
    for label, raw_truth, effective, reason in (
        ("child", "TRUE", "TRUE", "child:condition_result"),
        ("wait", "TRUE", outcome, "wait"),
        ("out", outcome, outcome, "condition_result"),
    ):
        projection = nodes[label]
        assert (
            projection["raw"],
            projection["effective"],
            projection["reason"],
            projection["input_refs"],
        ) == (raw_truth, effective, reason, refs)

    assert set(state["memory"]) == {"wait"}
    wait = state["memory"]["wait"]
    assert (wait["since"], wait["last_raw"]) == (since, "TRUE")
    assert set(state["children"]) == {"child"}
    child = state["children"]["child"]
    assert (
        child["run_id"],
        child["evaluation_seq"],
        child["evaluation_at"],
        child["reset_epoch"],
    ) == (canonical_sha256([run_id, "child"]), seq, raw["evaluation_at"], 0)
    assert child["cycle"] == state["cycle"]
    mark = {canonical_sha256(["series", SERIES]): [obs["source_event_at"], obs["observation_id"]]}
    assert child["watermarks"] == state["watermarks"] == mark
    assert set(child["memory"]) == {"signal"}
    remembered = child["memory"]["signal"]
    assert (remembered["last_raw"], remembered["last_value"], remembered["last_ref"]) == (
        "TRUE",
        "11",
        canonical_sha256(refs),
    )
    for run in (state, child):
        assert not any(
            run.get(k) for k in ("emitted", "pending", "refresh_attempted", "action_activations")
        )
    return remembered


@pytest.mark.integration
def test_ordinary_pinned_child_ttl_gap_restarts_parent_wait(sequence_owner):
    client, app, dry = sequence_owner
    child, parent = pinned_definitions()
    versions = []
    records = {}
    for graph in (child, parent):
        data = graph.model_dump(mode="json")
        record = {"data": data, "approval_hash": graph.approval_hash()}
        saved = client.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": 0, "definition": data},
        )
        assert (saved.status_code, saved.json()) == (200, record)
        versions.append((graph.workflow_id, 1, record["approval_hash"], data))
        records[graph.workflow_id] = record
    parent_record = records[parent.workflow_id]
    pinned = {"graph": versions[1][3], "children": [versions[0][3]], "groups": []}
    digest = canonical_sha256(pinned)

    def references():
        with psycopg.connect(app) as conn:
            return conn.execute(
                "SELECT workflow_id,workflow_version,child_id,child_version "
                "FROM control.workflow_references"
            ).fetchall()

    assert references() == [(parent.workflow_id, 1, child.workflow_id, 1)]
    imports, summaries, expected_rows, originals, commits = [], [], [], {}, []
    observations = {}
    for lane in ("control", "gap"):
        run_id = f"s247-{lane}"
        path = ROOT + "/dry-runs/" + run_id
        initial = RunState(run_id=run_id)
        started = client.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": parent.workflow_id,
                "workflow_version": 1,
                "approval_hash": parent_record["approval_hash"],
            },
        )
        assert (started.status_code, started.json()) == (200, initial.model_dump(mode="json"))
        imports.append((run_id, OWNER, parent.workflow_id, 1, "imported", pinned, digest))
        originals[path] = []
        last_signal = None
        for seq, (event, since, wait) in enumerate(timeline(lane), 1):
            raw = event.model_dump(mode="json")
            receipt = client.post(path + "/evaluate", json=raw)
            assert (receipt.status_code, receipt.headers["cache-control"]) == (200, "no-store")
            result = receipt.json()
            remembered = assert_wait_output(run_id, seq, raw, result, since, wait)
            if seq > 2:
                assert remembered == last_signal
            last_signal = remembered
            [obs] = raw["observations"]
            observations[(run_id, obs["observation_id"])] = canonical_sha256(obs)
            originals[path].append(result)
            expected_rows.append((run_id, event.event_id, seq, canonical_sha256(raw), raw, result))
            current = (
                run_id,
                OWNER,
                parent.workflow_id,
                1,
                digest,
                pinned,
                result["state"],
                seq,
                False,
            )
            durable = sequence_ledger(app, dry)
            assert durable == (
                [(child.workflow_id, OWNER, 1), (parent.workflow_id, OWNER, 1)],
                versions,
                imports,
                [*summaries, current],
                expected_rows,
                [(run, ref, h) for (run, ref), h in sorted(observations.items())],
                (0, 0, 0, 0, 0),
            )
            extra = group_and_clock_ledgers(app, dry)
            assert extra[:4] == ([], [], [], (0, 0)) and extra[5] == (0, 0, 0)
            assert len(extra[4]) == len(expected_rows) and extra[4][:-1] == commits
            assert extra[4][-1][:3] == expected_rows[-1][:3] and extra[4][-1][3] is not None
            commits = extra[4]
        summaries.append(current)
    assert len(expected_rows) == 6 and len(observations) == 4

    details = {}
    for path, results in originals.items():
        detail = client.get(path + "/detail")
        assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
        view = detail.json()
        assert (view["definition"], view["state"], view["latest"]) == (
            parent_record,
            results[-1]["state"],
            results[-1],
        )
        assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
        details[path] = view
        history = client.get(path + "/evaluations")
        assert (history.status_code, history.json()) == (
            200,
            {"data": results, "next_cursor": None},
        )
    for run_id, _, _, _, raw, result in expected_rows:
        retry = client.post(ROOT + "/dry-runs/" + run_id + "/evaluate", json=raw)
        assert (retry.status_code, retry.headers["cache-control"], retry.json()) == (
            200,
            "no-store",
            result,
        )
    for path, results in originals.items():
        assert client.get(path + "/detail").json() == details[path]
        assert client.get(path + "/evaluations").json() == {"data": results, "next_cursor": None}
    for id_, record in records.items():
        original = client.get(ROOT + "/workflows/" + id_, params={"version": 1})
        assert (original.status_code, original.json()) == (200, record)
    assert references() == [(parent.workflow_id, 1, child.workflow_id, 1)]
    assert sequence_ledger(app, dry) == durable and group_and_clock_ledgers(app, dry) == extra

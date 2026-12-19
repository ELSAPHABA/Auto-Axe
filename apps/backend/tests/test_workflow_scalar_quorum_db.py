"""Ordinary scalar Logic 2-of-3 preserves truth separately from source quality."""

from datetime import UTC, datetime, timedelta

import pytest
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_member_quorum_db import group_and_clock_ledgers
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState

FIRST = datetime(2026, 11, 27, 15, tzinfo=UTC)
TTL = timedelta(seconds=5)
RUN_ID = "s246-logic-quorum"
LABELS = ("a", "b", "c")
REF_ORDER = ("b", "c", "a")
EXPECTED = (
    (("TRUE", "TRUE", "UNKNOWN"), "TRUE", False),
    (("TRUE", "FALSE", "UNKNOWN"), "UNKNOWN", False),
    (("FALSE", "FALSE", "UNKNOWN"), "FALSE", False),
    (("FALSE", "FALSE", "TRUE"), "FALSE", True),
)


def scalar_graph():
    return Graph.model_validate(
        {
            "workflow_id": "s246-scalar-logic",
            "workflow_version": 1,
            "name": "Two of three scalar fixture conditions",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *(
                    node(
                        label,
                        "indicator",
                        series_id=f"s246-{label}",
                        unit="index",
                        threshold="10",
                        trigger="level",
                        freshness_seconds=TTL.seconds,
                    )
                    for label in LABELS
                ),
                node("quorum", "logic", operator="N_OF_M", minimum=2),
                node("out", "condition_result"),
            ],
            # Wire observations arrive in A/B/C order, unlike the pinned incoming edges.
            "edges": [*(edge(label, "quorum") for label in REF_ORDER), edge("quorum", "out")],
        }
    )


def scalar_events():
    cuts = tuple(FIRST + timedelta(seconds=i) for i in range(4))

    def sample(label, ordinal, value, age_ms=100):
        stamp = cuts[ordinal - 1] - timedelta(milliseconds=age_ms)
        return Observation(
            series_id=f"s246-{label}",
            observation_id=f"s246-{label}-{ordinal}",
            unit="index",
            value=value,
            source_event_at=stamp,
            available_at=stamp + timedelta(milliseconds=50),
            quality="fixture",
        )

    a_hi, a_lo = sample("a", 1, "11"), sample("a", 3, "9")
    b_hi, b_lo = sample("b", 1, "11"), sample("b", 2, "9")
    c_old, c_new = sample("c", 1, "11", age_ms=5001), sample("c", 4, "11")
    frames = (
        (a_hi, b_hi, c_old),
        (a_hi, b_lo, c_old),
        (a_lo, b_lo, c_old),
        (a_lo, b_lo, c_new),
    )
    assert c_old.source_event_at is not None and FIRST - c_old.source_event_at == timedelta(
        milliseconds=5001
    )
    assert c_old == c_new.model_copy(
        update={k: getattr(c_old, k) for k in ("observation_id", "source_event_at", "available_at")}
    )
    assert [
        [after.series_id for before, after in zip(old, new, strict=True) if before != after]
        for old, new in zip(frames[:-1], frames[1:], strict=True)
    ] == [["s246-b"], ["s246-a"], ["s246-c"]]
    for i, (cut, frame) in enumerate(zip(cuts, frames, strict=True), 1):
        assert in_regular_session(cut, XNYS_VERSION)
        for obs in frame:
            stamp = obs.source_event_at
            assert stamp is not None and stamp <= obs.available_at <= cut
            assert in_regular_session(stamp, XNYS_VERSION)
            assert (cut - stamp <= TTL) is (obs is not c_old)
        yield Evaluation(event_id=f"s246-e{i}", evaluation_at=cut, observations=frame)


def assert_scalar_result(seq, raw, prior, result):
    votes, outcome, quality = EXPECTED[seq - 1]
    state, nodes = result["state"], result["nodes"]
    assert (
        state["run_id"],
        state["evaluation_seq"],
        state["evaluation_at"],
        state["reset_epoch"],
    ) == (RUN_ID, seq, raw["evaluation_at"], 0)
    assert state["stopped"] is False and state["stop_reason"] is None
    assert not any(
        state.get(k)
        for k in ("pending", "emitted", "refresh_attempted", "children", "action_activations")
    )
    assert result["refresh_requests"] == result["new_intents"] == []
    assert result["source_quality_ok"] is quality
    assert set(nodes) == {*LABELS, "quorum", "out"}

    accepted = {}
    for label, vote, obs in zip(LABELS, votes, raw["observations"], strict=True):
        observed = nodes[label]
        if vote == "UNKNOWN":
            reason, refs, value = "invalid_input", [], None
        else:
            ref = obs["observation_id"]
            accepted[label] = ref
            reason = "same_observation" if ref in prior else "evaluated"
            refs, value = [ref], obs["value"]
        assert (
            observed["raw"],
            observed["effective"],
            observed["reason"],
            observed["input_refs"],
            observed["value"],
        ) == (vote, vote, reason, refs, value)
    ordered = [accepted[label] for label in REF_ORDER if label in accepted]
    for label, reason in (("quorum", "logic"), ("out", "condition_result")):
        observed = nodes[label]
        assert (
            observed["raw"],
            observed["effective"],
            observed["reason"],
            observed["input_refs"],
            observed["value"],
            observed["selected_port"],
        ) == (outcome, outcome, reason, ordered, None, None)
    assert state["watermarks"] == {
        canonical_sha256(["series", obs["series_id"]]): [
            obs["source_event_at"],
            obs["observation_id"],
        ]
        for obs in raw["observations"]
    }


@pytest.mark.integration
def test_ordinary_scalar_logic_quorum_separates_truth_and_source_quality(sequence_owner):
    client, app, dry = sequence_owner
    graph = scalar_graph()
    definition = graph.model_dump(mode="json")
    record = {"data": definition, "approval_hash": graph.approval_hash()}
    graph_path = ROOT + "/workflows/" + graph.workflow_id
    saved = client.put(graph_path, json={"expected_version": 0, "definition": definition})
    assert (saved.status_code, saved.json()) == (200, record)
    started = client.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN_ID,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": record["approval_hash"],
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=RUN_ID).model_dump(mode="json"),
    )

    imported = {"graph": definition, "children": [], "groups": []}
    digest = canonical_sha256(imported)
    path = ROOT + "/dry-runs/" + RUN_ID
    expected_rows, originals, previous, commits = [], [], set(), []
    audit = {}
    for seq, event in enumerate(scalar_events(), 1):
        raw = event.model_dump(mode="json")
        accepted = client.post(path + "/evaluate", json=raw)
        assert (accepted.status_code, accepted.headers["cache-control"]) == (200, "no-store")
        result = accepted.json()
        assert_scalar_result(seq, raw, previous, result)
        previous = {obs["observation_id"] for obs in raw["observations"]}
        for obs in raw["observations"]:
            audit[obs["observation_id"]] = canonical_sha256(obs)
        assert len(audit) == seq + 2  # Repeated stale C is one immutable raw reference.
        originals.append(result)
        expected_rows.append((RUN_ID, event.event_id, seq, canonical_sha256(raw), raw, result))
        durable = sequence_ledger(app, dry)
        assert durable == (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, record["approval_hash"], definition)],
            [(RUN_ID, OWNER, graph.workflow_id, 1, "imported", imported, digest)],
            [(RUN_ID, OWNER, graph.workflow_id, 1, digest, imported, result["state"], seq, False)],
            expected_rows,
            [(RUN_ID, id_, value) for id_, value in sorted(audit.items())],
            (0, 0, 0, 0, 0),
        )
        extra = group_and_clock_ledgers(app, dry)
        assert extra[:4] == ([], [], [], (0, 0)) and extra[5] == (0, 0, 0)
        assert len(extra[4]) == seq and extra[4][:-1] == commits
        assert extra[4][-1][:3] == expected_rows[-1][:3] and extra[4][-1][3] is not None
        commits = extra[4]

    pinned = client.get(graph_path, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, record)
    detail = client.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        record,
        originals[-1]["state"],
        originals[-1],
    )
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    history = {"data": originals, "next_cursor": None}
    retained = client.get(path + "/evaluations")
    assert (retained.status_code, retained.json()) == (200, history)

    for _, _, _, _, raw, original in expected_rows:
        replay = client.post(path + "/evaluate", json=raw)
        assert (replay.status_code, replay.headers["cache-control"], replay.json()) == (
            200,
            "no-store",
            original,
        )
    assert client.get(path + "/detail").json() == view
    assert client.get(path + "/evaluations").json() == history
    assert sequence_ledger(app, dry) == durable and group_and_clock_ledgers(app, dry) == extra

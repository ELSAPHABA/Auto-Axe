"""Ordinary Group speed uses new source times rather than repeated polling cuts."""

from datetime import UTC, datetime, timedelta

import pytest
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_member_quorum_db import current_and_basis_refs, group_and_clock_ledgers
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import GroupPolicy, PriceSample, StockGroup
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, GroupFrame, RunState

T = datetime(2026, 11, 27, 15, tzinfo=UTC)
BASIS = T - timedelta(minutes=1)
RUN = "s249-group-speed"
TTL = 20
GROUP = StockGroup.model_validate(
    {
        "group_id": "s249-timed-group",
        "version": 1,
        "name": "Equal-weight source-time fixture",
        "members": [
            {"instrument_id": f"fixture:S249-{key}:equity", "exchange": "XNYS"}
            for key in ("Z", "A")
        ],
    }
)
POLICY = GroupPolicy(
    as_of=T,
    reference_at=BASIS,
    session_id="2026-11-27",
    max_age_seconds=TTL,
    max_skew_seconds=1,
    min_count=2,
    partial=False,
)
# First-use event index for the group's original cached snapshot, exact result,
# reason, value, and how many distinct raw observation/basis identities exist.
EXPECTED = (
    (0, "UNKNOWN", "invalid_input", None, 4),
    (1, "UNKNOWN", "evaluated", "0", 6),
    (1, "UNKNOWN", "same_group_frame", "0", 6),
    (3, "TRUE", "evaluated", "4", 8),
    (3, "FALSE", "same_group_frame", "4", 8),
)


def definition():
    return Graph.model_validate(
        {
            "workflow_id": "s249-condition",
            "workflow_version": 1,
            "name": "Group-speed source-time CROSS_UP",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "speed",
                    "group_condition",
                    group_id=GROUP.group_id,
                    group_version=1,
                    group_checksum=GROUP.checksum(),
                    policy_checksum=POLICY.checksum(),
                    metric="GROUP_RETURN_SPEED",
                    threshold="4",
                    trigger="cross_up",
                    freshness_seconds=TTL,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("speed", "out")],
        }
    )


def timeline():
    members = tuple(member.instrument_id for member in GROUP.members)
    source_times = tuple(T + timedelta(seconds=s) for s in (0, 15, 30))
    original = tuple(
        tuple(
            PriceSample(
                instrument_id=ident,
                observation_id=f"s249-source-{frame}-{member}",
                baseline_id=f"s249-basis-{member}",
                price=price,
                baseline="100",
                source_event_at=stamp,
                available_at=stamp + timedelta(milliseconds=100),
                baseline_at=BASIS,
                baseline_available_at=BASIS + timedelta(milliseconds=100),
                session_id=POLICY.session_id,
                adjustment=POLICY.adjustment,
                quality="fixture",
            )
            for member, ident in enumerate(members, 1)
        )
        for frame, (stamp, price) in enumerate(
            zip(source_times, ("100", "100", "101"), strict=True), 1
        )
    )
    chosen = (0, 1, 1, 2, 2)
    cuts = tuple(T + timedelta(milliseconds=ms) for ms in (250, 16500, 19000, 31750, 32250))
    assert all(in_regular_session(t, XNYS_VERSION) for t in (BASIS, *source_times, *cuts))
    assert source_times[2] - source_times[1] == timedelta(seconds=15)
    assert cuts[3] - cuts[1] == timedelta(milliseconds=15250)
    assert cuts[3] - cuts[2] == timedelta(milliseconds=12750)
    for idx, (cut, frame) in enumerate(zip(cuts, chosen, strict=True)):
        if idx:
            assert cut - source_times[chosen[idx - 1]] <= timedelta(seconds=TTL)
        assert all(BASIS < s.source_event_at <= s.available_at <= cut for s in original[frame])
        yield Evaluation(
            event_id=f"s249-e{idx + 1}",
            evaluation_at=cut,
            groups=(
                GroupFrame(
                    group_id=GROUP.group_id,
                    version=1,
                    policy=POLICY.model_copy(update={"as_of": cut}),
                    samples=original[frame],
                ),
            ),
        )


def assert_speed_result(result, bodies, index):
    original_index, truth, reason, value, _ = EXPECTED[index]
    raw = bodies[index]
    [frame] = raw["groups"]
    state, nodes = result["state"], result["nodes"]
    assert (
        state["run_id"],
        state["evaluation_seq"],
        state["evaluation_at"],
        state["reset_epoch"],
    ) == (RUN, index + 1, raw["evaluation_at"], 0)
    assert not state["stopped"] and state["stop_reason"] is None
    assert not any(
        state.get(k)
        for k in ("pending", "emitted", "refresh_attempted", "children", "action_activations")
    )
    assert result["new_intents"] == result["refresh_requests"] == []
    assert result["source_quality_ok"] is (index >= 3)
    assert set(nodes) == {"speed", "out"}

    samples = frame["samples"]
    paired = {s["instrument_id"]: [s["observation_id"], s["baseline_id"]] for s in samples}
    refs = [ref for ident in sorted(paired) for ref in paired[ident]]
    accepted = refs if index else []
    assert (
        nodes["speed"]["raw"],
        nodes["speed"]["effective"],
        nodes["speed"]["reason"],
        nodes["speed"]["value"],
        nodes["speed"]["input_refs"],
    ) == (truth, truth, reason, value, accepted)
    assert (
        nodes["out"]["raw"],
        nodes["out"]["effective"],
        nodes["out"]["reason"],
        nodes["out"]["input_refs"],
    ) == (truth, truth, "condition_result", accepted)
    assert state["watermarks"] == {
        canonical_sha256(["group", GROUP.group_id, 1, s["instrument_id"]]): [
            s["source_event_at"],
            s["observation_id"],
        ]
        for s in samples
    }

    memory = state["memory"]["speed"]
    snapshot = memory["group_snapshot"]
    [base] = bodies[original_index]["groups"]
    source_times = {s["instrument_id"]: s["source_event_at"] for s in samples}
    mean = "1" if index >= 3 else "0"
    assert (
        snapshot["group_id"],
        snapshot["version"],
        snapshot["group_checksum"],
        snapshot["policy_checksum"],
        snapshot["policy"],
    ) == (GROUP.group_id, 1, GROUP.checksum(), POLICY.checksum(), base["policy"])
    assert (
        snapshot["quality"],
        snapshot["reason"],
        snapshot["valid_count"],
        snapshot["total_count"],
        snapshot["coverage"],
        snapshot["weight_coverage"],
        snapshot["excluded"],
    ) == ("fixture", None, 2, 2, "100", "100", {})
    assert snapshot["source_times"] == source_times and snapshot["input_refs"] == paired
    assert snapshot["returns"] == {member: mean for member in paired}
    assert snapshot["metrics"]["GROUP_AVG_RETURN"] == mean
    assert snapshot["metrics"]["GROUP_RETURN_SPEED"] is None
    assert (memory["group_refs"], memory["baseline_refs"], memory["last_sample_at"]) == (
        refs,
        [paired[ident][1] for ident in sorted(paired)],
        max(source_times.values()),
    )
    assert (memory["last_value"], memory["last_ref"], memory["last_raw"]) == (
        value,
        canonical_sha256(refs) if index else None,
        "TRUE" if index >= 3 else "UNKNOWN",
    )
    return memory


@pytest.mark.integration
def test_ordinary_group_speed_crosses_once_from_distinct_source_time(sequence_owner):
    client, app, dry = sequence_owner
    group_data = GROUP.model_dump(mode="json")
    group_record = {"data": group_data, "checksum": GROUP.checksum()}
    group_path = ROOT + "/groups/" + GROUP.group_id
    created = client.put(group_path, json={"expected_version": 0, "definition": group_data})
    assert (created.status_code, created.json()) == (200, group_record)
    graph = definition()
    data = graph.model_dump(mode="json")
    record = {"data": data, "approval_hash": graph.approval_hash()}
    workflow_path = ROOT + "/workflows/" + graph.workflow_id
    saved = client.put(workflow_path, json={"expected_version": 0, "definition": data})
    assert (saved.status_code, saved.json()) == (200, record)
    started = client.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": record["approval_hash"],
        },
    )
    assert (started.status_code, started.json()) == (
        200,
        RunState(run_id=RUN).model_dump(mode="json"),
    )

    pinned = {"graph": data, "groups": [group_data], "children": []}
    digest = canonical_sha256(pinned)
    path = ROOT + "/dry-runs/" + RUN
    audit = set()
    bodies, expected_rows, outputs, memories, commits = [], [], [], [], []
    for index, event in enumerate(timeline()):
        raw = event.model_dump(mode="json")
        bodies.append(raw)
        response = client.post(path + "/evaluate", json=raw)
        assert (response.status_code, response.headers["cache-control"]) == (200, "no-store")
        result = response.json()
        memories.append(assert_speed_result(result, bodies, index))
        original, _, _, _, count = EXPECTED[index]
        if original != index:
            assert memories[index] == memories[original]
            assert raw["groups"][0]["samples"] == bodies[original]["groups"][0]["samples"]
        outputs.append(result)
        [frame] = raw["groups"]
        audit.update(current_and_basis_refs(RUN, frame["samples"]))
        assert len(audit) == count
        seq = index + 1
        expected_rows.append((RUN, event.event_id, seq, canonical_sha256(raw), raw, result))
        durable = sequence_ledger(app, dry)
        assert durable == (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, record["approval_hash"], data)],
            [(RUN, OWNER, graph.workflow_id, 1, "imported", pinned, digest)],
            [(RUN, OWNER, graph.workflow_id, 1, digest, pinned, result["state"], seq, False)],
            expected_rows,
            sorted(audit),
            (0, 0, 0, 0, 0),
        )
        extra = group_and_clock_ledgers(app, dry)
        assert extra[:4] == (
            [(GROUP.group_id, OWNER, 1, None)],
            [(GROUP.group_id, 1, group_record["checksum"], group_data)],
            [(graph.workflow_id, 1, GROUP.group_id, 1)],
            (0, 0),
        ) and extra[5] == (0, 0, 0)
        assert len(extra[4]) == seq and extra[4][:-1] == commits
        assert extra[4][-1][:3] == expected_rows[-1][:3] and extra[4][-1][3] is not None
        commits = extra[4]
    assert len(outputs) == len(EXPECTED) == 5

    detail = client.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        record,
        outputs[-1]["state"],
        outputs[-1],
    )
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    history = {"data": outputs, "next_cursor": None}
    read = client.get(path + "/evaluations")
    assert (read.status_code, read.json()) == (200, history)
    for _, _, _, _, body, result in expected_rows:
        retry = client.post(path + "/evaluate", json=body)
        assert (retry.status_code, retry.headers["cache-control"], retry.json()) == (
            200,
            "no-store",
            result,
        )
    for target, expected in ((group_path, group_record), (workflow_path, record)):
        read = client.get(target, params={"version": 1})
        assert (read.status_code, read.json()) == (200, expected)
    assert client.get(path + "/detail").json() == view
    assert client.get(path + "/evaluations").json() == history
    assert sequence_ledger(app, dry) == durable and group_and_clock_ledgers(app, dry) == extra

"""Ordinary Group speed cannot carry a derivative across strict member expiry."""

from datetime import UTC, datetime, timedelta

import pytest
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_member_quorum_db import current_and_basis_refs, group_and_clock_ledgers
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import GroupPolicy, GroupSnapshot, PriceSample, StockGroup
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import (
    Evaluation,
    Graph,
    GroupFrame,
    Memory,
    NodeResult,
    RunState,
    Truth,
)

T = datetime(2026, 11, 27, 15, tzinfo=UTC)
BASIS = T - timedelta(seconds=1)
A = "fixture:S273-A:equity"
B = "fixture:S273-B:equity"
RUN = "s273-ordinary"
GROUP = StockGroup.model_validate(
    {
        "group_id": "s273-speed-gap",
        "version": 1,
        "name": "S273 synthetic equal-weight speed gap",
        "members": [{"instrument_id": ident, "exchange": "XNYS"} for ident in (B, A)],
    }
)
POLICY = GroupPolicy(
    as_of=T,
    reference_at=BASIS,
    session_id="2026-11-27",
    max_age_seconds=6,
    max_skew_seconds=6,
    min_count=2,
    partial=False,
)


def sample(letter, index, offset, price):
    stamp = T + timedelta(seconds=offset)
    return PriceSample(
        instrument_id=A if letter == "A" else B,
        observation_id=f"s273-current-{letter}-{index}",
        baseline_id=f"s273-basis-{letter}",
        price=price,
        baseline="100",
        source_event_at=stamp,
        available_at=stamp,
        baseline_at=BASIS,
        baseline_available_at=BASIS,
        session_id=POLICY.session_id,
        adjustment=POLICY.adjustment,
        quality="fixture",
    )


def assert_snapshot(snapshot, frame, paired, source_times, returned, mean):
    assert (
        snapshot["group_id"],
        snapshot["version"],
        snapshot["group_checksum"],
        snapshot["policy_checksum"],
        snapshot["policy"],
    ) == (GROUP.group_id, 1, GROUP.checksum(), POLICY.checksum(), frame["policy"])
    assert (
        snapshot["quality"],
        snapshot["reason"],
        snapshot["valid_count"],
        snapshot["total_count"],
        snapshot["coverage"],
        snapshot["weight_coverage"],
        snapshot["excluded"],
    ) == (
        ("UNKNOWN", "strict_coverage", 1, 2, "50", "50", {B: "stale"})
        if mean is None
        else ("fixture", None, 2, 2, "100", "100", {})
    )
    assert snapshot["input_refs"] == {k: paired[k] for k in returned}
    assert snapshot["returns"] == returned
    assert snapshot["source_times"] == {k: source_times[k] for k in returned}
    assert snapshot["metrics"]["GROUP_AVG_RETURN"] == mean
    # A standalone snapshot is not the evaluator's temporal speed proof.
    assert snapshot["metrics"]["GROUP_RETURN_SPEED"] is None
    assert snapshot["derived_inputs"] == {}


@pytest.mark.integration
def test_ordinary_group_speed_requires_new_baseline_after_carried_member_expiry(sequence_owner):
    owner, app, mode = sequence_owner
    group_data = GROUP.model_dump(mode="json")
    group_record = {"data": group_data, "checksum": GROUP.checksum()}
    group_path = ROOT + "/groups/" + GROUP.group_id
    group_save = owner.put(group_path, json={"expected_version": 0, "definition": group_data})
    assert (group_save.status_code, group_save.json()) == (200, group_record)

    graph = Graph.model_validate(
        {
            "workflow_id": "s273-carry-speed",
            "workflow_version": 1,
            "name": "S273 ordinary derivative warm-up after stale carry",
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
                    operator="GTE",
                    threshold="20",
                    trigger="level",
                    freshness_seconds=6,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("speed", "out")],
        }
    )
    graph_data, approval = graph.model_dump(mode="json"), graph.approval_hash()
    record = {"data": graph_data, "approval_hash": approval}
    workflow_path = ROOT + "/workflows/" + graph.workflow_id
    saved = owner.put(workflow_path, json={"expected_version": 0, "definition": graph_data})
    assert (saved.status_code, saved.json()) == (200, record)
    pin = {"graph": graph_data, "children": [], "groups": [group_data]}
    digest = canonical_sha256(pin)
    path = ROOT + "/dry-runs/" + RUN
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

    a0, a1, a2 = (
        sample("A", i, offset, price)
        for i, (offset, price) in enumerate(((0, "100"), (6, "104"), (10, "106")))
    )
    b0, b1 = sample("B", 0, 0, "100"), sample("B", 1, 7, "100")
    # Identical E2/E3 bytes for each sample, then a same-return B refresh.
    steps = (
        (0, a0, b0, "0", "0", None, 4),
        (6000, a1, b0, "4", "2", "20", 5),
        (6001, a1, b0, "4", None, None, 5),
        (7000, a1, b1, "4", "2", None, 6),
        (10250, a2, b1, "6", "3", "20", 7),
    )
    # The resumed numerator is 1 pp over 3 s of source time, not 3.25 s between polls.
    assert a2.source_event_at - b1.source_event_at == timedelta(seconds=3)
    assert steps[4][0] - steps[3][0] == 3250
    assert in_regular_session(BASIS, XNYS_VERSION)
    outputs, rows, commits = [], [], []
    audit = set()
    for seq, (cut_ms, a, b, a_return, mean, speed, count) in enumerate(steps, 1):
        cut = T + timedelta(milliseconds=cut_ms)
        assert in_regular_session(cut, XNYS_VERSION)
        for source in (a, b):
            assert in_regular_session(source.source_event_at, XNYS_VERSION)
            assert BASIS < source.source_event_at == source.available_at <= cut
        assert abs(a.source_event_at - b.source_event_at) <= timedelta(seconds=6)
        assert cut - a.source_event_at <= timedelta(seconds=6)
        assert (cut - b.source_event_at <= timedelta(seconds=6)) is (seq != 3)
        if seq in (2, 3):
            assert a.source_event_at - b.source_event_at == timedelta(seconds=6)
            assert cut - b.source_event_at == timedelta(milliseconds=cut_ms)
        event = Evaluation(
            event_id=f"s273-e{seq}",
            evaluation_at=cut,
            groups=(
                GroupFrame(
                    group_id=GROUP.group_id,
                    version=1,
                    policy=POLICY.model_copy(update={"as_of": cut}),
                    samples=(b, a),
                ),
            ),
        )
        raw = event.model_dump(mode="json")
        [frame] = raw["groups"]
        samples = frame["samples"]
        paired = {s["instrument_id"]: [s["observation_id"], s["baseline_id"]] for s in samples}
        source_times = {s["instrument_id"]: s["source_event_at"] for s in samples}
        refs = tuple(ref for ident in (A, B) for ref in paired[ident])
        returns = {A: a_return} if mean is None else {A: a_return, B: "0"}
        preview = None
        if seq in (2, 3, 4):
            before = sequence_ledger(app, mode), group_and_clock_ledgers(app, mode)
            read = owner.post(
                group_path + "/aggregate", json={k: v for k, v in frame.items() if k != "group_id"}
            )
            assert (read.status_code, read.headers["cache-control"]) == (200, "no-store")
            preview = read.json()
            assert_snapshot(preview, frame, paired, source_times, returns, mean)
            assert (sequence_ledger(app, mode), group_and_clock_ledgers(app, mode)) == before

        response = owner.post(path + "/evaluate", json=raw)
        assert (response.status_code, response.headers["cache-control"]) == (200, "no-store")
        result = response.json()
        state = result["state"]
        assert (
            state["run_id"],
            state["evaluation_seq"],
            state["evaluation_at"],
            state["reset_epoch"],
            state["stopped"],
            state["stop_reason"],
        ) == (RUN, seq, raw["evaluation_at"], 0, False, None)
        assert not any(
            state.get(k)
            for k in ("children", "pending", "emitted", "refresh_attempted", "action_activations")
        )
        assert result["new_intents"] == result["refresh_requests"] == []
        known = speed is not None
        truth = Truth.TRUE if known else Truth.UNKNOWN
        proof = refs if known else ()
        assert result["source_quality_ok"] is known
        assert result["nodes"] == {
            "speed": NodeResult(
                raw=truth,
                effective=truth,
                reason="evaluated" if known else "invalid_input",
                input_refs=proof,
                value=speed,
            ).model_dump(mode="json"),
            "out": NodeResult(
                raw=truth, effective=truth, reason="condition_result", input_refs=proof
            ).model_dump(mode="json"),
        }
        assert state["watermarks"] == {
            canonical_sha256(["group", GROUP.group_id, 1, s["instrument_id"]]): [
                s["source_event_at"],
                s["observation_id"],
            ]
            for s in samples
        }
        memory = Memory()
        if mean is not None:
            snapshot = state["memory"]["speed"]["group_snapshot"]
            assert_snapshot(snapshot, frame, paired, source_times, returns, mean)
            if preview is not None:
                assert snapshot == preview
            memory = Memory(
                group_snapshot=GroupSnapshot.model_validate(snapshot),
                group_refs=refs,
                last_sample_at=max(a.source_event_at, b.source_event_at),
                baseline_refs=refs[1::2],
                last_ref=canonical_sha256(proof) if known else None,
                last_raw=truth,
                last_value=speed,
                baseline=speed,
                extreme=speed,
            )
        assert state["memory"] == {"speed": memory.model_dump(mode="json")}
        if seq == 3:
            # Raw input identity and watermarks survive; accepted temporal memory does not.
            assert samples == rows[-1][4]["groups"][0]["samples"]
            assert state["watermarks"] == outputs[-1]["state"]["watermarks"]
        outputs.append(result)
        rows.append((RUN, event.event_id, seq, canonical_sha256(raw), raw, result))
        audit.update(current_and_basis_refs(RUN, samples))
        assert len(audit) == count
        durable = sequence_ledger(app, mode)
        assert durable == (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, approval, graph_data)],
            [(RUN, OWNER, graph.workflow_id, 1, "imported", pin, digest)],
            [(RUN, OWNER, graph.workflow_id, 1, digest, pin, state, seq, False)],
            rows,
            sorted(audit),
            (0, 0, 0, 0, 0),
        )
        aux = group_and_clock_ledgers(app, mode)
        assert aux[:4] == (
            [(GROUP.group_id, OWNER, 1, None)],
            [(GROUP.group_id, 1, group_record["checksum"], group_data)],
            [(graph.workflow_id, 1, GROUP.group_id, 1)],
            (0, 0),
        ) and aux[5] == (0, 0, 0)
        assert aux[4][:-1] == commits and len(aux[4]) == seq
        assert aux[4][-1][:3] == rows[-1][:3] and aux[4][-1][3] is not None
        commits = aux[4]

    for target, expected in ((group_path, group_record), (workflow_path, record)):
        read = owner.get(target, params={"version": 1})
        assert (read.status_code, read.json()) == (200, expected)
    detail = owner.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["latest"], view["state"]) == (
        record,
        outputs[-1],
        outputs[-1]["state"],
    )
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    history = owner.get(path + "/evaluations")
    assert (history.status_code, history.headers["cache-control"], history.json()) == (
        200,
        "no-store",
        {"data": outputs, "next_cursor": None},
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
    assert sequence_ledger(app, mode) == durable and group_and_clock_ledgers(app, mode) == aux

"""Accepted partial owner preview versus quorum and full-weighted fixture conditions."""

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

FIRST = datetime(2026, 11, 27, 15, tzinfo=UTC)
REFERENCE = FIRST - timedelta(minutes=1)
RUN_ID = "s232-partial-then-complete"
POLICY = GroupPolicy(
    as_of=FIRST,
    reference_at=REFERENCE,
    session_id="2026-11-27",
    partial=True,
    min_count=2,
    min_coverage="60",
    min_weight_coverage="80",
    max_age_seconds=5,
    max_skew_seconds=10,
)
GROUP = StockGroup.model_validate(
    {
        "group_id": "s232-approved-partial-group",
        "version": 1,
        "name": "S232 unequal fixture weights",
        "weighting_method": "fixed",
        "members": [
            {"instrument_id": f"fixture:S232-{ident}:equity", "exchange": "XNYS", "weight": weight}
            for ident, weight in (("Z", "3"), ("A", "2"), ("M", "1"))
        ],
    }
)


def definition():
    pin = {
        "group_id": GROUP.group_id,
        "group_version": 1,
        "group_checksum": GROUP.checksum(),
        "policy_checksum": POLICY.checksum(),
        "freshness_seconds": 5,
        "trigger": "level",
    }
    return Graph.model_validate(
        {
            "workflow_id": "s232-member-vs-full-group",
            "workflow_version": 1,
            "name": "S232 accepted partial metrics and full group evidence",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "members",
                    "group_member_condition",
                    **pin,
                    aggregation="N_OF_M",
                    minimum=2,
                    threshold="1",
                ),
                node(
                    "weighted",
                    "group_condition",
                    **pin,
                    metric="GROUP_WEIGHTED_RETURN",
                    threshold="2",
                ),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("members", "both"), edge("weighted", "both"), edge("both", "out")],
        }
    )


def fixture_events():
    samples = tuple(
        PriceSample(
            instrument_id=member.instrument_id,
            observation_id=f"s232-current-{i}",
            baseline_id=f"s232-basis-{i}",
            price=price,
            baseline="100",
            source_event_at=FIRST,
            available_at=FIRST + timedelta(milliseconds=500 if i == 3 else 0),
            baseline_at=REFERENCE,
            baseline_available_at=REFERENCE + timedelta(milliseconds=200),
            session_id=POLICY.session_id,
            adjustment=POLICY.adjustment,
            quality="fixture",
        )
        for i, (member, price) in enumerate(
            zip(GROUP.members, ("104", "103", "100"), strict=True), 1
        )
    )
    for i in (1, 2):
        cut = FIRST + timedelta(seconds=i - 1)
        policy = POLICY.model_copy(update={"as_of": cut})
        yield Evaluation(
            event_id=f"s232-cut-{i}",
            evaluation_at=cut,
            groups=[
                GroupFrame(
                    group_id=GROUP.group_id, version=1, policy=policy, samples=samples[: i + 1]
                )
            ],
        )


def pairs(samples):
    return {
        sample["instrument_id"]: [sample["observation_id"], sample["baseline_id"]]
        for sample in samples
    }


def assert_preview(view, group_frame, count):
    samples = group_frame["samples"]
    expected_refs = pairs(samples)
    assert (view["group_id"], view["version"], view["group_checksum"], view["policy_checksum"]) == (
        GROUP.group_id,
        1,
        GROUP.checksum(),
        POLICY.checksum(),
    )
    assert view["policy"] == group_frame["policy"] and view["derived_inputs"] == {}
    assert (view["quality"], view["reason"], view["valid_count"], view["total_count"]) == (
        "fixture",
        None,
        count,
        3,
    )
    complete = count == 3
    assert view["excluded"] == ({} if complete else {GROUP.members[2].instrument_id: "missing"})
    assert (
        view["coverage"],
        view["weight_coverage"],
        view["metrics"]["GROUP_WEIGHTED_RETURN"],
    ) == (
        ("100", "100", "3")
        if complete
        else ("66.66666666666666666666666667", "83.33333333333333333333333333", "3.6")
    )
    assert view["metrics"]["GROUP_COVERAGE"] == view["coverage"]
    assert view["returns"] == dict(zip(expected_refs, ("4", "3", "0")[:count], strict=True))
    assert view["input_refs"] == expected_refs
    assert view["source_times"] == {
        sample["instrument_id"]: sample["source_event_at"] for sample in samples
    }


def node_result(value, reason, refs, *, hits=0, number=None):
    return {
        "raw": value,
        "effective": value,
        "reason": reason,
        "input_refs": refs,
        "value": number,
        "hits": hits,
        "selected_port": None,
    }


def assert_fixture_result(result, raw, seq):
    complete = seq == 2
    samples = raw["groups"][0]["samples"]
    refs = pairs(samples)
    roster_refs = [ref for pair in refs.values() for ref in pair]
    sorted_refs = [ref for ident in sorted(refs) for ref in refs[ident]]
    state = result["state"]
    assert (
        state["run_id"],
        state["evaluation_seq"],
        state["evaluation_at"],
        state["reset_epoch"],
    ) == (RUN_ID, seq, raw["evaluation_at"], 0)
    assert result["source_quality_ok"] is complete
    assert result["refresh_requests"] == result["new_intents"] == []
    assert not any(
        state.get(key)
        for key in (
            "stopped",
            "stop_reason",
            "pending",
            "emitted",
            "refresh_attempted",
            "action_activations",
        )
    )
    assert state["watermarks"] == {
        canonical_sha256(["group", GROUP.group_id, 1, s["instrument_id"]]): [
            s["source_event_at"],
            s["observation_id"],
        ]
        for s in samples
    }
    combined = "TRUE" if complete else "UNKNOWN"
    assert result["nodes"] == {
        "members": node_result("TRUE", "member_condition", roster_refs, hits=2),
        "weighted": (
            node_result("TRUE", "evaluated", sorted_refs, number="3")
            if complete
            else node_result("UNKNOWN", "invalid_input", [])
        ),
        "both": node_result(combined, "logic", roster_refs),
        "out": node_result(combined, "condition_result", roster_refs),
    }
    memory = state["memory"]["members"]["members"]
    assert memory.keys() == {member.instrument_id for member in GROUP.members}
    for i, (member, number) in enumerate(zip(GROUP.members, ("4", "3", "0"), strict=True)):
        seen = memory[member.instrument_id]
        if i == 2 and not complete:
            assert (
                seen["last_raw"],
                seen["last_value"],
                seen["last_ref"],
                seen["baseline_refs"],
            ) == (
                "UNKNOWN",
                None,
                None,
                [],
            )
        else:
            proof = refs[member.instrument_id]
            assert (
                seen["last_raw"],
                seen["last_value"],
                seen["last_ref"],
                seen["baseline_refs"],
            ) == (
                "TRUE" if i < 2 else "FALSE",
                number,
                canonical_sha256(proof),
                proof[1:],
            )


@pytest.mark.integration
def test_ordinary_partial_group_quorum_does_not_satisfy_full_weighted_rule(sequence_owner):
    owner, app, dry = sequence_owner
    group_def = GROUP.model_dump(mode="json")
    group_record = {"data": group_def, "checksum": GROUP.checksum()}
    group_path = ROOT + "/groups/" + GROUP.group_id
    saved = owner.put(group_path, json={"expected_version": 0, "definition": group_def})
    assert (saved.status_code, saved.json()) == (200, group_record)
    pinned = owner.get(group_path, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, group_record)
    graph = definition()
    graph_def = graph.model_dump(mode="json")
    record = {"data": graph_def, "approval_hash": graph.approval_hash()}
    saved = owner.put(
        ROOT + "/workflows/" + graph.workflow_id,
        json={"expected_version": 0, "definition": graph_def},
    )
    assert (saved.status_code, saved.json()) == (200, record)
    started = owner.post(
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

    first, second = fixture_events()
    f1, f2 = first.groups[0], second.groups[0]
    assert (
        f1.samples == f2.samples[:2]
    )  # full frame changes only membership/availability at the next cut
    assert first.evaluation_at < f2.samples[2].available_at <= second.evaluation_at
    assert f1.policy.checksum() == f2.policy.checksum() == POLICY.checksum()
    assert all(
        in_regular_session(t, XNYS_VERSION) for t in (REFERENCE, FIRST, second.evaluation_at)
    )
    assert all(
        0 <= (second.evaluation_at - s.source_event_at).total_seconds() < POLICY.max_age_seconds
        for s in f2.samples
    )
    assert {s.source_event_at for s in f2.samples} == {FIRST}

    run_path = ROOT + "/dry-runs/" + RUN_ID
    payload = {"graph": graph_def, "groups": [group_def], "children": []}
    digest = canonical_sha256(payload)
    observations = [
        sorted(current_and_basis_refs(RUN_ID, f.model_dump(mode="json")["samples"]))
        for f in (f1, f2)
    ]
    assert len(observations[0]) == 4 and len(observations[1]) == 6
    assert set(observations[0]) < set(observations[1])
    assert {row[1] for row in set(observations[1]) - set(observations[0])} == {
        "s232-current-3",
        "s232-basis-3",
    }
    ledger = sequence_ledger(app, dry)
    extra = group_and_clock_ledgers(app, dry)
    reads, data, results, evaluations = [], [], [], []
    for seq, event in enumerate((first, second), 1):
        raw = event.model_dump(mode="json")
        [group_frame] = raw["groups"]
        preview = owner.post(
            group_path + "/aggregate",
            json={k: v for k, v in group_frame.items() if k != "group_id"},
        )
        assert preview.status_code == 200 and preview.headers["cache-control"] == "no-store"
        assert_preview(preview.json(), group_frame, seq + 1)
        assert sequence_ledger(app, dry) == ledger and group_and_clock_ledgers(app, dry) == extra

        accepted = owner.post(run_path + "/evaluate", json=raw)
        assert accepted.status_code == 200, accepted.json()
        result = accepted.json()
        assert_fixture_result(result, raw, seq)
        detail = owner.get(run_path + "/detail")
        assert detail.status_code == 200 and detail.headers["cache-control"] == "no-store"
        view = detail.json()
        assert (view["definition"], view["state"], view["latest"]) == (
            record,
            result["state"],
            result,
        )
        assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
        data.append(raw)
        results.append(result)
        reads.append(view)
        evaluations.append((RUN_ID, event.event_id, seq, canonical_sha256(raw), raw, result))
        ledger = sequence_ledger(app, dry)
        assert ledger == (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, record["approval_hash"], graph_def)],
            [(RUN_ID, OWNER, graph.workflow_id, 1, "imported", payload, digest)],
            [(RUN_ID, OWNER, graph.workflow_id, 1, digest, payload, result["state"], seq, False)],
            evaluations,
            observations[seq - 1],
            (0, 0, 0, 0, 0),
        )
        current = group_and_clock_ledgers(app, dry)
        heads, versions, pins, app_fx, commits, mode_fx = current
        assert heads == [(GROUP.group_id, OWNER, 1, None)]
        assert versions == [(GROUP.group_id, 1, GROUP.checksum(), group_def)]
        assert pins == [(graph.workflow_id, 1, GROUP.group_id, 1)]
        assert app_fx == (0, 0) and mode_fx == (0, 0, 0)
        assert len(commits) == seq and commits[:-1] == extra[4]
        assert (commits[-1][:3], commits[-1][3] is not None) == (
            (RUN_ID, event.event_id, seq),
            True,
        )
        extra = current

    prior_members, current_members = (r["state"]["memory"]["members"]["members"] for r in results)
    assert all(
        prior_members[m.instrument_id] == current_members[m.instrument_id]
        for m in GROUP.members[:2]
    )
    history = owner.get(run_path + "/evaluations")
    assert (history.status_code, history.json()) == (200, {"data": results, "next_cursor": None})
    for raw, result in zip(data, results, strict=True):
        retry = owner.post(run_path + "/evaluate", json=raw)
        assert (retry.status_code, retry.json()) == (200, result)
    [old_frame] = data[0]["groups"]
    old_samples = old_frame["samples"]
    different = {
        **data[0],
        "groups": [{**old_frame, "samples": [{**old_samples[0], "price": "105"}, old_samples[1]]}],
    }
    refused = owner.post(run_path + "/evaluate", json=different)
    assert refused.status_code == 409
    assert refused.json()["error"]["message"] == "event idempotency payload mismatch"
    assert owner.get(run_path + "/detail").json() == reads[-1]
    assert owner.get(run_path + "/evaluations").json() == history.json()
    assert sequence_ledger(app, dry) == ledger and group_and_clock_ledgers(app, dry) == extra

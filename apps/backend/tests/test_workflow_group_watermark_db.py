"""An ordinary Group frame with one regressing sample advances neither watermark."""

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
A = "fixture:S265-A:equity"
B = "fixture:S265-B:equity"
RUN = "s265-ordinary"
GROUP = StockGroup.model_validate(
    {
        "group_id": "s265-watermarks",
        "version": 1,
        "name": "S265 synthetic temporal admission",
        "members": [{"instrument_id": ident, "exchange": "XNYS"} for ident in (B, A)],
    }
)
POLICY = GroupPolicy(
    as_of=T,
    reference_at=BASIS,
    session_id="2026-11-27",
    max_age_seconds=20,
    max_skew_seconds=5,
    min_count=2,
    partial=False,
)


def definition():
    return Graph.model_validate(
        {
            "workflow_id": "s265-atomic-frame",
            "workflow_version": 1,
            "name": "S265 ordinary Group watermark admission",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "mean",
                    "group_condition",
                    group_id=GROUP.group_id,
                    group_version=1,
                    group_checksum=GROUP.checksum(),
                    policy_checksum=POLICY.checksum(),
                    metric="GROUP_AVG_RETURN",
                    operator="GTE",
                    threshold="3",
                    trigger="level",
                    freshness_seconds=20,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("mean", "out")],
        }
    )


def sample(letter, ordinal, stamp, available, price):
    return PriceSample(
        instrument_id=A if letter == "A" else B,
        observation_id=f"s265-current-{letter}-{ordinal}",
        baseline_id=f"s265-basis-{letter}",
        price=price,
        baseline="100",
        source_event_at=stamp,
        available_at=available,
        baseline_at=BASIS,
        baseline_available_at=BASIS,
        session_id=POLICY.session_id,
        adjustment=POLICY.adjustment,
        quality="fixture",
    )


@pytest.mark.integration
def test_ordinary_group_rejected_frame_does_not_advance_other_watermark(sequence_owner):
    owner, app, mode = sequence_owner
    group_data = GROUP.model_dump(mode="json")
    group_record = {"data": group_data, "checksum": GROUP.checksum()}
    group_path = ROOT + "/groups/" + GROUP.group_id
    saved_group = owner.put(group_path, json={"expected_version": 0, "definition": group_data})
    assert (saved_group.status_code, saved_group.json()) == (200, group_record)

    graph = definition()
    graph_data = graph.model_dump(mode="json")
    approval = graph.approval_hash()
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

    second = T + timedelta(seconds=2)
    third = T + timedelta(seconds=3)
    a1, b1 = (sample(letter, 1, T, T, "101") for letter in ("A", "B"))
    a2 = sample("A", 2, second, second, "103")
    b2 = sample("B", 2, T - timedelta(milliseconds=250), T + timedelta(seconds=1), "103")
    a3, b3 = (
        sample(
            letter,
            3,
            T + timedelta(milliseconds=1500),
            T + timedelta(milliseconds=2500),
            "103",
        )
        for letter in ("A", "B")
    )
    assert a1.source_event_at < a3.source_event_at < a2.source_event_at
    assert b2.source_event_at < b1.source_event_at < b3.source_event_at
    assert T < b2.available_at < second < a3.available_at < third
    steps = (
        (T, (b1, a1), "1", Truth.FALSE),
        # Try the new A first; only later in this wire tuple does B regress.
        (second, (a2, b2), None, Truth.UNKNOWN),
        (third, (b3, a3), "3", Truth.TRUE),
    )
    rows, results, commits = [], [], []
    audit = set()
    marks = {}
    for seq, (cut, inputs, mean, truth) in enumerate(steps, 1):
        assert in_regular_session(cut, XNYS_VERSION)
        for source in inputs:
            assert in_regular_session(source.source_event_at, XNYS_VERSION)
            assert source.baseline_at < source.source_event_at <= source.available_at <= cut
            assert (cut - source.source_event_at).total_seconds() < POLICY.max_age_seconds
        skew = abs((inputs[0].source_event_at - inputs[1].source_event_at).total_seconds())
        assert skew == (0, 2.25, 0)[seq - 1] and skew < POLICY.max_skew_seconds
        event = Evaluation(
            event_id=f"s265-e{seq}",
            evaluation_at=cut,
            groups=(
                GroupFrame(
                    group_id=GROUP.group_id,
                    version=1,
                    policy=POLICY.model_copy(update={"as_of": cut}),
                    samples=inputs,
                ),
            ),
        )
        raw = event.model_dump(mode="json")
        [frame] = raw["groups"]
        samples = frame["samples"]
        assert [s["observation_id"] for s in samples] == [s.observation_id for s in inputs]
        paired = {s["instrument_id"]: [s["observation_id"], s["baseline_id"]] for s in samples}
        ordered = tuple(ref for ident in (A, B) for ref in paired[ident])
        eligible = seq != 2
        if not eligible:
            before_preview = sequence_ledger(app, mode), group_and_clock_ledgers(app, mode)
            preview = owner.post(
                group_path + "/aggregate", json={k: v for k, v in frame.items() if k != "group_id"}
            )
            assert (preview.status_code, preview.headers["cache-control"]) == (200, "no-store")
            view = preview.json()
            assert (
                view["group_id"],
                view["version"],
                view["group_checksum"],
                view["policy_checksum"],
                view["policy"],
            ) == (GROUP.group_id, 1, group_record["checksum"], POLICY.checksum(), frame["policy"])
            assert (
                view["quality"],
                view["reason"],
                view["valid_count"],
                view["total_count"],
                view["coverage"],
                view["weight_coverage"],
                view["excluded"],
            ) == ("fixture", None, 2, 2, "100", "100", {})
            assert view["metrics"]["GROUP_AVG_RETURN"] == "3"
            assert view["returns"] == {A: "3", B: "3"} and view["input_refs"] == paired
            assert view["source_times"] == {
                s["instrument_id"]: s["source_event_at"] for s in samples
            }
            assert (
                sequence_ledger(app, mode),
                group_and_clock_ledgers(app, mode),
            ) == before_preview

        reply = owner.post(path + "/evaluate", json=raw)
        assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
        result = reply.json()
        state = result["state"]
        assert (
            state["run_id"],
            state["evaluation_seq"],
            state["evaluation_at"],
            state["reset_epoch"],
            state["stopped"],
        ) == (RUN, seq, raw["evaluation_at"], 0, False)
        assert not any(
            state.get(key)
            for key in ("children", "pending", "emitted", "refresh_attempted", "action_activations")
        )
        assert result["new_intents"] == result["refresh_requests"] == []
        assert result["source_quality_ok"] is eligible
        refs = ordered if eligible else ()
        assert result["nodes"] == {
            "mean": NodeResult(
                raw=truth,
                effective=truth,
                reason="evaluated" if eligible else "invalid_input",
                input_refs=refs,
                value=mean,
            ).model_dump(mode="json"),
            "out": NodeResult(
                raw=truth,
                effective=truth,
                reason="condition_result",
                input_refs=refs,
            ).model_dump(mode="json"),
        }
        assert state["memory"] == {
            "mean": Memory(
                baseline_refs=ordered[1::2] if eligible else (),
                last_ref=canonical_sha256(refs) if eligible else None,
                last_raw=truth,
                last_value=mean,
                baseline=mean,
                extreme=mean,
            ).model_dump(mode="json")
        }
        if eligible:
            marks = {
                canonical_sha256(["group", GROUP.group_id, 1, s["instrument_id"]]): [
                    s["source_event_at"],
                    s["observation_id"],
                ]
                for s in samples
            }
        assert state["watermarks"] == marks

        # Evaluation and raw audit do commit even when the Group frame is not admitted.
        results.append(result)
        rows.append((RUN, event.event_id, seq, canonical_sha256(raw), raw, result))
        audit.update(current_and_basis_refs(RUN, samples))
        assert len(audit) == 2 + 2 * seq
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
        pinned = owner.get(target, params={"version": 1})
        assert (pinned.status_code, pinned.json()) == (200, expected)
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
    assert sequence_ledger(app, mode) == durable and group_and_clock_ledgers(app, mode) == aux

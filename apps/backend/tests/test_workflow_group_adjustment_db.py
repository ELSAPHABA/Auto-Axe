"""Ordinary relative Group average requires matching adjustment metadata."""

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

CUT = datetime(2026, 11, 27, 15, tzinfo=UTC)
BASIS = CUT - timedelta(minutes=1)
RUN = "s261-relative"
METRIC = "GROUP_AVG_RETURN"
SIDES = ("left", "right")
MEANS = {"left": "3", "right": "1"}
GROUPS = {
    side: StockGroup.model_validate(
        {
            "group_id": f"s261-{side}",
            "version": 1,
            "name": f"S261 synthetic {side}",
            "members": [
                {"instrument_id": f"fixture:S261-{side}-{i}:equity", "exchange": "XNYS"}
                for i in (2, 1)
            ],
        }
    )
    for side in SIDES
}


def fixture_event(split_benchmark):
    frames = []
    for side, group in GROUPS.items():
        stamp = CUT - timedelta(seconds=1)
        assert all(in_regular_session(t, XNYS_VERSION) for t in (BASIS, stamp, CUT))
        policy = GroupPolicy(
            as_of=CUT,
            reference_at=BASIS,
            session_id="2026-11-27",
            adjustment="split_adjusted" if side == "right" and split_benchmark else "unadjusted",
            max_age_seconds=20,
            max_skew_seconds=2,
            min_count=2,
            partial=False,
        )
        samples = tuple(
            PriceSample(
                instrument_id=member.instrument_id,
                observation_id=f"s261-current-{side}-{i}",
                baseline_id=f"s261-basis-{side}-{i}",
                price=str(100 + int(MEANS[side])),
                baseline="100",
                source_event_at=stamp,
                available_at=stamp + timedelta(milliseconds=500),
                baseline_at=BASIS,
                baseline_available_at=BASIS + timedelta(milliseconds=200),
                session_id=policy.session_id,
                adjustment=policy.adjustment,
                quality="fixture",
            )
            for i, member in enumerate(group.members, 1)
        )
        frames.append(
            GroupFrame(group_id=group.group_id, version=1, policy=policy, samples=samples)
        )
    return Evaluation(event_id="s261-comparison", evaluation_at=CUT, groups=tuple(frames))


def definition(pins):
    return Graph.model_validate(
        {
            "workflow_id": "s261-adjustment-comparison",
            "workflow_version": 1,
            "name": "S261 pinned adjustment comparability",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *(
                    node(
                        side,
                        "group_condition",
                        **pins[side],
                        metric=METRIC,
                        threshold=MEANS[side],
                        freshness_seconds=20,
                    )
                    for side in SIDES
                ),
                node(
                    "relative",
                    "group_comparison",
                    **pins["left"],
                    benchmark=pins["right"],
                    metric=METRIC,
                    operator="GTE",
                    threshold="2",
                    freshness_seconds=20,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("relative", "out")],
        }
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "split_benchmark",
    [pytest.param(False, id="both-unadjusted"), pytest.param(True, id="benchmark-split-tag-only")],
)
def test_ordinary_relative_average_requires_matching_adjustment(sequence_owner, split_benchmark):
    owner, app, dry = sequence_owner
    groups, records = {}, {}
    for side, group in GROUPS.items():
        data = group.model_dump(mode="json")
        groups[side] = data
        url = ROOT + "/groups/" + group.group_id
        record = {"data": data, "checksum": group.checksum()}
        response = owner.put(url, json={"expected_version": 0, "definition": data})
        assert (response.status_code, response.json()) == (200, record)
        records[url] = record

    event = fixture_event(split_benchmark)
    raw = event.model_dump(mode="json")
    control = fixture_event(False).model_dump(mode="json")
    lhs_control, rhs_control = control["groups"]
    if split_benchmark:
        assert raw == {
            **control,
            "groups": [
                lhs_control,
                {
                    **rhs_control,
                    "policy": {**rhs_control["policy"], "adjustment": "split_adjusted"},
                    "samples": [
                        {**s, "adjustment": "split_adjusted"} for s in rhs_control["samples"]
                    ],
                },
            ],
        }
    else:
        assert raw == control

    pins = {
        side: {
            "group_id": group.group_id,
            "group_version": 1,
            "group_checksum": group.checksum(),
            "policy_checksum": frame.policy.checksum(),
        }
        for (side, group), frame in zip(GROUPS.items(), event.groups, strict=True)
    }
    matched = not split_benchmark
    assert (pins["left"]["policy_checksum"] == pins["right"]["policy_checksum"]) is matched
    graph = definition(pins)
    graph_data = graph.model_dump(mode="json")
    graph_record = {"data": graph_data, "approval_hash": graph.approval_hash()}
    address = ROOT + "/workflows/" + graph.workflow_id
    saved = owner.put(address, json={"expected_version": 0, "definition": graph_data})
    assert (saved.status_code, saved.json()) == (200, graph_record)
    records[address] = graph_record
    pin = {"graph": graph_data, "children": [], "groups": list(groups.values())}
    pin_hash = canonical_sha256(pin)
    path = ROOT + "/dry-runs/" + RUN
    start = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": graph_record["approval_hash"],
        },
    )
    assert (start.status_code, start.json()) == (200, RunState(run_id=RUN).model_dump(mode="json"))

    before = sequence_ledger(app, dry), group_and_clock_ledgers(app, dry)
    standalone, expected_raw = {}, []
    for side, frame, control_frame in zip(SIDES, raw["groups"], control["groups"], strict=True):
        group = GROUPS[side]
        request = {key: value for key, value in frame.items() if key != "group_id"}
        preview = owner.post(ROOT + "/groups/" + group.group_id + "/aggregate", json=request)
        assert (preview.status_code, preview.headers["cache-control"]) == (200, "no-store")
        view = preview.json()
        assert (
            view["group_id"],
            view["version"],
            view["group_checksum"],
            view["policy_checksum"],
            view["policy"],
        ) == (group.group_id, 1, group.checksum(), pins[side]["policy_checksum"], frame["policy"])
        assert (
            view["quality"],
            view["reason"],
            view["valid_count"],
            view["total_count"],
            view["coverage"],
            view["weight_coverage"],
            view["excluded"],
        ) == ("fixture", None, 2, 2, "100", "100", {})
        paired = {
            s["instrument_id"]: [s["observation_id"], s["baseline_id"]] for s in frame["samples"]
        }
        assert view["input_refs"] == paired
        assert view["source_times"] == {
            s["instrument_id"]: s["source_event_at"] for s in frame["samples"]
        }
        assert view["returns"] == dict.fromkeys(paired, MEANS[side])
        assert view["metrics"][METRIC] == MEANS[side]
        standalone[side] = [ref for ident in sorted(paired) for ref in paired[ident]]
        originals = sorted(current_and_basis_refs(RUN, frame["samples"]))
        control_refs = sorted(current_and_basis_refs(RUN, control_frame["samples"]))
        for actual, expected in zip(originals, control_refs, strict=True):
            assert actual[:2] == expected[:2]
            assert (actual[2] != expected[2]) is (split_benchmark and side == "right")
        expected_raw.extend(originals)
    assert (sequence_ledger(app, dry), group_and_clock_ledgers(app, dry)) == before

    accepted = owner.post(path + "/evaluate", json=raw)
    assert (accepted.status_code, accepted.headers["cache-control"]) == (200, "no-store")
    result = accepted.json()
    state = result["state"]
    assert (
        state["run_id"],
        state["evaluation_seq"],
        state["evaluation_at"],
        state["reset_epoch"],
    ) == (RUN, 1, raw["evaluation_at"], 0)
    assert not state["stopped"] and not any(
        state.get(k)
        for k in ("children", "pending", "emitted", "refresh_attempted", "action_activations")
    )
    assert result["new_intents"] == result["refresh_requests"] == []
    assert result["source_quality_ok"] is matched
    assert state["watermarks"] == {
        canonical_sha256(["group", frame["group_id"], 1, s["instrument_id"]]): [
            s["source_event_at"],
            s["observation_id"],
        ]
        for frame in raw["groups"]
        for s in frame["samples"]
    }
    for side, proof in standalone.items():
        item = result["nodes"][side]
        assert (
            item["raw"],
            item["effective"],
            item["reason"],
            item["value"],
            item["input_refs"],
        ) == ("TRUE", "TRUE", "evaluated", MEANS[side], proof)
    truth = "TRUE" if matched else "UNKNOWN"
    number = "2" if matched else None
    compare_proof = standalone["left"] + standalone["right"] if matched else []
    relative, out = (result["nodes"][k] for k in ("relative", "out"))
    assert (
        relative["raw"],
        relative["effective"],
        relative["reason"],
        relative["value"],
        relative["input_refs"],
    ) == (truth, truth, "evaluated" if matched else "invalid_input", number, compare_proof)
    assert (out["raw"], out["effective"], out["reason"], out["input_refs"]) == (
        truth,
        truth,
        "condition_result",
        compare_proof,
    )
    memory = state["memory"]["relative"]
    assert (
        memory["baseline_refs"],
        memory["last_raw"],
        memory["last_value"],
        memory["last_ref"],
    ) == (compare_proof[1::2], truth, number, canonical_sha256(compare_proof) if matched else None)
    assert len(expected_raw) == 8
    durable = sequence_ledger(app, dry)
    expected_row = (RUN, raw["event_id"], 1, canonical_sha256(raw), raw, result)
    assert durable == (
        [(graph.workflow_id, OWNER, 1)],
        [(graph.workflow_id, 1, graph_record["approval_hash"], graph_data)],
        [(RUN, OWNER, graph.workflow_id, 1, "imported", pin, pin_hash)],
        [(RUN, OWNER, graph.workflow_id, 1, pin_hash, pin, state, 1, False)],
        [expected_row],
        sorted(expected_raw),
        (0, 0, 0, 0, 0),
    )
    extra = group_and_clock_ledgers(app, dry)
    heads, versions, references, app_fx, commits, mode_fx = extra
    assert set(heads) == {(group.group_id, OWNER, 1, None) for group in GROUPS.values()}
    assert {(r[0], r[1]): (r[2], r[3]) for r in versions} == {
        (group.group_id, 1): (group.checksum(), groups[side]) for side, group in GROUPS.items()
    }
    assert set(references) == {
        (graph.workflow_id, 1, group.group_id, 1) for group in GROUPS.values()
    }
    assert app_fx == (0, 0) and mode_fx == (0, 0, 0)
    [committed] = commits
    assert committed[:3] == expected_row[:3] and committed[3] is not None

    for url, record in records.items():
        pinned = owner.get(url, params={"version": 1})
        assert (pinned.status_code, pinned.json()) == (200, record)
    detail = owner.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (graph_record, state, result)
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    history = owner.get(path + "/evaluations")
    assert (history.status_code, history.headers["cache-control"], history.json()) == (
        200,
        "no-store",
        {"data": [result], "next_cursor": None},
    )
    replay = owner.post(path + "/evaluate", json=raw)
    assert (replay.status_code, replay.headers["cache-control"], replay.json()) == (
        200,
        "no-store",
        result,
    )
    assert owner.get(path + "/detail").content == detail.content
    assert owner.get(path + "/evaluations").content == history.content
    assert sequence_ledger(app, dry) == durable and group_and_clock_ledgers(app, dry) == extra

"""Exact shared Group originals can support opposite ordinary relative metric truths."""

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
from autoaxe.domain.workflow_core import Evaluation, Graph, GroupFrame, NodeResult, RunState, Truth

CUT = datetime(2026, 11, 27, 15, tzinfo=UTC)
BASIS = CUT - timedelta(seconds=2)
STAMP = CUT - timedelta(seconds=1)
RUN = "s268-ordinary"
SIDES = ("left", "right")
MEAN, WEIGHTED = "GROUP_AVG_RETURN", "GROUP_WEIGHTED_RETURN"
PRICES = {"left": {"A": "105", "B": "98"}, "right": {"A": "102", "B": "100"}}
RETURNS = {"left": {"A": "5", "B": "-2"}, "right": {"A": "2", "B": "0"}}
STANDALONE = {"left": {MEAN: "1.5", WEIGHTED: "-0.25"}, "right": {MEAN: "1", WEIGHTED: "0.5"}}
POLICY = GroupPolicy(
    as_of=CUT,
    reference_at=BASIS,
    session_id="2026-11-27",
    max_age_seconds=20,
    max_skew_seconds=5,
    min_count=2,
    min_coverage="100",
    min_weight_coverage="100",
    partial=False,
)


def instrument(side, letter):
    return f"fixture:S268-{side}-{letter}:equity"


def fixture_group(side):
    return StockGroup.model_validate(
        {
            "group_id": f"s268-{side}",
            "version": 1,
            "name": f"S268 complete fixed-weight {side}",
            "weighting_method": "fixed",
            "members": [
                {"instrument_id": instrument(side, letter), "exchange": "XNYS", "weight": weight}
                for letter, weight in (("B", "3"), ("A", "1"))
            ],
        }
    )


def frame(side, group):
    return GroupFrame(
        group_id=group.group_id,
        version=1,
        policy=POLICY,
        samples=tuple(
            PriceSample(
                instrument_id=instrument(side, letter),
                observation_id=f"s268-{side}-current-{letter}",
                baseline_id=f"s268-{side}-basis-{letter}",
                price=PRICES[side][letter],
                baseline="100",
                source_event_at=STAMP,
                available_at=CUT - timedelta(milliseconds=500),
                baseline_at=BASIS,
                baseline_available_at=BASIS + timedelta(milliseconds=250),
                session_id=POLICY.session_id,
                adjustment=POLICY.adjustment,
                quality="fixture",
            )
            for letter in ("B", "A")
        ),
    )


def definition(pins):
    return Graph.model_validate(
        {
            "workflow_id": "s268-relative-weighted",
            "workflow_version": 1,
            "name": "S268 arithmetic and weighted relative conditions",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *(
                    node(
                        label,
                        "group_comparison",
                        **pins["left"],
                        benchmark=pins["right"],
                        metric=metric,
                        operator="GTE",
                        threshold=threshold,
                        trigger="level",
                        freshness_seconds=20,
                    )
                    for label, metric, threshold in (
                        ("mean", MEAN, "0.5"),
                        ("weighted", WEIGHTED, "0"),
                    )
                ),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("weighted", "both"), edge("mean", "both"), edge("both", "out")],
        }
    )


@pytest.mark.integration
def test_ordinary_relative_weighted_and_arithmetic_metrics_share_exact_proof(sequence_owner):
    owner, app, mode = sequence_owner
    groups = {side: fixture_group(side) for side in SIDES}
    group_data = {side: groups[side].model_dump(mode="json") for side in SIDES}
    pins, records = {}, {}
    for side, group in groups.items():
        address = ROOT + "/groups/" + group.group_id
        record = {"data": group_data[side], "checksum": group.checksum()}
        saved = owner.put(address, json={"expected_version": 0, "definition": group_data[side]})
        assert (saved.status_code, saved.json()) == (200, record)
        records[address] = record
        pins[side] = {
            "group_id": group.group_id,
            "group_version": 1,
            "group_checksum": group.checksum(),
            "policy_checksum": POLICY.checksum(),
        }

    graph = definition(pins)
    graph_data = graph.model_dump(mode="json")
    approval = graph.approval_hash()
    record = {"data": graph_data, "approval_hash": approval}
    workflow_path = ROOT + "/workflows/" + graph.workflow_id
    saved = owner.put(workflow_path, json={"expected_version": 0, "definition": graph_data})
    assert (saved.status_code, saved.json()) == (200, record)
    records[workflow_path] = record
    pin = {"graph": graph_data, "children": [], "groups": [group_data[side] for side in SIDES]}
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

    # Request order is benchmark first, then primary; group members are heavy first.
    order = ("right", "left")
    event = Evaluation(
        event_id="s268-e1",
        evaluation_at=CUT,
        groups=tuple(frame(side, groups[side]) for side in order),
    )
    for group_frame in event.groups:
        for sample in group_frame.samples:
            assert all(in_regular_session(t, XNYS_VERSION) for t in (BASIS, STAMP, CUT))
            assert sample.baseline_at < sample.baseline_available_at < sample.source_event_at
            assert sample.source_event_at == STAMP < sample.available_at < CUT
    raw = event.model_dump(mode="json")
    assert [f["group_id"] for f in raw["groups"]] == [groups[side].group_id for side in order]
    before = sequence_ledger(app, mode), group_and_clock_ledgers(app, mode)
    references, audit = {}, []
    for side, packed in zip(order, raw["groups"], strict=True):
        group = groups[side]
        response = owner.post(
            ROOT + "/groups/" + group.group_id + "/aggregate",
            json={k: v for k, v in packed.items() if k != "group_id"},
        )
        assert (response.status_code, response.headers["cache-control"]) == (200, "no-store")
        view = response.json()
        assert (
            view["group_id"],
            view["version"],
            view["group_checksum"],
            view["policy_checksum"],
            view["policy"],
        ) == (group.group_id, 1, group.checksum(), POLICY.checksum(), packed["policy"])
        assert (
            view["quality"],
            view["reason"],
            view["valid_count"],
            view["total_count"],
            view["coverage"],
            view["weight_coverage"],
            view["excluded"],
        ) == ("fixture", None, 2, 2, "100", "100", {})
        samples = packed["samples"]
        assert [s["instrument_id"] for s in samples] == [instrument(side, x) for x in ("B", "A")]
        paired = {s["instrument_id"]: [s["observation_id"], s["baseline_id"]] for s in samples}
        assert view["input_refs"] == paired
        assert view["returns"] == {
            instrument(side, letter): value for letter, value in RETURNS[side].items()
        }
        assert view["source_times"] == {s["instrument_id"]: s["source_event_at"] for s in samples}
        assert {metric: view["metrics"][metric] for metric in (MEAN, WEIGHTED)} == STANDALONE[side]
        references[side] = tuple(
            r for letter in ("A", "B") for r in paired[instrument(side, letter)]
        )
        audit.extend(current_and_basis_refs(RUN, samples))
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
    ) == (RUN, 1, raw["evaluation_at"], 0, False)
    assert not any(
        state.get(k)
        for k in ("children", "pending", "emitted", "refresh_attempted", "action_activations")
    )
    assert result["source_quality_ok"] is True
    assert result["new_intents"] == result["refresh_requests"] == []
    refs = references["left"] + references["right"]
    assert len(set(refs)) == len(refs) == len(audit) == 8
    assert {ref for _, ref, _ in audit} == set(refs)
    predictions = {
        "mean": (Truth.TRUE, "evaluated", "0.5"),
        "weighted": (Truth.FALSE, "evaluated", "-0.75"),
        "both": (Truth.FALSE, "logic", None),
        "out": (Truth.FALSE, "condition_result", None),
    }
    assert result["nodes"] == {
        key: NodeResult(
            raw=truth, effective=truth, reason=reason, value=value, input_refs=refs
        ).model_dump(mode="json")
        for key, (truth, reason, value) in predictions.items()
    }
    assert set(state["memory"]) == {"mean", "weighted"}
    for label, value, truth in (("mean", "0.5", "TRUE"), ("weighted", "-0.75", "FALSE")):
        memory = state["memory"][label]
        assert (
            memory["last_ref"],
            memory["baseline_refs"],
            memory["last_value"],
            memory["baseline"],
            memory["last_raw"],
        ) == (canonical_sha256(refs), list(refs[1::2]), value, value, truth)
    assert state["watermarks"] == {
        canonical_sha256(["group", packed["group_id"], 1, sample["instrument_id"]]): [
            sample["source_event_at"],
            sample["observation_id"],
        ]
        for packed in raw["groups"]
        for sample in packed["samples"]
    }

    entry = (RUN, event.event_id, 1, canonical_sha256(raw), raw, result)
    durable = sequence_ledger(app, mode)
    assert durable == (
        [(graph.workflow_id, OWNER, 1)],
        [(graph.workflow_id, 1, approval, graph_data)],
        [(RUN, OWNER, graph.workflow_id, 1, "imported", pin, digest)],
        [(RUN, OWNER, graph.workflow_id, 1, digest, pin, state, 1, False)],
        [entry],
        sorted(audit),
        (0, 0, 0, 0, 0),
    )
    aux = group_and_clock_ledgers(app, mode)
    heads, versions, links, app_effects, commits, mode_effects = aux
    assert set(heads) == {(group.group_id, OWNER, 1, None) for group in groups.values()}
    assert {(r[0], r[1]): (r[2], r[3]) for r in versions} == {
        (group.group_id, 1): (group.checksum(), group_data[side]) for side, group in groups.items()
    }
    assert set(links) == {(graph.workflow_id, 1, group.group_id, 1) for group in groups.values()}
    assert app_effects == (0, 0) and mode_effects == (0, 0, 0)
    [commit] = commits
    assert commit[:3] == entry[:3] and commit[3] is not None

    for address, expected in records.items():
        pinned = owner.get(address, params={"version": 1})
        assert (pinned.status_code, pinned.json()) == (200, expected)
    detail = owner.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (record, state, result)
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
    assert sequence_ledger(app, mode) == durable and group_and_clock_ledgers(app, mode) == aux

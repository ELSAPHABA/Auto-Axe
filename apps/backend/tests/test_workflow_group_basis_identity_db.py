"""Changing only a Group basis ID cannot prove an ordinary return crossing."""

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
RUN = "s256-basis-identity"
TTL = 20
GROUP = StockGroup.model_validate(
    {
        "group_id": "s256-complete-group",
        "version": 1,
        "name": "S256 synthetic basis identity",
        "members": [
            {"instrument_id": f"fixture:S256-{letter}:equity", "exchange": "XNYS"}
            for letter in ("B", "A")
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


def definition():
    return Graph.model_validate(
        {
            "workflow_id": "s256-group-basis-cross",
            "workflow_version": 1,
            "name": "S256 same numbers, distinct basis identifier",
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
                    threshold="2",
                    trigger="cross_up",
                    freshness_seconds=TTL,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("mean", "out")],
        }
    )


def fixture_event(seq, value, swap_basis):
    stamp = T + timedelta(seconds=seq - 1)
    cut = stamp + timedelta(milliseconds=250)
    assert all(in_regular_session(t, XNYS_VERSION) for t in (BASIS, stamp, cut))
    samples = tuple(
        PriceSample(
            instrument_id=m.instrument_id,
            observation_id=f"s256-current-{letter}-{seq}",
            baseline_id=f"s256-basis-{letter}",
            price=str(100 + int(value)),
            baseline="100",
            source_event_at=stamp,
            available_at=stamp + timedelta(milliseconds=100),
            baseline_at=BASIS,
            baseline_available_at=BASIS + timedelta(milliseconds=100),
            session_id=POLICY.session_id,
            adjustment=POLICY.adjustment,
            quality="fixture",
        )
        for m, letter in zip(GROUP.members, ("B", "A"), strict=True)
    )
    if swap_basis and seq >= 2:
        # All fields including the basis amount and timestamps remain identical.
        b, a = samples
        samples = (b.model_copy(update={"baseline_id": "s256-basis-B-distinct"}), a)
    return Evaluation(
        event_id=f"s256-e{seq}",
        evaluation_at=cut,
        groups=(
            GroupFrame(
                group_id=GROUP.group_id,
                version=1,
                policy=POLICY.model_copy(update={"as_of": cut}),
                samples=samples,
            ),
        ),
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "swap_basis",
    [pytest.param(False, id="unchanged-bases"), pytest.param(True, id="new-basis-id-only")],
)
def test_ordinary_group_cross_requires_same_basis_identity(sequence_owner, swap_basis):
    owner, app, dry = sequence_owner
    group_data = GROUP.model_dump(mode="json")
    group_record = {"data": group_data, "checksum": GROUP.checksum()}
    url = ROOT + "/groups/" + GROUP.group_id
    group_save = owner.put(url, json={"expected_version": 0, "definition": group_data})
    assert (group_save.status_code, group_save.json()) == (200, group_record)

    graph = definition()
    graph_data = graph.model_dump(mode="json")
    record = {"data": graph_data, "approval_hash": graph.approval_hash()}
    workflow_url = ROOT + "/workflows/" + graph.workflow_id
    saved = owner.put(workflow_url, json={"expected_version": 0, "definition": graph_data})
    assert (saved.status_code, saved.json()) == (200, record)
    pin = {"graph": graph_data, "children": [], "groups": [group_data]}
    pin_hash = canonical_sha256(pin)
    path = ROOT + "/dry-runs/" + RUN
    start = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": record["approval_hash"],
        },
    )
    assert (start.status_code, start.json()) == (200, RunState(run_id=RUN).model_dump(mode="json"))
    expected_truth = ("UNKNOWN", "UNKNOWN" if swap_basis else "TRUE", "FALSE", "TRUE")
    rows, results, commits = [], [], []
    audit = set()
    for seq, (value, truth) in enumerate(zip("1313", expected_truth, strict=True), 1):
        raw = fixture_event(seq, value, swap_basis).model_dump(mode="json")
        [frame] = raw["groups"]
        samples = frame["samples"]
        paired = {s["instrument_id"]: [s["observation_id"], s["baseline_id"]] for s in samples}
        ordered_refs = [ref for ident in sorted(paired) for ref in paired[ident]]
        if seq == 2:
            before_preview = sequence_ledger(app, dry), group_and_clock_ledgers(app, dry)
            reply = owner.post(
                url + "/aggregate", json={k: v for k, v in frame.items() if k != "group_id"}
            )
            assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
            preview = reply.json()
            assert (
                preview["group_id"],
                preview["version"],
                preview["group_checksum"],
                preview["policy_checksum"],
                preview["policy"],
            ) == (GROUP.group_id, 1, group_record["checksum"], POLICY.checksum(), frame["policy"])
            assert (
                preview["quality"],
                preview["reason"],
                preview["valid_count"],
                preview["total_count"],
                preview["coverage"],
                preview["weight_coverage"],
                preview["excluded"],
            ) == ("fixture", None, 2, 2, "100", "100", {})
            assert preview["metrics"]["GROUP_AVG_RETURN"] == "3"
            assert preview["returns"] == {ident: "3" for ident in paired}
            assert preview["input_refs"] == paired
            assert preview["source_times"] == {
                s["instrument_id"]: s["source_event_at"] for s in samples
            }
            assert (sequence_ledger(app, dry), group_and_clock_ledgers(app, dry)) == before_preview

        response = owner.post(path + "/evaluate", json=raw)
        assert (response.status_code, response.headers["cache-control"]) == (200, "no-store")
        result = response.json()
        state = result["state"]
        assert (
            state["run_id"],
            state["evaluation_seq"],
            state["evaluation_at"],
            state["reset_epoch"],
        ) == (RUN, seq, raw["evaluation_at"], 0)
        assert not state["stopped"] and not any(
            state.get(key)
            for key in ("children", "pending", "emitted", "refresh_attempted", "action_activations")
        )
        assert result["new_intents"] == result["refresh_requests"] == []
        assert result["source_quality_ok"] is True
        assert state["watermarks"] == {
            canonical_sha256(["group", GROUP.group_id, 1, s["instrument_id"]]): [
                s["source_event_at"],
                s["observation_id"],
            ]
            for s in samples
        }
        mean, terminal = (result["nodes"][name] for name in ("mean", "out"))
        assert (mean["raw"], mean["effective"], mean["reason"], mean["value"]) == (
            truth,
            truth,
            "evaluated",
            value,
        )
        assert (terminal["raw"], terminal["effective"], terminal["reason"]) == (
            truth,
            truth,
            "condition_result",
        )
        assert mean["input_refs"] == terminal["input_refs"] == ordered_refs
        memory = state["memory"]["mean"]
        assert (
            memory["baseline_refs"],
            memory["last_raw"],
            memory["last_value"],
            memory["last_ref"],
            memory["baseline"],
        ) == (
            ordered_refs[1::2],
            truth,
            value,
            canonical_sha256(ordered_refs),
            "3" if swap_basis and seq >= 2 else "1",
        )

        results.append(result)
        rows.append((RUN, raw["event_id"], seq, canonical_sha256(raw), raw, result))
        audit.update(current_and_basis_refs(RUN, samples))
        assert len(audit) == (2 + seq * 2 + (1 if swap_basis and seq >= 2 else 0))
        durable = sequence_ledger(app, dry)
        assert durable == (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, record["approval_hash"], graph_data)],
            [(RUN, OWNER, graph.workflow_id, 1, "imported", pin, pin_hash)],
            [(RUN, OWNER, graph.workflow_id, 1, pin_hash, pin, state, seq, False)],
            rows,
            sorted(audit),
            (0, 0, 0, 0, 0),
        )
        aux = group_and_clock_ledgers(app, dry)
        assert aux[:4] == (
            [(GROUP.group_id, OWNER, 1, None)],
            [(GROUP.group_id, 1, group_record["checksum"], group_data)],
            [(graph.workflow_id, 1, GROUP.group_id, 1)],
            (0, 0),
        ) and aux[5] == (0, 0, 0)
        assert len(aux[4]) == seq and aux[4][:-1] == commits
        assert aux[4][-1][:3] == rows[-1][:3] and aux[4][-1][3] is not None
        commits = aux[4]

    for target, expected in ((url, group_record), (workflow_url, record)):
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
    assert sequence_ledger(app, dry) == durable and group_and_clock_ledgers(app, dry) == aux

"""Full Group coverage does not imply a defined average-up return."""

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
A = "fixture:S264-A:equity"
B = "fixture:S264-B:equity"
RUN = "s264-ordinary"
GROUP = StockGroup.model_validate(
    {
        "group_id": "s264-avg-up",
        "version": 1,
        "name": "S264 synthetic two-member epsilon boundary",
        "members": [{"instrument_id": ident, "exchange": "XNYS"} for ident in (B, A)],
    }
)
POLICY = GroupPolicy(
    as_of=T,
    reference_at=BASIS,
    session_id="2026-11-27",
    max_age_seconds=5,
    max_skew_seconds=3,
    partial=False,
    min_count=2,
    min_coverage="100",
    min_weight_coverage="100",
    epsilon="0.1",
)


def definition():
    return Graph.model_validate(
        {
            "workflow_id": "s264-avg-up-level",
            "workflow_version": 1,
            "name": "S264 empty up bucket cannot signal",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "up-mean",
                    "group_condition",
                    group_id=GROUP.group_id,
                    group_version=1,
                    group_checksum=GROUP.checksum(),
                    policy_checksum=POLICY.checksum(),
                    metric="GROUP_AVG_UP_RETURN",
                    operator="GTE",
                    threshold="0.101",
                    trigger="level",
                    freshness_seconds=5,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("up-mean", "out")],
        }
    )


def sample(letter, offset, price):
    stamp = T + timedelta(seconds=offset)
    return PriceSample(
        instrument_id=A if letter == "A" else B,
        observation_id=f"s264-current-{letter}-{offset}",
        baseline_id=f"s264-basis-{letter}",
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


@pytest.mark.integration
def test_ordinary_group_avg_up_requires_nonempty_positive_bucket(sequence_owner):
    owner, app, mode = sequence_owner
    group_data = GROUP.model_dump(mode="json")
    group_record = {"data": group_data, "checksum": GROUP.checksum()}
    group_path = ROOT + "/groups/" + GROUP.group_id
    group_save = owner.put(group_path, json={"expected_version": 0, "definition": group_data})
    assert (group_save.status_code, group_save.json()) == (200, group_record)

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

    b = sample("B", 0, "99.9")
    cases = (
        (sample("A", 0, "100.1"), "0.1", None, "0", "0", "2", "0"),
        (sample("A", 1, "100.101"), "0.101", "0.101", "0.0005", "1", "1", "50"),
    )
    rows, results, commits = [], [], []
    audit = set()
    for seq, (a, a_return, avg_up, mean, up, flat, breadth) in enumerate(cases, 1):
        cut = T + timedelta(seconds=seq - 1, milliseconds=250)
        assert all(in_regular_session(t, XNYS_VERSION) for t in (BASIS, cut))
        assert all(
            in_regular_session(s.source_event_at, XNYS_VERSION)
            and 0 < (cut - s.source_event_at).total_seconds() < POLICY.max_age_seconds
            and s.available_at <= cut
            for s in (a, b)
        )
        event = Evaluation(
            event_id=f"s264-e{seq}",
            evaluation_at=cut,
            groups=(
                GroupFrame(
                    group_id=GROUP.group_id,
                    version=1,
                    policy=POLICY.model_copy(update={"as_of": cut}),
                    # Fixed member B first on wire; proof follows sorted IDs.
                    samples=(b, a),
                ),
            ),
        )
        raw = event.model_dump(mode="json")
        [frame] = raw["groups"]
        samples = frame["samples"]
        paired = {s["instrument_id"]: [s["observation_id"], s["baseline_id"]] for s in samples}
        ordered = tuple(ref for ident in (A, B) for ref in paired[ident])

        before_preview = sequence_ledger(app, mode), group_and_clock_ledgers(app, mode)
        preview_reply = owner.post(
            group_path + "/aggregate", json={k: v for k, v in frame.items() if k != "group_id"}
        )
        assert (preview_reply.status_code, preview_reply.headers["cache-control"]) == (
            200,
            "no-store",
        )
        view = preview_reply.json()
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
        expected = {
            "GROUP_AVG_RETURN": mean,
            "GROUP_WEIGHTED_RETURN": mean,
            "GROUP_AVG_UP_RETURN": avg_up,
            "GROUP_AVG_DOWN_RETURN": None,
            "GROUP_UP_COUNT": up,
            "GROUP_DOWN_COUNT": "0",
            "GROUP_FLAT_COUNT": flat,
            "GROUP_NET_BREADTH": breadth,
        }
        assert {key: view["metrics"][key] for key in expected} == expected
        assert view["returns"] == {A: a_return, B: "-0.1"} and view["input_refs"] == paired
        assert view["source_times"] == {s["instrument_id"]: s["source_event_at"] for s in samples}
        assert (sequence_ledger(app, mode), group_and_clock_ledgers(app, mode)) == before_preview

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
        ) == (RUN, seq, raw["evaluation_at"], 0, False)
        assert not any(
            state.get(key)
            for key in ("children", "pending", "emitted", "refresh_attempted", "action_activations")
        )
        assert result["new_intents"] == result["refresh_requests"] == []
        defined = seq == 2
        truth = Truth.TRUE if defined else Truth.UNKNOWN
        refs = ordered if defined else ()
        assert result["source_quality_ok"] is defined
        assert result["nodes"] == {
            "up-mean": NodeResult(
                raw=truth,
                effective=truth,
                reason="evaluated" if defined else "invalid_input",
                input_refs=refs,
                value=avg_up,
            ).model_dump(mode="json"),
            "out": NodeResult(
                raw=truth,
                effective=truth,
                reason="condition_result",
                input_refs=refs,
            ).model_dump(mode="json"),
        }
        # Both baseline identities survive E1, but no numeric metric sample was admitted.
        assert state["memory"] == {
            "up-mean": Memory(
                baseline_refs=ordered[1::2],
                last_ref=canonical_sha256(refs) if defined else None,
                last_raw=truth,
                last_value=avg_up,
                baseline=avg_up,
                extreme=avg_up,
            ).model_dump(mode="json")
        }
        assert state["watermarks"] == {
            canonical_sha256(["group", GROUP.group_id, 1, s["instrument_id"]]): [
                s["source_event_at"],
                s["observation_id"],
            ]
            for s in samples
        }

        results.append(result)
        rows.append((RUN, event.event_id, seq, canonical_sha256(raw), raw, result))
        audit.update(current_and_basis_refs(RUN, samples))
        assert len(audit) == 3 + seq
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

    for target, expected_record in ((group_path, group_record), (workflow_path, record)):
        pinned = owner.get(target, params={"version": 1})
        assert (pinned.status_code, pinned.json()) == (200, expected_record)
    detail = owner.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    detail_view = detail.json()
    assert (detail_view["definition"], detail_view["state"], detail_view["latest"]) == (
        record,
        results[-1]["state"],
        results[-1],
    )
    assert detail_view["clock"]["status"] == "manual" and not detail_view["committed_enrolled"]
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

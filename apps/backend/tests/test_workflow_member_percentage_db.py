"""Ordinary member PERCENT compares against the exact full-roster ceiling."""

from datetime import UTC, datetime, timedelta
from fractions import Fraction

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
RUN = "s259-member-percent"
TTL = 20
LIMITS = ("66.666666666666666666", "66.666666666666666667")
GROUP = StockGroup.model_validate(
    {
        "group_id": "s259-group",
        "version": 1,
        "name": "S259 equal-weight three-member roster",
        "members": [
            {"instrument_id": f"fixture:S259-{letter}:equity", "exchange": "XNYS"}
            for letter in ("B", "A", "C")
        ],
    }
)
POLICY = GroupPolicy(
    as_of=T,
    reference_at=BASIS,
    session_id="2026-11-27",
    max_age_seconds=TTL,
    max_skew_seconds=3,
    min_count=2,
    min_coverage="60",
    min_weight_coverage="60",
    partial=True,
)


def definition():
    return Graph.model_validate(
        {
            "workflow_id": "s259-percentage-ceiling",
            "workflow_version": 1,
            "name": "S259 percentage either side of two thirds",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *(
                    node(
                        name,
                        "group_member_condition",
                        group_id=GROUP.group_id,
                        group_version=1,
                        group_checksum=GROUP.checksum(),
                        policy_checksum=POLICY.checksum(),
                        operator="GTE",
                        threshold="2",
                        trigger="level",
                        freshness_seconds=TTL,
                        aggregation="PERCENT",
                        percentage=percent,
                    )
                    for name, percent in zip(("lower", "upper"), LIMITS, strict=True)
                ),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("lower", "both"), edge("upper", "both"), edge("both", "out")],
        }
    )


def timeline():
    b, a, c = (member.instrument_id for member in GROUP.members)

    def sample(id_, letter, created, price):
        stamp = T + timedelta(seconds=created)
        return PriceSample(
            instrument_id=id_,
            observation_id=f"s259-current-{letter}-{created}",
            baseline_id=f"s259-basis-{letter}",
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

    one, two = sample(a, "A", 0, "103"), sample(b, "B", 0, "104")
    no, yes = sample(c, "C", 1, "99"), sample(c, "C", 2, "103")
    for i, samples in enumerate(((one, two), (one, two, no), (one, two, yes))):
        cut = T + timedelta(milliseconds=1000 * i + 250)
        assert in_regular_session(cut, XNYS_VERSION)
        yield Evaluation(
            event_id=f"s259-e{i + 1}",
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
def test_ordinary_member_percentage_uses_full_roster_and_exact_ceiling(sequence_owner):
    owner, app, dry = sequence_owner
    assert Fraction(LIMITS[0]) < Fraction(200, 3) < Fraction(LIMITS[1])
    group_data = GROUP.model_dump(mode="json")
    group_record = {"data": group_data, "checksum": GROUP.checksum()}
    url = ROOT + "/groups/" + GROUP.group_id
    created = owner.put(url, json={"expected_version": 0, "definition": group_data})
    assert (created.status_code, created.json()) == (200, group_record)
    graph = definition()
    graph_data = graph.model_dump(mode="json")
    assert tuple(n["config"]["percentage"] for n in graph_data["nodes"][:2]) == LIMITS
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
    roster = [member.instrument_id for member in GROUP.members]
    rows, results, commits = [], [], []
    audit = set()
    for seq, (event, high_truth) in enumerate(
        zip(timeline(), ("UNKNOWN", "FALSE", "TRUE"), strict=True), 1
    ):
        raw = event.model_dump(mode="json")
        [frame] = raw["groups"]
        samples = frame["samples"]
        paired = {s["instrument_id"]: [s["observation_id"], s["baseline_id"]] for s in samples}
        valid_count = 2 if seq == 1 else 3
        hits = 2 if seq < 3 else 3
        refs = [ref for ident in roster for ref in paired.get(ident, ())]
        member_return = dict(
            zip(
                [s["instrument_id"] for s in samples],
                (("3", "4") if seq == 1 else ("3", "4", "-1" if seq == 2 else "3")),
                strict=True,
            )
        )
        before_preview = sequence_ledger(app, dry), group_and_clock_ledgers(app, dry)
        reply = owner.post(
            url + "/aggregate", json={k: v for k, v in frame.items() if k != "group_id"}
        )
        assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
        view = reply.json()
        assert (
            view["group_id"],
            view["version"],
            view["group_checksum"],
            view["policy_checksum"],
            view["policy"],
        ) == (GROUP.group_id, 1, group_record["checksum"], POLICY.checksum(), frame["policy"])
        coverage = "66.66666666666666666666666667" if seq == 1 else "100"
        assert (
            view["quality"],
            view["reason"],
            view["valid_count"],
            view["total_count"],
            view["coverage"],
            view["weight_coverage"],
            view["excluded"],
        ) == (
            "fixture",
            None,
            valid_count,
            3,
            coverage,
            coverage,
            {roster[-1]: "missing"} if seq == 1 else {},
        )
        assert view["input_refs"] == paired and view["returns"] == member_return
        assert view["source_times"] == {s["instrument_id"]: s["source_event_at"] for s in samples}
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
        assert result["source_quality_ok"] is (seq > 1)
        assert state["watermarks"] == {
            canonical_sha256(["group", GROUP.group_id, 1, s["instrument_id"]]): [
                s["source_event_at"],
                s["observation_id"],
            ]
            for s in samples
        }
        for name, truth, reason, count in (
            ("lower", "TRUE", "member_condition", hits),
            ("upper", high_truth, "member_condition", hits),
            ("both", high_truth, "logic", 0),
            ("out", high_truth, "condition_result", 0),
        ):
            item = result["nodes"][name]
            assert (
                item["raw"],
                item["effective"],
                item["reason"],
                item["hits"],
                item["input_refs"],
            ) == (truth, truth, reason, count, refs)
        for name in ("lower", "upper"):
            memories = state["memory"][name]["members"]
            assert set(memories) == set(roster)
            for ident, stored in memories.items():
                present = paired.get(ident)
                value = member_return.get(ident)
                truth = "UNKNOWN" if value is None else "FALSE" if value == "-1" else "TRUE"
                assert (
                    stored["last_raw"],
                    stored["last_value"],
                    stored["last_ref"],
                    stored["baseline_refs"],
                ) == (
                    truth,
                    value,
                    canonical_sha256(present) if present else None,
                    present[1:] if present else [],
                )

        results.append(result)
        rows.append((RUN, raw["event_id"], seq, canonical_sha256(raw), raw, result))
        audit.update(current_and_basis_refs(RUN, samples))
        assert len(audit) == (4, 6, 7)[seq - 1]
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

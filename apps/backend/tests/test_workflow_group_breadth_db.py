"""Ordinary Group breadth comparability under pinned epsilon, on disposable PG17."""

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
from autoaxe.domain.workflow_core import Evaluation, Graph, GroupFrame, RunState, evaluate

CUT = datetime(2026, 11, 27, 15, tzinfo=UTC)
REFERENCE = CUT - timedelta(minutes=1)
BREADTH = "GROUP_NET_BREADTH"
MEAN = "GROUP_AVG_RETURN"
SIDES = ("left", "right")
METRICS = {"breadth": BREADTH, "mean": MEAN}
STANDALONE = {"left": {BREADTH: "50", MEAN: "0.075"}, "right": {BREADTH: "0", MEAN: "0.05"}}
RELATIVE = {"breadth": "50", "mean": "0.025"}


def make_groups():
    return {
        side: StockGroup.model_validate(
            {
                "group_id": f"s242-{side}",
                "version": 1,
                "name": f"S242 fixture {side}",
                "members": [
                    {"instrument_id": f"fixture:S242-{side}-{i}:equity", "exchange": "XNYS"}
                    for i in (2, 1)
                ],
            }
        )
        for side in SIDES
    }


def frames(groups, right_epsilon):
    for side, prices in (("left", ("100.2", "99.95")), ("right", ("100.05", "100.05"))):
        group = groups[side]
        policy = GroupPolicy(
            as_of=CUT,
            reference_at=REFERENCE,
            session_id="2026-11-27",
            max_age_seconds=20,
            max_skew_seconds=5,
            min_count=2,
            epsilon="0.1" if side == "left" else right_epsilon,
        )
        samples = tuple(
            PriceSample(
                instrument_id=member.instrument_id,
                observation_id=f"s242-{side}-original-{i}",
                baseline_id=f"s242-{side}-basis-{i}",
                price=price,
                baseline="100",
                source_event_at=CUT - timedelta(seconds=1),
                available_at=CUT - timedelta(milliseconds=500),
                baseline_at=REFERENCE,
                baseline_available_at=REFERENCE + timedelta(milliseconds=200),
                session_id=policy.session_id,
                adjustment=policy.adjustment,
                quality="fixture",
            )
            for i, (member, price) in enumerate(zip(group.members, prices, strict=True), 1)
        )
        yield GroupFrame(group_id=group.group_id, version=1, policy=policy, samples=samples)


def definition(lane, pins):
    return Graph.model_validate(
        {
            "workflow_id": f"s242-{lane}-comparison",
            "workflow_version": 1,
            "name": f"S242 pinned breadth semantics ({lane})",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *(
                    node(
                        f"{side}-{label}",
                        "group_condition",
                        **pins[side],
                        metric=metric,
                        threshold=STANDALONE[side][metric],
                        freshness_seconds=20,
                    )
                    for side in SIDES
                    for label, metric in METRICS.items()
                ),
                *(
                    node(
                        label,
                        "group_comparison",
                        **pins["left"],
                        benchmark=pins["right"],
                        metric=metric,
                        threshold=RELATIVE[label],
                        freshness_seconds=20,
                    )
                    for label, metric in METRICS.items()
                ),
                *(node(f"{label}-out", "condition_result") for label in METRICS),
            ],
            "edges": [edge(label, f"{label}-out") for label in METRICS],
        }
    )


def assert_preview(view, frame, side, pin):
    assert (
        view["group_id"],
        view["version"],
        view["group_checksum"],
        view["policy_checksum"],
        view["policy"],
    ) == (pin["group_id"], 1, pin["group_checksum"], pin["policy_checksum"], frame["policy"])
    assert (view["quality"], view["reason"], view["excluded"]) == ("fixture", None, {})
    assert (
        view["valid_count"],
        view["total_count"],
        view["coverage"],
        view["weight_coverage"],
    ) == (
        2,
        2,
        "100",
        "100",
    )
    samples = frame["samples"]
    refs = {s["instrument_id"]: [s["observation_id"], s["baseline_id"]] for s in samples}
    returns = ("0.2", "-0.05") if side == "left" else ("0.05", "0.05")
    assert view["input_refs"] == refs
    assert view["source_times"] == {s["instrument_id"]: s["source_event_at"] for s in samples}
    assert view["returns"] == dict(zip(refs, returns, strict=True))
    metrics = view["metrics"]
    assert {metric: metrics[metric] for metric in METRICS.values()} == STANDALONE[side]
    assert tuple(
        metrics[k] for k in ("GROUP_UP_COUNT", "GROUP_DOWN_COUNT", "GROUP_FLAT_COUNT")
    ) == (("1", "0", "1") if side == "left" else ("0", "0", "2"))
    return [ref for member in sorted(refs) for ref in refs[member]]


def assert_result(result, run_id, raw, refs, matched):
    nodes, state = result["nodes"], result["state"]
    assert (
        state["run_id"],
        state["evaluation_seq"],
        state["evaluation_at"],
        state["reset_epoch"],
    ) == (
        run_id,
        1,
        raw["evaluation_at"],
        0,
    )
    assert not state["stopped"] and not state["emitted"] and not state["pending"]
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
    for side in SIDES:
        for label, metric in METRICS.items():
            item = nodes[f"{side}-{label}"]
            assert (
                item["raw"],
                item["effective"],
                item["reason"],
                item["value"],
                item["input_refs"],
            ) == (
                "TRUE",
                "TRUE",
                "evaluated",
                STANDALONE[side][metric],
                refs[side],
            )
    for label, relative_value in RELATIVE.items():
        comparable = label == "mean" or matched
        truth = "TRUE" if comparable else "UNKNOWN"
        accepted = refs["left"] + refs["right"] if comparable else []
        item = nodes[label]
        assert (
            item["raw"],
            item["effective"],
            item["reason"],
            item["value"],
            item["input_refs"],
        ) == (
            truth,
            truth,
            "evaluated" if comparable else "invalid_input",
            relative_value if comparable else None,
            accepted,
        )
        end = nodes[f"{label}-out"]
        assert (end["raw"], end["effective"], end["reason"], end["input_refs"]) == (
            truth,
            truth,
            "condition_result",
            accepted,
        )


@pytest.mark.integration
def test_ordinary_group_comparison_requires_matching_epsilon_only_for_breadth(sequence_owner):
    client, app, dry = sequence_owner
    groups = make_groups()
    group_records = {}
    for side, group in groups.items():
        data = group.model_dump(mode="json")
        record = {"data": data, "checksum": group.checksum()}
        url = ROOT + "/groups/" + group.group_id
        saved = client.put(url, json={"expected_version": 0, "definition": data})
        assert (saved.status_code, saved.json()) == (200, record)
        pinned = client.get(url, params={"version": 1})
        assert (pinned.status_code, pinned.json()) == (200, record)
        group_records[side] = data

    definitions, versions, imports, runs, rows, observations, reads = [], [], [], [], [], [], []
    previews = []
    for lane, right_epsilon in (("match", "0.1"), ("mismatch", "0.3")):
        run_id = f"s242-{lane}"
        path = ROOT + "/dry-runs/" + run_id
        packed = tuple(frames(groups, right_epsilon))
        pins = {
            side: {
                "group_id": group.group_id,
                "group_version": 1,
                "group_checksum": group.checksum(),
                "policy_checksum": frame.policy.checksum(),
            }
            for (side, group), frame in zip(groups.items(), packed, strict=True)
        }
        matched = lane == "match"
        assert (pins["left"]["policy_checksum"] == pins["right"]["policy_checksum"]) is matched
        graph = definition(lane, pins)
        raw_graph = graph.model_dump(mode="json")
        record = {"data": raw_graph, "approval_hash": graph.approval_hash()}
        graph_path = ROOT + "/workflows/" + graph.workflow_id
        saved = client.put(graph_path, json={"expected_version": 0, "definition": raw_graph})
        assert (saved.status_code, saved.json()) == (200, record)
        started = client.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "approval_hash": record["approval_hash"],
            },
        )
        assert (started.status_code, started.json()) == (
            200,
            RunState(run_id=run_id).model_dump(mode="json"),
        )

        assert all(f.policy.as_of == CUT and not f.policy.partial for f in packed)
        samples = [s for frame in packed for s in frame.samples]
        assert {s.source_event_at for s in samples} == {CUT - timedelta(seconds=1)}
        assert all(
            in_regular_session(t, XNYS_VERSION)
            for t in (REFERENCE, CUT, samples[0].source_event_at)
        )
        assert all(REFERENCE < s.source_event_at <= s.available_at <= CUT for s in samples)
        raw = Evaluation(event_id="s242-comparison", evaluation_at=CUT, groups=packed).model_dump(
            mode="json"
        )
        refs, views = {}, {}
        original = sequence_ledger(app, dry)
        for side, frame in zip(SIDES, raw["groups"], strict=True):
            response = client.post(
                ROOT + "/groups/" + frame["group_id"] + "/aggregate",
                json={k: v for k, v in frame.items() if k != "group_id"},
            )
            assert response.status_code == 200, response.json()
            view = response.json()
            views[side] = view
            refs[side] = assert_preview(view, frame, side, pins[side])
            observations.extend(current_and_basis_refs(run_id, frame["samples"]))
        previews.append(views)
        assert sequence_ledger(app, dry) == original

        accepted = client.post(path + "/evaluate", json=raw)
        assert accepted.status_code == 200, accepted.json()
        result = accepted.json()
        assert_result(result, run_id, raw, refs, matched)
        detail = client.get(path + "/detail")
        assert detail.status_code == 200 and detail.headers["cache-control"] == "no-store"
        view = detail.json()
        assert (view["definition"], view["state"], view["latest"]) == (
            record,
            result["state"],
            result,
        )
        assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
        history = client.get(path + "/evaluations")
        assert (history.status_code, history.json()) == (
            200,
            {"data": [result], "next_cursor": None},
        )
        reads.append((path, view, history.json()))
        payload = {"graph": raw_graph, "groups": list(group_records.values()), "children": []}
        digest = canonical_sha256(payload)
        definitions.append((graph.workflow_id, OWNER, 1))
        versions.append((graph.workflow_id, 1, record["approval_hash"], raw_graph))
        imports.append((run_id, OWNER, graph.workflow_id, 1, "imported", payload, digest))
        runs.append(
            (run_id, OWNER, graph.workflow_id, 1, digest, payload, result["state"], 1, False)
        )
        rows.append((run_id, "s242-comparison", 1, canonical_sha256(raw), raw, result))

    equal, dissimilar = (row[4] for row in rows)
    left, right = equal["groups"]
    assert dissimilar == {
        **equal,
        "groups": [left, {**right, "policy": {**right["policy"], "epsilon": "0.3"}}],
    }
    assert previews[0]["left"] == previews[1]["left"]
    assert {
        key: value
        for key, value in previews[0]["right"].items()
        if key not in {"policy", "policy_checksum"}
    } == {
        key: value
        for key, value in previews[1]["right"].items()
        if key not in {"policy", "policy_checksum"}
    }
    assert (
        all(previews[0][side]["policy"]["epsilon"] == "0.1" for side in SIDES)
        and previews[1]["right"]["policy"]["epsilon"] == "0.3"
    )
    audit = [
        {ident: hash_ for rid, ident, hash_ in observations if rid == run_id} for run_id, *_ in runs
    ]
    assert len(audit[0]) == len(audit[1]) == 8 and audit[0] == audit[1]

    ledger = sequence_ledger(app, dry)
    assert ledger == (
        definitions,
        versions,
        imports,
        runs,
        rows,
        sorted(observations),
        (0, 0, 0, 0, 0),
    )
    extra = group_and_clock_ledgers(app, dry)
    heads, group_versions, pins, app_fx, commits, mode_fx = extra
    assert set(heads) == {(group.group_id, OWNER, 1, None) for group in groups.values()}
    assert {(row[0], row[1]): (row[2], row[3]) for row in group_versions} == {
        (group.group_id, 1): (group.checksum(), group_records[side])
        for side, group in groups.items()
    }
    assert set(pins) == {
        (workflow_id, 1, group.group_id, 1)
        for workflow_id, _, _ in definitions
        for group in groups.values()
    }
    assert app_fx == (0, 0) and mode_fx == (0, 0, 0)
    assert [row[:3] for row in commits] == [row[:3] for row in rows] and all(
        row[3] for row in commits
    )

    for stored, entry in zip(ledger[2], ledger[4], strict=True):
        run_id, _, _, _, raw, original = entry
        payload = stored[5]
        graph = Graph.model_validate(payload["graph"])
        decoded = [StockGroup.model_validate(data) for data in payload["groups"]]
        pure = evaluate(
            graph,
            RunState(run_id=run_id),
            Evaluation.model_validate(raw),
            {(group.group_id, group.version): group for group in decoded},
        )
        assert pure.model_dump(mode="json") == original
        retry = client.post(ROOT + "/dry-runs/" + run_id + "/evaluate", json=raw)
        assert (retry.status_code, retry.json()) == (200, original)
    for path, detail, history in reads:
        assert client.get(path + "/detail").json() == detail
        assert client.get(path + "/evaluations").json() == history
    assert sequence_ledger(app, dry) == ledger and group_and_clock_ledgers(app, dry) == extra

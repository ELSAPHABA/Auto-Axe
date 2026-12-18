"""Ordinary strict member quorum at the pinned price age cut, using disposable PG17."""

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import GroupPolicy, PriceSample, StockGroup
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, GroupFrame, RunState

CUT = datetime(2026, 11, 27, 15, tzinfo=UTC)
REFERENCE = CUT - timedelta(minutes=1)
POLICY = GroupPolicy(
    as_of=CUT,
    reference_at=REFERENCE,
    session_id="2026-11-27",
    max_age_seconds=5,
    max_skew_seconds=10,
    partial=False,
    min_count=1,
    min_coverage="0",
    min_weight_coverage="0",
)
GROUP = StockGroup.model_validate(
    {
        "group_id": "s228-strict-members",
        "version": 1,
        "name": "S228 strict member fixture",
        "members": [
            {"instrument_id": f"fixture:S228-{suffix}:equity", "exchange": "XNYS"}
            for suffix in ("Z", "A", "M")
        ],
    }
)
GRAPH = Graph.model_validate(
    {
        "workflow_id": "s228-member-quorum",
        "workflow_version": 1,
        "name": "S228 known quorum and strict coverage",
        "reset_policy": {"calendar_version": XNYS_VERSION},
        "nodes": [
            node(
                "members",
                "group_member_condition",
                group_id=GROUP.group_id,
                group_version=1,
                group_checksum=GROUP.checksum(),
                policy_checksum=POLICY.checksum(),
                operator="GTE",
                threshold="1",
                trigger="level",
                freshness_seconds=5,
                aggregation="N_OF_M",
                minimum=2,
            ),
            node("out", "condition_result"),
        ],
        "edges": [edge("members", "out")],
    }
)


def sample_event(last_age_ms):
    samples = tuple(
        PriceSample(
            instrument_id=member.instrument_id,
            observation_id=f"s228-current-{index}",
            baseline_id=f"s228-baseline-{index}",
            price=price,
            baseline="100",
            source_event_at=CUT - timedelta(milliseconds=age_ms),
            available_at=CUT - timedelta(milliseconds=250),
            baseline_at=REFERENCE,
            baseline_available_at=REFERENCE + timedelta(milliseconds=200),
            session_id=POLICY.session_id,
            adjustment=POLICY.adjustment,
            quality="fixture",
        )
        for index, (member, age_ms, price) in enumerate(
            zip(GROUP.members, (1000, 2000, last_age_ms), ("102", "103", "100"), strict=True), 1
        )
    )
    frame = GroupFrame(group_id=GROUP.group_id, version=1, policy=POLICY, samples=samples)
    return Evaluation(event_id="s228-one-cut", evaluation_at=CUT, groups=(frame,))


def current_and_basis_refs(run_id, samples):
    refs = []
    basis_fields = {"baseline", "baseline_id", "baseline_at", "baseline_available_at"}
    for sample in samples:
        current = {k: v for k, v in sample.items() if k not in basis_fields}
        basis = {k: sample[k] for k in (*basis_fields, "instrument_id", "adjustment")}
        refs.extend(
            (
                (run_id, sample["observation_id"], canonical_sha256(current)),
                (run_id, sample["baseline_id"], canonical_sha256(basis)),
            )
        )
    return refs


def assert_preview(view, frame, valid):
    complete = valid == 3
    samples = frame["samples"]
    refs = {
        sample["instrument_id"]: [sample["observation_id"], sample["baseline_id"]]
        for sample in samples[:valid]
    }
    assert (view["group_id"], view["version"], view["group_checksum"], view["policy_checksum"]) == (
        GROUP.group_id,
        1,
        GROUP.checksum(),
        POLICY.checksum(),
    )
    assert view["policy"] == frame["policy"] and view["derived_inputs"] == {}
    assert (view["quality"], view["reason"], view["valid_count"], view["total_count"]) == (
        "fixture" if complete else "UNKNOWN",
        None if complete else "strict_coverage",
        valid,
        3,
    )
    coverage = "100" if complete else "66.66666666666666666666666667"
    assert (view["coverage"], view["weight_coverage"]) == (coverage, coverage)
    assert view["excluded"] == ({} if complete else {samples[2]["instrument_id"]: "stale"})
    assert view["input_refs"] == refs
    assert view["source_times"] == {
        sample["instrument_id"]: sample["source_event_at"] for sample in samples[:valid]
    }
    assert view["returns"] == dict(zip(refs, ("2", "3", "0")[:valid], strict=True))
    assert view["metrics"]["GROUP_COVERAGE"] == coverage
    if complete:
        assert (view["metrics"]["GROUP_UP_COUNT"], view["metrics"]["GROUP_FLAT_COUNT"]) == (
            "2",
            "1",
        )
    else:
        assert all(v is None for k, v in view["metrics"].items() if k != "GROUP_COVERAGE")
    return [ref for pair in refs.values() for ref in pair]


def assert_member_evaluation(run_id, result, raw, usable_refs, valid):
    effective = "TRUE" if valid == 3 else "UNKNOWN"
    state = result["state"]
    assert result["source_quality_ok"] is (valid == 3)
    assert result["new_intents"] == result["refresh_requests"] == []
    assert (
        state["run_id"],
        state["evaluation_at"],
        state["evaluation_seq"],
        state["reset_epoch"],
    ) == (
        run_id,
        raw["evaluation_at"],
        1,
        0,
    )
    assert not any(
        state.get(name)
        for name in ("stopped", "emitted", "pending", "refresh_attempted", "action_activations")
    )
    samples = raw["groups"][0]["samples"]
    # These cursors include the immutable but unusable late member; they are not proof eligibility.
    assert state["watermarks"] == {
        canonical_sha256(["group", GROUP.group_id, 1, sample["instrument_id"]]): [
            sample["source_event_at"],
            sample["observation_id"],
        ]
        for sample in samples
    }
    assert result["nodes"] == {
        "members": {
            "raw": "TRUE",
            "effective": effective,
            "reason": "member_condition",
            "input_refs": usable_refs,
            "value": None,
            "hits": 2,
            "selected_port": None,
        },
        "out": {
            "raw": effective,
            "effective": effective,
            "reason": "condition_result",
            "input_refs": usable_refs,
            "value": None,
            "hits": 0,
            "selected_port": None,
        },
    }
    member_memory = state["memory"]["members"]["members"]
    assert {
        ident: (entry["last_raw"], entry["last_value"], entry["baseline_refs"], entry["last_ref"])
        for ident, entry in member_memory.items()
    } == (
        {
            sample["instrument_id"]: (
                "TRUE" if index < 2 else "FALSE",
                relative,
                [sample["baseline_id"]],
                canonical_sha256([sample["observation_id"], sample["baseline_id"]]),
            )
            for index, (sample, relative) in enumerate(zip(samples, ("2", "3", "0"), strict=True))
        }
        if valid == 3
        else {}
    )


def group_and_clock_ledgers(app, dry):
    with psycopg.connect(app) as conn:
        group_head = conn.execute(
            "SELECT group_id,owner_ref,latest_version,retired_at FROM control.stock_groups"
        ).fetchall()
        group_versions = conn.execute(
            "SELECT group_id,version,checksum,definition FROM control.stock_group_versions"
        ).fetchall()
        group_pins = conn.execute(
            "SELECT workflow_id,workflow_version,group_id,group_version "
            "FROM control.group_references"
        ).fetchall()
        app_effects = conn.execute(
            "SELECT (SELECT count(*) FROM control.workflow_version_archives),"
            "(SELECT count(*) FROM control.run_reference_releases)"
        ).fetchone()
    with psycopg.connect(dry) as conn:
        commit_times = conn.execute(
            "SELECT run_id,event_id,evaluation_seq,committed_at FROM workflow.evaluations "
            "ORDER BY run_id,evaluation_seq"
        ).fetchall()
        mode_effects = conn.execute(
            "SELECT (SELECT count(*) FROM workflow.worker_pool),"
            "(SELECT count(*) FROM workflow.refresh_snapshots),"
            "(SELECT count(*) FROM workflow.market_captures)"
        ).fetchone()
    return group_head, group_versions, group_pins, app_effects, commit_times, mode_effects


@pytest.mark.integration
def test_ordinary_strict_member_quorum_keeps_raw_true_when_third_ages_out(sequence_owner):
    client, app, dry = sequence_owner
    group_def = GROUP.model_dump(mode="json")
    group_record = {"data": group_def, "checksum": GROUP.checksum()}
    group_path = ROOT + "/groups/" + GROUP.group_id
    saved = client.put(group_path, json={"expected_version": 0, "definition": group_def})
    assert (saved.status_code, saved.json()) == (200, group_record)
    pinned = client.get(group_path, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, group_record)
    graph_def = GRAPH.model_dump(mode="json")
    record = {"data": graph_def, "approval_hash": GRAPH.approval_hash()}
    saved = client.put(
        ROOT + "/workflows/" + GRAPH.workflow_id,
        json={"expected_version": 0, "definition": graph_def},
    )
    assert (saved.status_code, saved.json()) == (200, record)
    payload = {"graph": graph_def, "groups": [group_def], "children": []}
    digest = canonical_sha256(payload)
    imports, runs, evaluations, observations, reads = [], [], [], [], []
    for lane, age_ms, valid in (("equal", 5000, 3), ("over", 5001, 2)):
        run_id = f"s228-{lane}"
        run_path = ROOT + "/dry-runs/" + run_id
        started = client.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": GRAPH.workflow_id,
                "workflow_version": 1,
                "approval_hash": record["approval_hash"],
            },
        )
        assert (started.status_code, started.json()) == (
            200,
            RunState(run_id=run_id).model_dump(mode="json"),
        )
        event = sample_event(age_ms)
        stamps = [s.source_event_at for s in event.groups[0].samples]
        assert CUT - stamps[2] == timedelta(milliseconds=age_ms)
        assert max(stamps) - min(stamps) < timedelta(seconds=POLICY.max_skew_seconds)
        assert all(in_regular_session(t, XNYS_VERSION) for t in (REFERENCE, CUT, *stamps))
        raw = event.model_dump(mode="json")
        [frame] = raw["groups"]
        preview = client.post(
            group_path + "/aggregate", json={k: v for k, v in frame.items() if k != "group_id"}
        )
        assert preview.status_code == 200, preview.json()
        usable_refs = assert_preview(preview.json(), frame, valid)

        accepted = client.post(run_path + "/evaluate", json=raw)
        assert accepted.status_code == 200, accepted.json()
        result = accepted.json()
        assert_member_evaluation(run_id, result, raw, usable_refs, valid)
        detail = client.get(run_path + "/detail")
        assert detail.status_code == 200 and detail.headers["cache-control"] == "no-store"
        view = detail.json()
        assert (view["definition"], view["state"], view["latest"]) == (
            record,
            result["state"],
            result,
        )
        assert view["clock"]["status"] == "manual"
        history = client.get(run_path + "/evaluations")
        assert (history.status_code, history.json()) == (
            200,
            {"data": [result], "next_cursor": None},
        )
        reads.append((run_path, view, history.json()))
        imports.append((run_id, OWNER, GRAPH.workflow_id, 1, "imported", payload, digest))
        runs.append(
            (run_id, OWNER, GRAPH.workflow_id, 1, digest, payload, result["state"], 1, False)
        )
        evaluations.append((run_id, event.event_id, 1, canonical_sha256(raw), raw, result))
        observations.extend(current_and_basis_refs(run_id, frame["samples"]))

    equal, over = (row[4] for row in evaluations)
    [equal_frame], [over_frame] = equal["groups"], over["groups"]
    one_moved = {
        **equal_frame["samples"][2],
        "source_event_at": over_frame["samples"][2]["source_event_at"],
    }
    assert over == {
        **equal,
        "groups": [{**equal_frame, "samples": [*equal_frame["samples"][:2], one_moved]}],
    }
    equal_refs, over_refs = (
        {ref: hash_ for run_id, ref, hash_ in observations if run_id == row[0]}
        for row in evaluations
    )
    assert equal_refs.keys() == over_refs.keys() and len(over_refs) == 6
    assert {ref for ref, hash_ in equal_refs.items() if over_refs[ref] != hash_} == {
        one_moved["observation_id"]
    }
    ledger = sequence_ledger(app, dry)
    assert ledger == (
        [(GRAPH.workflow_id, OWNER, 1)],
        [(GRAPH.workflow_id, 1, record["approval_hash"], graph_def)],
        imports,
        runs,
        evaluations,
        sorted(observations),
        (0, 0, 0, 0, 0),
    )
    groups, versions, pins, app_fx, commits, mode_fx = extra = group_and_clock_ledgers(app, dry)
    assert groups == [(GROUP.group_id, OWNER, 1, None)]
    assert versions == [(GROUP.group_id, 1, GROUP.checksum(), group_def)]
    assert pins == [(GRAPH.workflow_id, 1, GROUP.group_id, 1)]
    assert app_fx == (0, 0) and mode_fx == (0, 0, 0)
    assert [row[:3] for row in commits] == [row[:3] for row in evaluations]
    assert all(row[3] is not None for row in commits)

    for run_id, _, _, _, raw, result in evaluations:
        retry = client.post(ROOT + "/dry-runs/" + run_id + "/evaluate", json=raw)
        assert (retry.status_code, retry.json()) == (200, result)
    conflict = client.post(ROOT + "/dry-runs/s228-over/evaluate", json=equal)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["message"] == "event idempotency payload mismatch"
    for path, detail, history in reads:
        assert client.get(path + "/detail").json() == detail
        assert client.get(path + "/evaluations").json() == history
    assert sequence_ledger(app, dry) == ledger and group_and_clock_ledgers(app, dry) == extra

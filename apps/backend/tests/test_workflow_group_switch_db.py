"""Ordinary strict member quality as a priority Switch input on disposable PostgreSQL 17."""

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
    Observation,
    RunState,
    evaluate,
)

FIRST = datetime(2026, 11, 27, 15, tzinfo=UTC)
SECOND = FIRST + timedelta(seconds=1)
REFERENCE = FIRST - timedelta(minutes=1)
RUN_ID = "s238-ordered-member-switch"
PEER = "s238-peer"
PORTS = {
    "case_1": "first-out",
    "case_2": "second-out",
    "default": "default-out",
    "unknown": "diagnostic-out",
}
POLICY = GroupPolicy(
    as_of=FIRST,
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
        "group_id": "s238-strict-members",
        "version": 1,
        "name": "Switch fixture members",
        "members": [
            {"instrument_id": f"fixture:S238-{label}:equity", "exchange": "XNYS"}
            for label in ("Z", "A", "M")
        ],
    }
)


def switch_definition():
    return Graph.model_validate(
        {
            "workflow_id": "s238-member-switch",
            "workflow_version": 1,
            "name": "Strict member quality before Switch fallback",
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
                node(
                    "peer",
                    "indicator",
                    series_id=PEER,
                    unit="index",
                    threshold="10",
                    trigger="level",
                    freshness_seconds=10,
                ),
                node("switch", "switch", case_count=2),
                *(node(id_, "condition_result") for id_ in PORTS.values()),
            ],
            "edges": [
                edge("peer", "switch", target_port="case_2"),
                edge("members", "switch", target_port="case_1"),
                *(edge("switch", id_, port) for port, id_ in PORTS.items()),
            ],
        }
    )


def switch_events():
    samples = tuple(
        PriceSample(
            instrument_id=member.instrument_id,
            observation_id=f"s238-current-{i}",
            baseline_id=f"s238-basis-{i}",
            price=price,
            baseline="100",
            source_event_at=FIRST - timedelta(milliseconds=age),
            available_at=FIRST - timedelta(milliseconds=250),
            baseline_at=REFERENCE,
            baseline_available_at=REFERENCE + timedelta(milliseconds=200),
            session_id=POLICY.session_id,
            adjustment=POLICY.adjustment,
            quality="fixture",
        )
        for i, (member, price, age) in enumerate(
            zip(GROUP.members, ("98", "99", "103"), (1000, 2000, 5001), strict=True), 1
        )
    )
    third = PriceSample.model_validate(
        {
            **samples[2].model_dump(mode="python"),
            "observation_id": "s238-current-3-fresh",
            "source_event_at": FIRST + timedelta(milliseconds=250),
            "available_at": FIRST + timedelta(milliseconds=500),
        }
    )
    peer = Observation(
        series_id=PEER,
        observation_id="s238-known-true",
        unit="index",
        value="11",
        source_event_at=FIRST - timedelta(milliseconds=500),
        available_at=FIRST - timedelta(milliseconds=250),
        quality="fixture",
    )
    return tuple(
        Evaluation(
            event_id=f"s238-e{n}",
            evaluation_at=cut,
            observations=(peer,),
            groups=(
                GroupFrame(
                    group_id=GROUP.group_id,
                    version=1,
                    policy=POLICY.model_copy(update={"as_of": cut}),
                    samples=members,
                ),
            ),
        )
        for n, (cut, members) in enumerate(((FIRST, samples), (SECOND, (*samples[:2], third))), 1)
    )


def assert_preview(view, frame, complete):
    samples = frame["samples"]
    usable = samples if complete else samples[:2]
    refs = {s["instrument_id"]: [s["observation_id"], s["baseline_id"]] for s in usable}
    coverage = "100" if complete else "66.66666666666666666666666667"
    assert (view["group_id"], view["version"], view["group_checksum"], view["policy_checksum"]) == (
        GROUP.group_id,
        1,
        GROUP.checksum(),
        POLICY.checksum(),
    )
    assert (view["policy"], view["quality"], view["reason"], view["valid_count"]) == (
        frame["policy"],
        "fixture" if complete else "UNKNOWN",
        None if complete else "strict_coverage",
        len(usable),
    )
    assert (view["total_count"], view["coverage"], view["weight_coverage"]) == (
        3,
        coverage,
        coverage,
    )
    assert view["excluded"] == ({} if complete else {samples[2]["instrument_id"]: "stale"})
    assert view["input_refs"] == refs
    assert view["returns"] == dict(zip(refs, ("-2", "-1", "3")[: len(usable)], strict=True))
    assert view["source_times"] == {s["instrument_id"]: s["source_event_at"] for s in usable}
    return [r for s in usable for r in refs[s["instrument_id"]]]


def assert_switch_result(result, raw, member_refs, seq):
    complete = seq == 2
    nodes, state = result["nodes"], result["state"]
    assert (
        state["run_id"],
        state["evaluation_seq"],
        state["evaluation_at"],
        state["reset_epoch"],
    ) == (
        RUN_ID,
        seq,
        raw["evaluation_at"],
        0,
    )
    assert not state["stopped"] and not state["emitted"] and not state["pending"]
    assert result["new_intents"] == result["refresh_requests"] == []
    assert result["source_quality_ok"] is complete
    [peer] = raw["observations"]
    [frame] = raw["groups"]
    assert state["watermarks"] == {
        canonical_sha256(["series", PEER]): [peer["source_event_at"], peer["observation_id"]],
        **{
            canonical_sha256(["group", GROUP.group_id, 1, s["instrument_id"]]): [
                s["source_event_at"],
                s["observation_id"],
            ]
            for s in frame["samples"]
        },
    }
    members = nodes["members"]
    assert (members["raw"], members["effective"], members["reason"], members["hits"]) == (
        "FALSE",
        "FALSE" if complete else "UNKNOWN",
        "member_condition",
        1 if complete else 0,
    )
    assert members["input_refs"] == member_refs and members["value"] is None
    independent = nodes["peer"]
    assert (
        independent["raw"],
        independent["effective"],
        independent["value"],
        independent["reason"],
        independent["input_refs"],
    ) == (
        "TRUE",
        "TRUE",
        "11",
        "same_observation" if complete else "evaluated",
        [peer["observation_id"]],
    )

    selected = "case_2" if complete else "unknown"
    decision = "TRUE" if complete else "UNKNOWN"
    accepted_refs = [*member_refs, peer["observation_id"]]
    switch = nodes["switch"]
    assert (
        switch["raw"],
        switch["effective"],
        switch["selected_port"],
        switch["reason"],
        switch["input_refs"],
    ) == (decision, decision, selected, f"switch:{selected}", accepted_refs)
    # TRUE on the diagnostic terminal marks only its selected path.
    for port, name in PORTS.items():
        picked = port == selected
        status = "TRUE" if picked else "SKIPPED"
        terminal = nodes[name]
        assert (
            terminal["raw"],
            terminal["effective"],
            terminal["reason"],
            terminal["input_refs"],
        ) == (
            status,
            status,
            "condition_result" if picked else "unselected_path",
            accepted_refs if picked else [],
        )


@pytest.mark.integration
def test_ordinary_switch_waits_for_strict_member_quality_before_falling_through(sequence_owner):
    client, app, dry = sequence_owner
    group_def = GROUP.model_dump(mode="json")
    group_record = {"data": group_def, "checksum": GROUP.checksum()}
    group_path = ROOT + "/groups/" + GROUP.group_id
    saved = client.put(group_path, json={"expected_version": 0, "definition": group_def})
    assert (saved.status_code, saved.json()) == (200, group_record)
    graph = switch_definition()
    graph_def = graph.model_dump(mode="json")
    record = {"data": graph_def, "approval_hash": graph.approval_hash()}
    definition_path = ROOT + "/workflows/" + graph.workflow_id
    saved = client.put(definition_path, json={"expected_version": 0, "definition": graph_def})
    assert (saved.status_code, saved.json()) == (200, record)
    path = ROOT + "/dry-runs/" + RUN_ID
    started = client.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN_ID,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": record["approval_hash"],
        },
    )
    initial = RunState(run_id=RUN_ID)
    assert (started.status_code, started.json()) == (200, initial.model_dump(mode="json"))

    first, second = switch_events()
    [f1], [f2] = first.groups, second.groups
    stale, replacement = f1.samples[2], f2.samples[2]
    assert FIRST - stale.source_event_at == timedelta(milliseconds=5001)
    assert FIRST < replacement.source_event_at < replacement.available_at <= SECOND
    assert stale.observation_id != replacement.observation_id
    assert (
        stale.model_copy(
            update={
                field: getattr(replacement, field)
                for field in ("observation_id", "source_event_at", "available_at")
            }
        )
        == replacement
    )
    assert first.observations == second.observations and f1.samples[:2] == f2.samples[:2]
    assert f1.policy.checksum() == f2.policy.checksum() == POLICY.checksum()

    payload = {"graph": graph_def, "groups": [group_def], "children": []}
    digest = canonical_sha256(payload)
    rows, originals = [], []
    observations = set()
    ledger = sequence_ledger(app, dry)
    extra = group_and_clock_ledgers(app, dry)
    for seq, event in enumerate((first, second), 1):
        [frame] = event.groups
        cut = event.evaluation_at
        stamps = [s.source_event_at for s in frame.samples]
        [peer] = event.observations
        assert frame.policy.as_of == cut and peer.source_event_at is not None
        assert all(
            in_regular_session(t, XNYS_VERSION)
            for t in (REFERENCE, cut, peer.source_event_at, *stamps)
        )
        assert max(stamps) - min(stamps) < timedelta(seconds=frame.policy.max_skew_seconds)
        assert all(REFERENCE < s.source_event_at <= s.available_at <= cut for s in frame.samples)
        assert all(0 < (cut - t).total_seconds() <= 5 for t in (stamps if seq == 2 else stamps[:2]))
        assert (
            peer.source_event_at <= peer.available_at <= cut
            and cut - peer.source_event_at < timedelta(seconds=10)
        )
        raw = event.model_dump(mode="json")
        [body] = raw["groups"]
        preview = client.post(
            group_path + "/aggregate", json={k: v for k, v in body.items() if k != "group_id"}
        )
        assert preview.status_code == 200, preview.json()
        usable_refs = assert_preview(preview.json(), body, seq == 2)
        assert sequence_ledger(app, dry) == ledger and group_and_clock_ledgers(app, dry) == extra

        accepted = client.post(path + "/evaluate", json=raw)
        assert accepted.status_code == 200, accepted.json()
        result = accepted.json()
        assert_switch_result(result, raw, usable_refs, seq)
        rows.append((RUN_ID, event.event_id, seq, canonical_sha256(raw), raw, result))
        originals.append(result)
        old_refs = observations.copy()
        observations.update(current_and_basis_refs(RUN_ID, body["samples"]))
        [peer] = raw["observations"]
        observations.add((RUN_ID, peer["observation_id"], canonical_sha256(peer)))
        assert len(observations) == 6 + seq
        if seq == 2:
            assert {row[1] for row in observations - old_refs} == {replacement.observation_id}
        ledger = sequence_ledger(app, dry)
        assert ledger == (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, record["approval_hash"], graph_def)],
            [(RUN_ID, OWNER, graph.workflow_id, 1, "imported", payload, digest)],
            [(RUN_ID, OWNER, graph.workflow_id, 1, digest, payload, result["state"], seq, False)],
            rows,
            sorted(observations),
            (0, 0, 0, 0, 0),
        )
        updated = group_and_clock_ledgers(app, dry)
        heads, versions, pins, app_fx, commits, mode_fx = updated
        assert heads == [(GROUP.group_id, OWNER, 1, None)]
        assert versions == [(GROUP.group_id, 1, GROUP.checksum(), group_def)]
        assert pins == [(graph.workflow_id, 1, GROUP.group_id, 1)]
        assert app_fx == (0, 0) and mode_fx == (0, 0, 0)
        assert len(commits) == seq and commits[:-1] == extra[4]
        assert commits[-1][:3] == rows[-1][:3] and commits[-1][3] is not None
        extra = updated

    group_read = client.get(group_path, params={"version": 1})
    assert (group_read.status_code, group_read.json()) == (200, group_record)
    pinned = client.get(definition_path, params={"version": 1})
    assert (pinned.status_code, pinned.json()) == (200, record)
    detail = client.get(path + "/detail")
    assert detail.status_code == 200 and detail.headers["cache-control"] == "no-store"
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        record,
        originals[-1]["state"],
        originals[-1],
    )
    assert view["clock"]["status"] == "manual" and not view["committed_enrolled"]
    history = {"data": originals, "next_cursor": None}
    read = client.get(path + "/evaluations")
    assert (read.status_code, read.json()) == (200, history)

    imported = ledger[2][0][5]
    stored_graph = Graph.model_validate(imported["graph"])
    stored_group = StockGroup.model_validate(imported["groups"][0])
    prior = initial
    for _, _, _, _, raw, result in ledger[4]:
        rebuilt = evaluate(
            stored_graph,
            prior,
            Evaluation.model_validate(raw),
            {(stored_group.group_id, 1): stored_group},
        )
        assert rebuilt.model_dump(mode="json") == result
        prior = rebuilt.state
        retry = client.post(path + "/evaluate", json=raw)
        assert (retry.status_code, retry.json()) == (200, result)
    first_raw = rows[0][4]
    changed = {**first_raw, "observations": [{**first_raw["observations"][0], "value": "9"}]}
    conflict = client.post(path + "/evaluate", json=changed)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["message"] == "event idempotency payload mismatch"
    assert client.get(path + "/detail").json() == view
    assert client.get(path + "/evaluations").json() == history
    assert sequence_ledger(app, dry) == ledger and group_and_clock_ledgers(app, dry) == extra

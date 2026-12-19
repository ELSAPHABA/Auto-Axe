"""Ordinary authorized relative-Group quality boundary on disposable PostgreSQL 17."""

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


@pytest.mark.integration
def test_ordinary_group_comparison_rejects_only_cross_group_skew(sequence_owner):
    _assert_ordinary_group_comparison_boundary(sequence_owner, label="s215", skew_caps=(5, 5))


@pytest.mark.integration
@pytest.mark.parametrize(
    "skew_caps",
    [pytest.param((2, 7), id="left-stricter"), pytest.param((7, 2), id="right-stricter")],
)
def test_ordinary_group_comparison_uses_stricter_pinned_skew(sequence_owner, skew_caps):
    _assert_ordinary_group_comparison_boundary(sequence_owner, label="s237", skew_caps=skew_caps)


def _assert_ordinary_group_comparison_boundary(sequence_owner, *, label, skew_caps):
    client, app, dry = sequence_owner
    now = datetime(2026, 11, 27, 15, tzinfo=UTC)
    reference = now - timedelta(minutes=1)
    policies = {
        key: GroupPolicy(
            as_of=now,
            reference_at=reference,
            session_id="2026-11-27",
            max_age_seconds=20,
            max_skew_seconds=cap,
            min_count=2,
        )
        for key, cap in zip(("left", "right"), skew_caps, strict=True)
    }
    groups = {
        key: StockGroup.model_validate(
            {
                "group_id": f"{label}-{key}",
                "version": 1,
                "name": f"Skew fixture {key}",
                "members": [
                    {
                        "instrument_id": f"XNYS:{label.upper()}-{key}-{i}:equity",
                        "exchange": "XNYS",
                    }
                    for i in (2, 1)
                ],
            }
        )
        for key in policies
    }
    group_records, pins = {}, {}
    for key, group in groups.items():
        data = group.model_dump(mode="json")
        record = {"data": data, "checksum": group.checksum()}
        url = ROOT + "/groups/" + group.group_id
        saved = client.put(url, json={"expected_version": 0, "definition": data})
        assert (saved.status_code, saved.json()) == (200, record)
        pinned = client.get(url, params={"version": 1})
        assert (pinned.status_code, pinned.json()) == (200, record)
        group_records[key] = data
        pins[key] = {
            "group_id": group.group_id,
            "group_version": 1,
            "group_checksum": record["checksum"],
            "policy_checksum": policies[key].checksum(),
        }
    assert len({pin["policy_checksum"] for pin in pins.values()}) == len(set(skew_caps))

    graph = Graph.model_validate(
        {
            "workflow_id": f"{label}-compare",
            "workflow_version": 1,
            "name": "Comparable only within the merged skew limit",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                *(
                    node(
                        key,
                        "group_condition",
                        **pin,
                        metric="GROUP_AVG_RETURN",
                        threshold="0",
                        freshness_seconds=20,
                    )
                    for key, pin in pins.items()
                ),
                node(
                    "relative",
                    "group_comparison",
                    **pins["left"],
                    benchmark=pins["right"],
                    metric="GROUP_AVG_RETURN",
                    threshold="1",
                    freshness_seconds=20,
                ),
                *(node(f"{key}-out", "condition_result") for key in (*pins, "relative")),
            ],
            "edges": [edge(key, f"{key}-out") for key in (*pins, "relative")],
        }
    )
    record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
    saved = client.put(
        ROOT + "/workflows/" + graph.workflow_id,
        json={"expected_version": 0, "definition": record["data"]},
    )
    assert (saved.status_code, saved.json()) == (200, record)
    payload = {"graph": record["data"], "groups": list(group_records.values()), "children": []}
    digest = canonical_sha256(payload)

    imports, runs, evaluations, observations, reads = [], [], [], [], []
    sections = {"baseline", "baseline_id", "baseline_at", "baseline_available_at"}
    limit_ms = min(skew_caps) * 1000
    for lane, skew in (("equal", limit_ms), ("over", limit_ms + 1)):
        run_id = f"{label}-{lane}"
        path = ROOT + "/dry-runs/" + run_id
        response = client.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "approval_hash": record["approval_hash"],
            },
        )
        assert (response.status_code, response.json()) == (
            200,
            RunState(run_id=run_id).model_dump(mode="json"),
        )

        left_at = now - timedelta(seconds=1)
        stamps = {
            "left": left_at,
            "right": left_at - timedelta(milliseconds=skew),
        }
        assert stamps["left"] - stamps["right"] == timedelta(milliseconds=skew)
        assert all(in_regular_session(t, XNYS_VERSION) for t in (reference, now, *stamps.values()))
        assert all(timedelta(0) < now - t < timedelta(seconds=20) for t in stamps.values())
        frames, refs, watermarks = [], {}, {}
        for key, group in groups.items():
            policy = policies[key]
            available_at = now - timedelta(milliseconds=500 if key == "left" else limit_ms + 500)
            samples = tuple(
                PriceSample(
                    instrument_id=member.instrument_id,
                    observation_id=f"{label}-{key}-current-{i}",
                    baseline_id=f"{label}-{key}-baseline-{i}",
                    price="101" if key == "left" else "100",
                    baseline="100",
                    source_event_at=stamps[key],
                    available_at=available_at,
                    baseline_at=reference,
                    baseline_available_at=reference + timedelta(milliseconds=200),
                    session_id=policy.session_id,
                    adjustment=policy.adjustment,
                    quality="fixture",
                )
                for i, member in enumerate(group.members, 1)
            )
            assert {sample.source_event_at for sample in samples} == {stamps[key]}
            assert reference < stamps[key] <= available_at <= now
            frame = GroupFrame(group_id=group.group_id, version=1, policy=policy, samples=samples)
            frames.append(frame)
            body = frame.model_dump(mode="json")
            refs_by_member = {
                s["instrument_id"]: [s["observation_id"], s["baseline_id"]] for s in body["samples"]
            }
            refs[key] = [ref for member in sorted(refs_by_member) for ref in refs_by_member[member]]
            for sample in body["samples"]:
                basis = {k: v for k, v in sample.items() if k in sections}
                basis["instrument_id"], basis["adjustment"] = (
                    sample["instrument_id"],
                    sample["adjustment"],
                )
                current = {k: v for k, v in sample.items() if k not in sections}
                observations.extend(
                    (
                        (run_id, sample["observation_id"], canonical_sha256(current)),
                        (run_id, sample["baseline_id"], canonical_sha256(basis)),
                    )
                )
                mark = canonical_sha256(["group", group.group_id, 1, sample["instrument_id"]])
                watermarks[mark] = [sample["source_event_at"], sample["observation_id"]]

            # Independent owner preview proves each entire group is eligible at this same cut.
            preview = client.post(
                ROOT + "/groups/" + group.group_id + "/aggregate",
                json={k: v for k, v in body.items() if k != "group_id"},
            )
            assert preview.status_code == 200, preview.json()
            view = preview.json()
            assert (view["quality"], view["reason"], view["excluded"]) == ("fixture", None, {})
            assert (view["valid_count"], view["total_count"], view["coverage"]) == (2, 2, "100")
            assert view["weight_coverage"] == "100"
            assert view["policy"] == body["policy"]
            assert view["policy_checksum"] == pins[key]["policy_checksum"]
            assert (
                view["group_checksum"] == group.checksum() and view["input_refs"] == refs_by_member
            )
            assert view["source_times"] == {
                s["instrument_id"]: s["source_event_at"] for s in body["samples"]
            }
            assert view["metrics"]["GROUP_AVG_RETURN"] == ("1" if key == "left" else "0")

        event = Evaluation(event_id=f"{label}-cut", evaluation_at=now, groups=frames)
        raw = event.model_dump(mode="json")
        response = client.post(path + "/evaluate", json=raw)
        assert response.status_code == 200, response.json()
        result = response.json()
        state, nodes = result["state"], result["nodes"]
        assert (state["run_id"], state["evaluation_seq"], state["evaluation_at"]) == (
            run_id,
            1,
            raw["evaluation_at"],
        )
        assert state["watermarks"] == watermarks and state["reset_epoch"] == 0
        assert not state["stopped"] and not state["emitted"] and not state["pending"]
        assert result["new_intents"] == result["refresh_requests"] == []
        for key, value in (("left", "1"), ("right", "0")):
            node_ = nodes[key]
            assert (node_["raw"], node_["effective"], node_["value"], node_["input_refs"]) == (
                "TRUE",
                "TRUE",
                value,
                refs[key],
            )
            out = nodes[f"{key}-out"]
            assert (out["effective"], out["input_refs"]) == ("TRUE", refs[key])
        comparable = lane == "equal"
        truth = "TRUE" if comparable else "UNKNOWN"
        accepted = refs["left"] + refs["right"] if comparable else []
        relative = nodes["relative"]
        assert (
            relative["raw"],
            relative["effective"],
            relative["reason"],
            relative["value"],
            relative["input_refs"],
        ) == (
            truth,
            truth,
            "evaluated" if comparable else "invalid_input",
            "1" if comparable else None,
            accepted,
        )
        out = nodes["relative-out"]
        assert (out["raw"], out["effective"], out["input_refs"]) == (truth, truth, accepted)
        assert result["source_quality_ok"] is comparable
        detail = client.get(path + "/detail")
        assert detail.status_code == 200 and detail.headers["Cache-Control"] == "no-store"
        assert detail.json()["definition"] == record and detail.json()["state"] == state
        assert detail.json()["latest"] == result and detail.json()["clock"]["status"] == "manual"
        page = client.get(path + "/evaluations")
        assert (page.status_code, page.json()) == (200, {"data": [result], "next_cursor": None})
        reads.append((path, detail.json(), page.json()))
        imports.append((run_id, OWNER, graph.workflow_id, 1, "imported", payload, digest))
        runs.append((run_id, OWNER, graph.workflow_id, 1, digest, payload, state, 1, False))
        evaluations.append((run_id, event.event_id, 1, canonical_sha256(raw), raw, result))

    equal, over = (row[4] for row in evaluations)
    old_right, new_right = equal["groups"][1], over["groups"][1]
    moved = [
        {**old, "source_event_at": new["source_event_at"]}
        for old, new in zip(old_right["samples"], new_right["samples"], strict=True)
    ]
    assert {**equal, "groups": [equal["groups"][0], {**old_right, "samples": moved}]} == over
    raw_by_run = [
        {ident: hash_ for rid, ident, hash_ in observations if rid == run_id} for run_id, *_ in runs
    ]
    assert set(raw_by_run[0]) == set(raw_by_run[1]) and len(raw_by_run[0]) == 8
    assert {k for k, v in raw_by_run[0].items() if raw_by_run[1][k] != v} == {
        s["observation_id"] for s in new_right["samples"]
    }
    ledger = sequence_ledger(app, dry)
    assert ledger == (
        [(graph.workflow_id, OWNER, 1)],
        [(graph.workflow_id, 1, record["approval_hash"], record["data"])],
        imports,
        runs,
        evaluations,
        sorted(observations),
        (0, 0, 0, 0, 0),
    )

    def supplemental():
        with psycopg.connect(app) as conn:
            stock_groups = conn.execute(
                "SELECT group_id,owner_ref,latest_version FROM control.stock_groups "
                "ORDER BY group_id"
            ).fetchall()
            versions = conn.execute(
                "SELECT group_id,version,checksum,definition FROM control.stock_group_versions "
                "ORDER BY group_id,version"
            ).fetchall()
            refs = conn.execute(
                "SELECT workflow_id,workflow_version,group_id,group_version "
                "FROM control.group_references ORDER BY group_id"
            ).fetchall()
        with psycopg.connect(dry) as conn:
            committed = conn.execute(
                "SELECT run_id,committed_at FROM workflow.evaluations "
                "ORDER BY run_id,evaluation_seq"
            ).fetchall()
            effects = conn.execute(
                "SELECT (SELECT count(*) FROM workflow.worker_pool),"
                "(SELECT count(*) FROM workflow.refresh_snapshots),"
                "(SELECT count(*) FROM workflow.market_captures)"
            ).fetchone()
        return stock_groups, versions, refs, committed, effects

    extra = supplemental()
    assert extra[:3] == (
        [(g.group_id, OWNER, 1) for g in groups.values()],
        [(g.group_id, 1, g.checksum(), group_records[k]) for k, g in groups.items()],
        [(graph.workflow_id, 1, g.group_id, 1) for g in groups.values()],
    )
    assert len(extra[3]) == 2 and all(at is not None for _, at in extra[3])
    assert extra[4] == (0, 0, 0)
    for run_id, _, _, _, raw, result in evaluations:
        retry = client.post(ROOT + "/dry-runs/" + run_id + "/evaluate", json=raw)
        assert (retry.status_code, retry.json()) == (200, result)
    conflict = client.post(ROOT + f"/dry-runs/{label}-over/evaluate", json=equal)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["message"] == "event idempotency payload mismatch"
    for path, detail, page in reads:
        assert client.get(path + "/detail").json() == detail
        assert client.get(path + "/evaluations").json() == page
    assert sequence_ledger(app, dry) == ledger and supplemental() == extra

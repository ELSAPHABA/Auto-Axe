"""Signed scalar decimal authoring and exact ordinary evaluation of the saved pin."""

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_workflow_align_save_browser import observe_parent
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_member_quorum_db import group_and_clock_ledgers
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import Evaluation, Graph, NodeResult, Observation, RunState, Truth
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE

T = datetime(2026, 11, 27, 15, tzinfo=UTC)
LOWER = "1.00000000000000000002"
UPPER = "1.00000000000000000004"
SERIES = "s269-fixture-decimal"
RUN = "s269-ordinary"


def definitions():
    v1 = Graph.model_validate(
        {
            "workflow_id": "s269-decimal-between",
            "workflow_version": 1,
            "name": "S269 exact decimal interval",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "signal",
                    "indicator",
                    series_id=SERIES,
                    unit="index",
                    operator="GTE",
                    threshold="1",
                    trigger="level",
                    freshness_seconds=30,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "out")],
            "presentation": {"signal": {"x": 50, "y": 140}, "out": {"x": 365, "y": 140}},
        }
    )
    body = v1.model_dump(mode="json")
    signal, output = body["nodes"]
    config = {**signal["config"], "operator": "BETWEEN", "threshold": LOWER, "upper": UPPER}
    v2 = Graph.model_validate(
        {
            **body,
            "workflow_version": 2,
            "nodes": [{**signal, "config": config}, output],
        }
    )
    return v1, v2


def assert_exact_interval_evaluations(owner, rows, app_dsn, mode_dsn, saved, original, after_save):
    # The version and approval below are from exact authenticated readback of the native save.
    workflow = saved["data"]
    approval = saved["approval_hash"]
    id_ = workflow["workflow_id"]
    pin = {"graph": workflow, "children": [], "groups": []}
    digest = canonical_sha256(pin)
    path = ROOT + "/dry-runs/" + RUN
    start = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": id_,
            "workflow_version": workflow["workflow_version"],
            "approval_hash": approval,
        },
    )
    assert (start.status_code, start.json()) == (200, RunState(run_id=RUN).model_dump(mode="json"))

    cases = (
        ("1.00000000000000000001", Truth.FALSE),
        (LOWER, Truth.TRUE),
        (UPPER, Truth.TRUE),
        ("1.00000000000000000005", Truth.FALSE),
    )
    evaluations, observations, results, commits = [], [], [], []
    for seq, (value, truth) in enumerate(cases, 1):
        stamp = T + timedelta(seconds=seq - 1)
        assert in_regular_session(stamp, XNYS_VERSION)
        ref = f"s269-original-{seq}"
        event = Evaluation(
            event_id=f"s269-e{seq}",
            evaluation_at=stamp,
            observations=(
                Observation(
                    series_id=SERIES,
                    observation_id=ref,
                    unit="index",
                    value=value,
                    source_event_at=stamp,
                    available_at=stamp,
                    quality="fixture",
                ),
            ),
        )
        raw = event.model_dump(mode="json")
        [original_sample] = raw["observations"]
        assert original_sample["value"] == value
        evaluation = owner.post(path + "/evaluate", json=raw)
        assert (evaluation.status_code, evaluation.headers["cache-control"]) == (200, "no-store")
        result = evaluation.json()
        state = result["state"]
        assert (
            state["run_id"],
            state["evaluation_seq"],
            state["evaluation_at"],
            state["reset_epoch"],
            state["stopped"],
        ) == (RUN, seq, raw["evaluation_at"], 0, False)
        assert not any(
            state.get(k)
            for k in ("children", "pending", "emitted", "refresh_attempted", "action_activations")
        )
        assert result["source_quality_ok"] is True
        assert result["new_intents"] == result["refresh_requests"] == []
        assert result["nodes"] == {
            "signal": NodeResult(
                raw=truth, effective=truth, reason="evaluated", value=value, input_refs=(ref,)
            ).model_dump(mode="json"),
            "out": NodeResult(
                raw=truth, effective=truth, reason="condition_result", input_refs=(ref,)
            ).model_dump(mode="json"),
        }
        assert set(state["memory"]) == {"signal"}
        memory = state["memory"]["signal"]
        assert (
            memory["last_raw"],
            memory["last_value"],
            memory["last_ref"],
            memory["baseline"],
        ) == (truth, value, canonical_sha256([ref]), cases[0][0])
        assert state["watermarks"] == {
            canonical_sha256(["series", SERIES]): [original_sample["source_event_at"], ref]
        }

        results.append(result)
        evaluations.append((RUN, event.event_id, seq, canonical_sha256(raw), raw, result))
        observations.append((RUN, ref, canonical_sha256(original_sample)))
        durable = sequence_ledger(app_dsn, mode_dsn)
        assert durable == (
            [(id_, OWNER, 2)],
            [(id_, 1, original["approval_hash"], original["data"]), (id_, 2, approval, workflow)],
            [(RUN, OWNER, id_, 2, "imported", pin, digest)],
            [(RUN, OWNER, id_, 2, digest, pin, state, seq, False)],
            evaluations,
            observations,
            (0, 0, 0, 0, 0),
        )
        aux = group_and_clock_ledgers(app_dsn, mode_dsn)
        assert aux[:4] == ([], [], [], (0, 0)) and aux[5] == (0, 0, 0)
        assert aux[4][:-1] == commits and len(aux[4]) == seq
        assert aux[4][-1][:3] == evaluations[-1][:3] and aux[4][-1][3] is not None
        commits = aux[4]

    after_eval = rows()
    app, mode = after_eval
    assert all(app[k] == after_save[0][k] for k in app if k != "run_imports")
    assert len(app["run_imports"]) == 1
    assert {k: len(v) for k, v in mode.items() if v} == {
        "runs": 1,
        "evaluations": 4,
        "observation_refs": 4,
    }
    detail = owner.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    detail_view = detail.json()
    assert (detail_view["definition"], detail_view["state"], detail_view["latest"]) == (
        saved,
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
    for _, _, _, _, raw, result in evaluations:
        replay = owner.post(path + "/evaluate", json=raw)
        assert (replay.status_code, replay.headers["cache-control"], replay.json()) == (
            200,
            "no-store",
            result,
        )
    assert owner.get(path + "/detail").content == detail.content
    assert owner.get(path + "/evaluations").content == history.content
    assert sequence_ledger(app_dsn, mode_dsn) == durable
    assert group_and_clock_ledgers(app_dsn, mode_dsn) == aux
    assert rows() == after_eval


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_decimal_between_roundtrip_and_ordinary_boundaries(
    sequence_owner, monkeypatch, tmp_path
):
    owner, app_dsn, mode_dsn = sequence_owner
    v1, v2 = definitions()
    original, expected = (
        {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
        for graph in (v1, v2)
    )
    assert original["approval_hash"] != expected["approval_hash"]
    endpoint = ROOT + "/workflows/" + v1.workflow_id
    seeded = owner.put(endpoint, json={"expected_version": 0, "definition": original["data"]})
    assert (seeded.status_code, seeded.json()) == (200, original)

    def rows():
        return typed_roundtrip_rows(app_dsn, mode_dsn)

    before = rows()
    old_app, old_mode = before
    assert {key for key, value in old_app.items() if value} == {"workflows", "workflow_versions"}
    assert not any(old_mode.values())
    [old_head] = old_app["workflows"]
    [old_version] = old_app["workflow_versions"]
    assert (
        old_head["workflow_id"],
        old_head["owner_ref"],
        old_head["latest_version"],
        old_head["retired_at"],
    ) == (v1.workflow_id, OWNER, 1, None)
    assert (old_version["definition"], old_version["checksum"]) == (
        original["data"],
        original["approval_hash"],
    )
    replies = []

    def probe(app):
        return observe_parent(app, endpoint, rows, replies)

    web = Path(__file__).resolve().parents[3] / "apps/web"
    owner_origin = owner.headers["Origin"]
    assert os.getenv("AUTOAXE_PUBLIC_ORIGIN") == owner_origin
    try:
        # Only the native server has the distinct fixture TLS origin.
        with (
            monkeypatch.context() as native_scope,
            fixture_https(native_scope, tmp_path, web / "dist", wrap_app=probe) as (origin, spki),
        ):
            assert os.getenv("AUTOAXE_PUBLIC_ORIGIN") == origin != owner_origin
            native = subprocess.run(
                ["node", "tests/strategy-decimal-between-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        "origin": origin,
                        "spki": spki,
                        "sid": owner.cookies.get(SESSION_COOKIE),
                        "csrf": owner.cookies.get(CSRF_COOKIE),
                        "original": original,
                        "expected": expected,
                    }
                ),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
                check=False,
            )
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr or ""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        stages = [line for line in stderr.splitlines() if line.startswith("s269: ")]
        pytest.fail(
            f"Native timeout at {exc.timeout}s; stages={stages}, replies={[r[:2] for r in replies]}"
        )
    if native.returncode:
        first = "\n".join(native.stderr.splitlines()[:28])
        pytest.fail(
            f"Native exit {native.returncode}; replies={[r[:2] for r in replies]}\n{first}",
            pytrace=False,
        )

    assert os.getenv("AUTOAXE_PUBLIC_ORIGIN") == owner_origin
    observed = json.loads(native.stdout)
    assert json.loads(observed["local"]) == {**expected["data"], "workflow_version": 1}
    assert json.loads(observed["reopened"]) == expected["data"]
    assert observed["saveRequest"] == {"expected_version": 1, "definition": expected["data"]}

    after_save = rows()
    app, mode = after_save
    assert mode == old_mode
    assert app["workflows"] == [{**old_head, "latest_version": 2}]
    assert all(app[k] == old_app[k] for k in app.keys() - {"workflows", "workflow_versions"})
    [new_version] = [r for r in app["workflow_versions"] if r != old_version]
    assert old_version in app["workflow_versions"]
    assert new_version == {
        "workflow_id": v1.workflow_id,
        "version": 2,
        "definition": expected["data"],
        "checksum": expected["approval_hash"],
        "created_at": new_version["created_at"],
    }
    assert new_version["created_at"] is not None
    table = (
        ("checkpoint", original, before, before),
        ("save", expected, before, after_save),
        ("exactV2", expected, after_save, after_save),
    )
    request_ids = set()
    for (kind, status, headers, body, entry, exit_), (key, record, pre, post) in zip(
        replies, table, strict=True
    ):
        wire = observed["wire"][key]
        request_ids.add(wire["id"])
        assert (kind, status, headers[b"cache-control"], headers[b"x-request-id"]) == (
            key,
            200,
            b"no-store",
            wire["id"].encode("ascii"),
        )
        assert body.decode("utf-8") == wire["body"] and json.loads(body) == record
        assert (entry, exit_) == (pre, post)
    assert len(request_ids) == 3

    old = owner.get(endpoint, params={"version": 1})
    exact = owner.get(endpoint, params={"version": 2})
    saved = json.loads(observed["wire"]["save"]["body"])
    assert (old.status_code, old.headers["cache-control"], old.json()) == (
        200,
        "no-store",
        original,
    )
    assert (exact.status_code, exact.headers["cache-control"], exact.json()) == (
        200,
        "no-store",
        saved,
    )
    assert saved == expected and rows() == after_save
    assert_exact_interval_evaluations(
        owner, rows, app_dsn, mode_dsn, exact.json(), original, after_save
    )

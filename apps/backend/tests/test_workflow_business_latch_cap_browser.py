"""A signed two-session Latch definition respects an earlier ordinary cycle cutoff."""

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
from autoaxe.domain.workflow_calendar import (
    XNYS_VERSION,
    Cycle,
    bounds,
    business_expiry,
    in_regular_session,
    new_cycle,
)
from autoaxe.domain.workflow_core import (
    Evaluation,
    EvaluationResult,
    Graph,
    NodeResult,
    Observation,
    RunState,
    Truth,
)
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE

FRI_OPEN = datetime(2026, 11, 27, 14, 30, tzinfo=UTC)
FRI_CLOSE = datetime(2026, 11, 27, 18, tzinfo=UTC)
MON_OPEN = datetime(2026, 11, 30, 14, 30, tzinfo=UTC)
MON_CLOSE = datetime(2026, 11, 30, 21, tzinfo=UTC)
HIT_AT = FRI_CLOSE - timedelta(seconds=10)
SERIES = "s272-fixture-level"
RUN = "s272-business-cap"


def definitions():
    v1 = Graph.model_validate(
        {
            "workflow_id": "s272-business-latch",
            "workflow_version": 1,
            "name": "S272 Business Latch cycle cap",
            "reset_policy": {"calendar_version": XNYS_VERSION, "business_days": 1},
            "nodes": [
                node(
                    "signal",
                    "indicator",
                    series_id=SERIES,
                    unit="index",
                    threshold="10",
                    trigger="level",
                    freshness_seconds=30,
                ),
                node("hold", "latch", hits=1, expires_seconds=60),
                node("out", "condition_result"),
            ],
            "edges": [edge("signal", "hold"), edge("hold", "out")],
            "presentation": {
                "signal": {"x": 45, "y": 160},
                "hold": {"x": 320, "y": 160},
                "out": {"x": 610, "y": 160},
            },
        }
    )
    data = v1.model_dump(mode="json")
    signal, hold, out = data["nodes"]
    config = {"hits": 1, "expires_seconds": None, "expires_business_days": 2}
    v2 = Graph.model_validate(
        {**data, "workflow_version": 2, "nodes": [signal, {**hold, "config": config}, out]}
    )
    return v1, v2


def assert_ordinary_cap(owner, rows, app_dsn, mode_dsn, saved, original, after_save):
    assert bounds(FRI_OPEN.date(), XNYS_VERSION) == (FRI_OPEN, FRI_CLOSE)
    assert bounds(MON_OPEN.date(), XNYS_VERSION) == (MON_OPEN, MON_CLOSE)
    fri_cycle = Cycle(first_open=FRI_OPEN, last_close=FRI_CLOSE)
    mon_cycle = Cycle(first_open=MON_OPEN, last_close=MON_CLOSE)
    uncapped = new_cycle(HIT_AT, 2, XNYS_VERSION)
    assert uncapped == Cycle(first_open=FRI_OPEN, last_close=MON_CLOSE)
    assert business_expiry(HIT_AT, 2, XNYS_VERSION, uncapped) == MON_CLOSE
    assert business_expiry(HIT_AT, 2, XNYS_VERSION, fri_cycle) == FRI_CLOSE

    graph = saved["data"]
    approval = saved["approval_hash"]
    id_ = graph["workflow_id"]
    assert graph["reset_policy"]["business_days"] == 1
    assert graph["nodes"][1]["config"] == {
        "hits": 1,
        "expires_seconds": None,
        "expires_business_days": 2,
    }
    pin = {"graph": graph, "children": [], "groups": []}
    digest = canonical_sha256(pin)
    path = ROOT + "/dry-runs/" + RUN
    start = owner.post(
        ROOT + "/dry-runs",
        json={
            "run_id": RUN,
            "workflow_id": id_,
            "workflow_version": graph["workflow_version"],
            "approval_hash": approval,
        },
    )
    assert (start.status_code, start.json()) == (200, RunState(run_id=RUN).model_dump(mode="json"))

    cuts = (
        (HIT_AT, "11"),
        (FRI_CLOSE - timedelta(milliseconds=1), "9"),
        (FRI_CLOSE, None),
        (MON_OPEN, "9"),
    )
    evaluations, observations, results, commits = [], [], [], []
    mark = canonical_sha256(["series", SERIES])
    for seq, (at, value) in enumerate(cuts, 1):
        closed = value is None
        friday = seq <= 2
        held = friday
        assert in_regular_session(at, XNYS_VERSION) is not closed
        ref = f"s272-original-{seq}"
        inputs = (
            ()
            if closed
            else (
                Observation(
                    series_id=SERIES,
                    observation_id=ref,
                    unit="index",
                    value=value,
                    source_event_at=at,
                    available_at=at,
                    quality="fixture",
                ),
            )
        )
        raw = Evaluation(event_id=f"s272-e{seq}", evaluation_at=at, observations=inputs).model_dump(
            mode="json"
        )
        reply = owner.post(path + "/evaluate", json=raw)
        assert (reply.status_code, reply.headers["cache-control"]) == (200, "no-store")
        result = reply.json()
        actual = EvaluationResult.model_validate(result)
        state = actual.state
        assert (state.run_id, state.evaluation_seq, state.evaluation_at, state.reset_epoch) == (
            RUN,
            seq,
            at,
            0 if friday else 1,
        )
        assert state.cycle == (fri_cycle if friday else mon_cycle)
        assert not any(
            (
                state.children,
                state.stopped,
                state.pending,
                state.emitted,
                state.refresh_attempted,
                state.action_activations,
            )
        )
        assert not actual.new_intents and not actual.refresh_requests
        assert actual.source_quality_ok is not closed
        if closed:
            # Root transition is evaluated before the Latch at the half-open session close.
            assert not state.memory and not state.watermarks and raw["observations"] == []
            unevaluated = NodeResult(
                raw=Truth.UNEVALUATED, effective=Truth.UNEVALUATED, reason="outside_regular_session"
            )
            assert actual.nodes == dict.fromkeys(("signal", "hold", "out"), unevaluated)
        else:
            raw_truth = Truth.TRUE if seq == 1 else Truth.FALSE
            effective = Truth.TRUE if held else Truth.FALSE
            refs = (ref,)
            assert actual.nodes == {
                "signal": NodeResult(
                    raw=raw_truth,
                    effective=raw_truth,
                    reason="evaluated",
                    value=value,
                    input_refs=refs,
                ),
                "hold": NodeResult(
                    raw=raw_truth,
                    effective=effective,
                    reason="latched",
                    hits=int(held),
                    input_refs=refs,
                ),
                "out": NodeResult(
                    raw=effective, effective=effective, reason="condition_result", input_refs=refs
                ),
            }
            assert set(state.memory) == {"signal", "hold"}
            assert state.memory["signal"].baseline == ("11" if friday else "9")
            hold = state.memory["hold"]
            assert (hold.hits, hold.expires, hold.armed, hold.last_ref) == (
                int(held),
                FRI_CLOSE if held else None,
                seq != 1,
                canonical_sha256(["s272-original-1"]) if held else None,
            )
            assert state.watermarks == {mark: (at, ref)}
            observations.append((RUN, ref, canonical_sha256(raw["observations"][0])))

        results.append(result)
        evaluations.append((RUN, raw["event_id"], seq, canonical_sha256(raw), raw, result))
        durable = sequence_ledger(app_dsn, mode_dsn)
        assert durable == (
            [(id_, OWNER, 2)],
            [(id_, 1, original["approval_hash"], original["data"]), (id_, 2, approval, graph)],
            [(RUN, OWNER, id_, 2, "imported", pin, digest)],
            [(RUN, OWNER, id_, 2, digest, pin, result["state"], seq, False)],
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
        "observation_refs": 3,
    }
    detail = owner.get(path + "/detail")
    assert (detail.status_code, detail.headers["cache-control"]) == (200, "no-store")
    view = detail.json()
    assert (view["definition"], view["state"], view["latest"]) == (
        saved,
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
def test_signed_business_latch_authoring_and_ordinary_one_session_cap(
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
        with (
            monkeypatch.context() as native_scope,
            fixture_https(native_scope, tmp_path, web / "dist", wrap_app=probe) as (origin, spki),
        ):
            assert os.getenv("AUTOAXE_PUBLIC_ORIGIN") == origin != owner_origin
            native = subprocess.run(
                ["node", "tests/strategy-business-latch-cap-real.mjs"],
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
        stages = [line for line in stderr.splitlines() if line.startswith("s272: ")]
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

    # The native browser process has ended; the separate ordinary owner lane evaluates.
    retained = owner.get(endpoint, params={"version": 1})
    exact = owner.get(endpoint, params={"version": 2})
    saved = json.loads(observed["wire"]["save"]["body"])
    assert (retained.status_code, retained.headers["cache-control"], retained.json()) == (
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
    assert_ordinary_cap(owner, rows, app_dsn, mode_dsn, exact.json(), original, after_save)

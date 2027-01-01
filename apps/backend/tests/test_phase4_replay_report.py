"""S69: aggregate export of a genuinely completed pinned synthetic replay.

The S16 oracle is evaluated from the original fixture inputs, separately from
stored request decode and report generation. PG17 integration uses S67's local
disposable fixture with no caller-supplied DSN or image pull.
"""

import json
import os
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
import test_phase4_replay_branch_join as branch
import test_phase4_replay_fork_join_modes as fork
import test_phase4_replay_switch_priority as switch
from test_phase4_replay_jobs import CUTS, OTHER, OWNER, ROWS, digest, original_prefix, pack
from test_phase4_replay_jobs import pg17 as _shared_pg17
from test_phase4_replay_runner import DSN, DSN_ENV, _env, _seed, _state
from test_phase4_workflow_replay_checkpoint import SCOPE, _sequence_graph

from autoaxe.application import synthetic_replay_report as report
from autoaxe.domain.replay_job_request import encode_replay_job_request
from autoaxe.domain.workflow_replay import (
    build_workflow_replay_checkpoint,
    replay_workflow_conditions,
)
from autoaxe.entrypoints import synthetic_replay_report_cli as cli
from autoaxe.infrastructure import jobs as generic_jobs
from autoaxe.infrastructure import replay_jobs as jobs

pg17 = _shared_pg17
MODULE = "autoaxe.entrypoints.synthetic_replay_report_cli"
JID = str(uuid4())
PIN = digest(pack())
CHECKPOINT = original_prefix(len(CUTS)).sha256
ARGS = [
    "--owner",
    OWNER,
    "--job-id",
    JID,
    "--request-sha256",
    PIN,
    "--checkpoint-sha256",
    CHECKPOINT,
]
TRUTH = ("TRUE", "FALSE", "UNKNOWN", "SKIPPED", "UNEVALUATED")


@pytest.fixture
def fixture_env(monkeypatch):
    for key in list(os.environ):
        if key.upper().startswith(("AUTOAXE_", "PG")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv(DSN_ENV, DSN)


@pytest.fixture
def block_db(monkeypatch):
    attempted = []

    def forbidden(*args, **kwargs):
        attempted.append(True)
        raise AssertionError("invalid export entered the database")

    monkeypatch.setattr(psycopg, "connect", forbidden)
    yield
    assert not attempted


def _error(capsys, args):
    assert cli.main(args) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip()
    for secret in (OWNER, JID, PIN, CHECKPOINT, DSN, "PRIVATE_BAD", "Traceback"):
        assert secret not in captured.err


@pytest.mark.parametrize(
    "args",
    [
        [],
        ARGS[:-2],
        ARGS[2:],
        ARGS[:2] + ARGS[4:],
        ARGS[:4] + ARGS[6:],
        [*ARGS, "--checkpoint-sha256", "f" * 64],
        [*ARGS, "--checkpoint-sha256=" + CHECKPOINT],
        [*ARGS, "--request-sha256", PIN],
        [*ARGS, "--owner", "PRIVATE_BAD"],
        [*ARGS, "--job-id", str(uuid4())],
        [*ARGS, "--dsn", "PRIVATE_BAD"],
        [*ARGS, "--output", "PRIVATE_BAD"],
        [*ARGS, "PRIVATE_BAD"],
        ["--own", *ARGS[1:]],
        [*ARGS[:-1], CHECKPOINT.upper()],
        [*ARGS[:-1], CHECKPOINT[:-1]],
        [*ARGS[:-1], "g" * 64],
        [*ARGS[:-1], "PRIVATE_BAD"],
        [*ARGS[:5], "PRIVATE_BAD", *ARGS[6:]],
        [*ARGS[:3], "PRIVATE_BAD", *ARGS[4:]],
        [ARGS[0], " ", *ARGS[2:]],
        [ARGS[0], "x" * 129, *ARGS[2:]],
    ],
)
def test_export_requires_each_exact_target_and_external_pin_once(
    fixture_env, block_db, capsys, args
):
    _error(capsys, args)


@pytest.mark.parametrize(
    "new_dsn",
    [
        None,
        "",
        DSN.replace("password=private-dummy-never-connect", ""),
        DSN.replace("127.0.0.1", "example.invalid"),
        DSN.replace("127.0.0.1", "localhost"),
        DSN.replace("127.0.0.1", "127.0.0.1,example.invalid"),
        DSN.replace("user=autoaxe_backtest_runtime", "user=postgres"),
        DSN.replace("dbname=autoaxe_backtest", "dbname=autoaxe_app"),
        DSN.replace("port=54321 ", ""),
        DSN + " hostaddr=192.0.2.1",
        DSN + " options='-c role=postgres'",
        DSN + " service=PRIVATE_BAD",
    ],
)
def test_export_uses_same_explicit_fixture_dsn_no_fallback(
    fixture_env, block_db, capsys, monkeypatch, new_dsn
):
    if new_dsn is None:
        monkeypatch.delenv(DSN_ENV)
    else:
        monkeypatch.setenv(DSN_ENV, new_dsn)
    monkeypatch.setenv("DATABASE_URL", DSN)
    _error(capsys, ARGS)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("AUTOAXE_DISPOSABLE_DB", "false"),
        ("AUTOAXE_ENVIRONMENT", "production"),
        ("AUTOAXE_LIVE_ENABLED", "true"),
        ("AUTOAXE_EXTERNAL_MCP_ENABLED", "true"),
        ("PGHOSTADDR", "PRIVATE_BAD"),
        ("PGOPTIONS", "PRIVATE_BAD"),
        ("PGSERVICE", "PRIVATE_BAD"),
    ],
)
def test_export_denies_unapproved_scope_or_ambient_connection_override(
    fixture_env, block_db, capsys, monkeypatch, key, value
):
    monkeypatch.setenv(key, value)
    _error(capsys, ARGS)


def test_actual_error_before_read_is_redacted_no_export_text(fixture_env, capsys, monkeypatch):
    calls = []

    def broken(*args, **kwargs):
        calls.append(1)
        raise psycopg.OperationalError("PRIVATE_BAD " + DSN)

    monkeypatch.setattr(psycopg, "connect", broken)
    _error(capsys, ARGS)
    assert calls == [1]


@pytest.mark.parametrize(
    "alter",
    [
        {"owner": ""},
        {"owner": " "},
        {"owner": "x" * 129},
        {"job_id": "not-uuid"},
        {"request_sha256": PIN.upper()},
        {"checkpoint_sha256": CHECKPOINT.upper()},
        {"checkpoint_sha256": "0" * 63},
        {"checkpoint_sha256": None},
        {"checkpoint_sha256": True},
    ],
)
def test_application_validation_before_connection_factory(fixture_env, alter):
    def never():
        pytest.fail("invalid report entered connection factory")

    args = {
        "owner": OWNER,
        "job_id": JID,
        "request_sha256": PIN,
        "checkpoint_sha256": CHECKPOINT,
    } | alter
    with pytest.raises((ValueError, PermissionError)):
        report.export_completed_replay_report(never, **args)


def _json(item):
    return json.dumps(
        item, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _expected(graph, rows, cuts, scope, body, checkpoint):
    # Each terminal's *effective* truth, each admitted cut, not latest/final
    # truth or a Boolean shortcut over all potentially different terminals.
    frames = replay_workflow_conditions(graph, rows=rows, cutoffs=cuts, **scope)
    terminal_ids = tuple(
        node.node_id for node in graph.nodes if node.node_type == "condition_result"
    )
    counter = Counter({t: 0 for t in TRUTH})
    for frame in frames:
        for terminal_id in terminal_ids:
            counter[frame.result.nodes[terminal_id].effective.value] += 1
    offered = sum(f.observation_id is not None for f in frames)
    quality = sum(f.result.source_quality_ok for f in frames)
    n = len(cuts)
    assert sum(counter.values()) == n * len(terminal_ids)
    result = {
        "format_version": "synthetic-replay-report-v1",
        "scope": "SYNTHETIC_CONDITION_REPLAY",
        "external_order_allowed": False,
        "request_sha256": digest(body),
        "checkpoint_sha256": checkpoint.sha256,
        "cut_count": n,
        "condition_result_count": len(terminal_ids),
        "offered_cut_count": offered,
        "missing_offer_cut_count": n - offered,
        "source_quality_ok_cut_count": quality,
        "source_quality_not_ok_cut_count": n - quality,
        "effective_truth_counts": dict(counter),
        "definite_support_count": counter["TRUE"] + counter["FALSE"],
    }
    return _json({"report": result, "report_sha256": digest(_json(result))})


def _complete(pg17, body, owner=OWNER):
    job = _seed(pg17, owner=owner, body=body)
    with psycopg.connect(pg17()) as conn:
        lease = jobs.claim(conn, owner, job.id, lease_seconds=60)
        assert lease
    for _ in range(16):
        with psycopg.connect(pg17()) as conn:
            record = jobs.advance(conn, lease, max_cuts=16)
        if record.status == "completed":
            assert record.checkpoint_sha256
            return record
    pytest.fail("bounded original replay did not complete")


def _export(pg17, job, checkpoint=None, owner=None, request=None):
    return report.export_completed_replay_report(
        lambda: psycopg.connect(pg17()),
        owner=job.owner if owner is None else owner,
        job_id=job.id,
        request_sha256=job.request_sha256 if request is None else request,
        checkpoint_sha256=job.checkpoint_sha256 if checkpoint is None else checkpoint,
    )


def _child(pg17, job, checkpoint=None, owner=None, request=None):
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            MODULE,
            "--owner",
            job.owner if owner is None else owner,
            "--job-id",
            job.id,
            "--request-sha256",
            job.request_sha256 if request is None else request,
            "--checkpoint-sha256",
            job.checkpoint_sha256 if checkpoint is None else checkpoint,
        ],
        env=_env(pg17),
        capture_output=True,
        text=True,
        timeout=45,
    )


def _fixtures(kind):
    if kind == "sequence":
        return _sequence_graph(), ROWS, CUTS, SCOPE
    if kind == "switch":
        return switch._graph(), switch.TAPE, switch.CUTS, switch.SCOPE
    if kind == "fork":
        return fork._graph(), fork.TAPE, fork.CUTS, fork.SCOPE
    if kind == "branch":
        return branch._graph(), branch.TAPE, branch.CUTS, branch.SCOPE
    if kind == "missing":
        return _sequence_graph(), (), CUTS, SCOPE
    if kind == "max_cuts":
        return (
            _sequence_graph(),
            ROWS,
            tuple(CUTS[0] + timedelta(seconds=i) for i in range(256)),
            SCOPE,
        )
    raise AssertionError("unknown fixture")


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["sequence", "switch", "fork", "branch", "missing", "max_cuts"])
def test_exact_real_completed_aggregate_matches_independent_s16_and_s17(pg17, fixture_env, kind):
    graph, tape, cuts, scope = _fixtures(kind)
    body = encode_replay_job_request(graph, rows=tape, cutoffs=cuts, **scope)
    sealed = build_workflow_replay_checkpoint(graph, rows=tape, cutoffs=cuts, **scope)
    job = _complete(pg17, body)
    assert job.checkpoint_sha256 == sealed.sha256
    before = _state(pg17, job.id)
    expected = _expected(graph, tape, cuts, scope, body, sealed)
    actual = _export(pg17, job)
    assert actual == expected
    result = json.loads(actual)
    metrics = result["report"]
    assert result["report_sha256"] == digest(_json(metrics))
    counts = metrics["effective_truth_counts"]
    assert set(counts) == set(TRUTH)
    assert sum(counts.values()) == len(cuts) * metrics["condition_result_count"]
    if kind == "sequence":
        assert counts == {"TRUE": 2, "FALSE": 2, "UNKNOWN": 2, "SKIPPED": 0, "UNEVALUATED": 0}
        assert metrics["offered_cut_count"] == 5
        # The last cut still offers the stale observation, but not all source
        # quality requirements are met. Missing offer and quality are distinct.
        assert metrics["source_quality_not_ok_cut_count"] >= 2
    if kind == "missing":
        assert (metrics["offered_cut_count"], metrics["source_quality_ok_cut_count"]) == (0, 0)
    if kind == "switch":
        assert metrics["condition_result_count"] == 4
        assert counts["SKIPPED"] > 0
    if kind == "fork":
        assert metrics["condition_result_count"] == 2
    for secret in (
        job.id,
        OWNER,
        scope["event_key"],
        scope["series_id"],
        scope["source_id"],
        graph.workflow_id,
        graph.name,
        cuts[0].isoformat(),
        "source_url",
        "observation_id",
        "lease_token",
        "request_bytes",
        "watermarks",
        "postgres",
    ):
        assert secret not in actual.decode()
    # Cold CLI only knows explicit DB, owner, ID and both pins. No original
    # tape or graph, no access to Python parent's ephemeral objects.
    read = _child(pg17, job)
    assert read.returncode == 0 and not read.stderr
    assert read.stdout.encode() == expected + b"\n"
    assert _state(pg17, job.id) == before
    with psycopg.connect(pg17()) as conn:
        assert jobs.completed_result(conn, OWNER, job.id) == sealed
        assert generic_jobs.claim(conn, owner=OWNER) is None
    assert _state(pg17, job.id) == before


@pytest.mark.integration
def test_identical_input_across_owner_and_job_id_produces_identical_aggregate_bytes(
    pg17, fixture_env
):
    a = _complete(pg17, pack(), owner=OWNER)
    b = _complete(pg17, pack(), owner=OTHER)
    assert a.id != b.id
    assert a.owner != b.owner
    assert _export(pg17, a) == _export(pg17, b)
    state = (_state(pg17, a.id), _state(pg17, b.id))
    with pytest.raises(ValueError):
        _export(pg17, a, owner=OTHER)
    with pytest.raises(ValueError):
        _export(pg17, b, owner=OWNER)
    assert (_state(pg17, a.id), _state(pg17, b.id)) == state


@pytest.mark.integration
def test_future_only_tape_changes_full_request_identity_not_final_s17_counts(pg17, fixture_env):
    a = _complete(pg17, pack())
    later = CUTS[-1] + timedelta(seconds=1)
    future = replace(
        ROWS[-1],
        revision=4,
        actual="97",
        released_at=later,
        first_seen_at=later,
        available_at=later,
    )
    b = _complete(pg17, pack((*ROWS, future)))
    assert a.checkpoint_sha256 == b.checkpoint_sha256
    assert a.request_sha256 != b.request_sha256
    first = json.loads(_export(pg17, a))
    second = json.loads(_export(pg17, b))
    assert first["report_sha256"] != second["report_sha256"]
    assert first["report"] | {"request_sha256": b.request_sha256} == second["report"]
    before = (_state(pg17, a.id), _state(pg17, b.id))
    with pytest.raises(ValueError):
        _export(pg17, a, request=b.request_sha256)
    with pytest.raises(ValueError):
        _export(pg17, b, request=a.request_sha256)
    assert (_state(pg17, a.id), _state(pg17, b.id)) == before


@pytest.mark.integration
@pytest.mark.parametrize("status", ["queued", "running", "cancelled"])
def test_noncompleted_jobs_cannot_be_exported_even_with_actual_or_final_pins(
    pg17, fixture_env, status
):
    job = _seed(pg17, body=pack())
    if status != "queued":
        with psycopg.connect(pg17()) as conn:
            lease = jobs.claim(conn, OWNER, job.id)
            assert lease
            job = jobs.advance(conn, lease, max_cuts=2)
            if status == "cancelled":
                job = jobs.cancel(conn, OWNER, job.id)
    assert job.status == status
    before = _state(pg17, job.id)
    pins = (CHECKPOINT,) if job.checkpoint_sha256 is None else (CHECKPOINT, job.checkpoint_sha256)
    for pin in pins:
        with pytest.raises(ValueError):
            _export(pg17, job, checkpoint=pin)
    error = _child(pg17, job, checkpoint=CHECKPOINT)
    assert error.returncode == 2 and error.stdout == ""
    assert error.stderr.strip()
    assert OWNER not in error.stderr and job.id not in error.stderr
    assert _state(pg17, job.id) == before


@pytest.mark.integration
def test_wrong_owner_id_request_and_checkpoint_refused_with_no_mutation(pg17, fixture_env):
    job = _complete(pg17, pack())
    before = _state(pg17, job.id)
    for target, kw in (
        (job, {"owner": OTHER}),
        (job, {"request": "f" * 64}),
        (job, {"checkpoint": "0" * 64}),
        (replace(job, id=str(uuid4())), {}),
    ):
        with pytest.raises(ValueError):
            _export(pg17, target, **kw)
        error = _child(pg17, target, **kw)
        assert error.returncode == 2 and error.stdout == ""
        assert error.stderr.strip()
        for data in (job.id, job.request_sha256, job.checkpoint_sha256, OWNER, OTHER):
            assert data not in error.stderr
    assert _state(pg17, job.id) == before


@pytest.mark.integration
def test_matching_corrupt_stored_final_pin_is_not_a_valid_s17_proof(pg17, fixture_env):
    job = _complete(pg17, pack())
    with psycopg.connect(pg17()) as conn:
        conn.execute(
            "UPDATE ops.synthetic_replay_jobs SET checkpoint_sha256=%s WHERE id=%s",
            ("0" * 64, job.id),
        )
    corrupted = _state(pg17, job.id)
    assert corrupted[:4] == ("completed", 1, len(CUTS), "0" * 64)
    # Both the legitimate external hash and the corrupt stored matching hash
    # must fail: one by disagreement, the other by recomputed S17 verification.
    for pin in (job.checkpoint_sha256, "0" * 64):
        with pytest.raises(ValueError):
            _export(pg17, job, checkpoint=pin)
        error = _child(pg17, job, checkpoint=pin)
        assert error.returncode == 2 and error.stdout == ""
    assert _state(pg17, job.id) == corrupted


@pytest.mark.integration
@pytest.mark.parametrize(
    ("database", "role", "autocommit"),
    [
        ("autoaxe_app", "runtime", False),
        ("autoaxe_backtest", "read", False),
        ("autoaxe_backtest", "migration", False),
        ("autoaxe_backtest", "runtime", True),
    ],
)
def test_role_database_and_transaction_scope_for_actual_connections(
    pg17, fixture_env, database, role, autocommit
):
    job = _complete(pg17, pack())
    before = _state(pg17, job.id)
    with pytest.raises((ValueError, PermissionError)):
        report.export_completed_replay_report(
            lambda: psycopg.connect(pg17(database, role), autocommit=autocommit),
            owner=OWNER,
            job_id=job.id,
            request_sha256=job.request_sha256,
            checkpoint_sha256=job.checkpoint_sha256,
        )
    assert _state(pg17, job.id) == before


@pytest.mark.integration
def test_report_uses_real_readonly_completed_result_without_mutation_calls(
    pg17, fixture_env, monkeypatch
):
    job = _complete(pg17, pack())
    before = _state(pg17, job.id)
    original = jobs.completed_result
    calls = []

    def verified_read(conn, owner, job_id):
        assert conn.execute("SHOW transaction_read_only").fetchone() == ("on",)
        calls.append((owner, job_id))
        return original(conn, owner, job_id)

    def forbidden(*args, **kwargs):
        pytest.fail("report attempted a mutating replay or generic jobs call")

    monkeypatch.setattr(jobs, "completed_result", verified_read)
    for name in ("enqueue", "claim", "advance", "cancel"):
        monkeypatch.setattr(jobs, name, forbidden)
    monkeypatch.setattr(generic_jobs, "claim", forbidden)
    actual = _export(pg17, job)
    assert calls == [(OWNER, job.id)]
    assert actual == _expected(
        _sequence_graph(), ROWS, CUTS, SCOPE, pack(), original_prefix(len(CUTS))
    )
    assert _state(pg17, job.id) == before


@pytest.mark.integration
def test_untrusted_target_refusal_precedes_both_replay_passes(pg17, fixture_env, monkeypatch):
    completed = _complete(pg17, pack())
    queued = _seed(pg17, body=pack())
    before = (_state(pg17, completed.id), _state(pg17, queued.id))

    def forbidden(*args, **kwargs):
        pytest.fail("wrong or incomplete target entered evaluator")

    monkeypatch.setattr(jobs, "completed_result", forbidden)
    monkeypatch.setattr(report, "replay_workflow_conditions", forbidden)
    for target, extra in (
        (completed, {"owner": OTHER}),
        (completed, {"request": "f" * 64}),
        (completed, {"checkpoint": "0" * 64}),
        (queued, {"checkpoint": CHECKPOINT}),
    ):
        with pytest.raises(ValueError):
            _export(pg17, target, **extra)
    assert (_state(pg17, completed.id), _state(pg17, queued.id)) == before


@pytest.mark.integration
@pytest.mark.parametrize("defect", ["offered_ref", "last_state", "missing_terminal"])
def test_drift_between_s17_and_aggregate_traversal_fails_closed(
    pg17, fixture_env, monkeypatch, defect
):
    job = _complete(pg17, pack())
    before = _state(pg17, job.id)
    real = report.replay_workflow_conditions

    def drift(*args, **kwargs):
        frames = real(*args, **kwargs)
        if defect == "offered_ref":
            return (replace(frames[0], observation_id="bad-ref"), *frames[1:])
        if defect == "last_state":
            last = frames[-1]
            state = last.result.state.model_copy(update={"evaluation_seq": len(CUTS) + 1})
            return (
                *frames[:-1],
                replace(last, result=last.result.model_copy(update={"state": state})),
            )
        first = frames[0]
        nodes = {name: value for name, value in first.result.nodes.items() if name != "out"}
        return (
            replace(first, result=first.result.model_copy(update={"nodes": nodes})),
            *frames[1:],
        )

    monkeypatch.setattr(report, "replay_workflow_conditions", drift)
    with pytest.raises(ValueError):
        _export(pg17, job)
    assert _state(pg17, job.id) == before


@pytest.mark.integration
def test_no_cli_export_from_unacknowledged_read_transaction(pg17, fixture_env, monkeypatch, capsys):
    job = _complete(pg17, pack())
    before = _state(pg17, job.id)
    exits = []

    class ReadAckFault(psycopg.Connection):
        def __exit__(self, exc_type, exc_val, exc_tb):
            result = super().__exit__(exc_type, exc_val, exc_tb)
            if exc_type is None:
                exits.append(True)
                # Real read transaction exited. Inject an exception before
                # the successful acknowledgement reaches the export caller.
                # This isn't a real TCP transport loss.
                raise psycopg.OperationalError("PRIVATE_BAD unacknowledged read")
            return result

    monkeypatch.setattr(cli, "_connect_factory", lambda: lambda: ReadAckFault.connect(pg17()))
    argv = [
        "--owner",
        OWNER,
        "--job-id",
        job.id,
        "--request-sha256",
        job.request_sha256,
        "--checkpoint-sha256",
        job.checkpoint_sha256,
    ]
    _error(capsys, argv)
    assert exits == [True]
    assert _state(pg17, job.id) == before

"""S68: target-only runner/CLI receipts and real disposable PostgreSQL transaction fences."""

import json
import os
import subprocess
import sys
from dataclasses import replace
from uuid import uuid4

import psycopg
import pytest
from test_phase4_replay_jobs import (
    CUTS,
    OTHER,
    OWNER,
    ROWS,
    digest,
    original_prefix,
    pack,
)
from test_phase4_replay_jobs import (
    pg17 as _shared_pg17,
)

from autoaxe.application import synthetic_replay_runner as runner
from autoaxe.entrypoints import synthetic_replay_job_cli as cli
from autoaxe.infrastructure import jobs as generic_jobs
from autoaxe.infrastructure import replay_jobs as jobs

pg17 = _shared_pg17

MODULE = "autoaxe.entrypoints.synthetic_replay_job_cli"
DSN_ENV = "AUTOAXE_FIXTURE_BACKTEST_RUNTIME_DSN"
PIN = digest(pack())
JID = str(uuid4())
ARGS = ["status", "--owner", OWNER, "--job-id", JID, "--request-sha256", PIN]
DSN = (
    "host=127.0.0.1 port=54321 dbname=autoaxe_backtest "
    "user=autoaxe_backtest_runtime password=private-dummy-never-connect"
)


@pytest.fixture
def isolated_env(monkeypatch):
    # Only test fixture variables, not user settings or ambient libpq defaults.
    for name in os.environ:
        if name.upper().startswith(("AUTOAXE_", "PG")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv(DSN_ENV, DSN)


@pytest.fixture
def forbid_connection(monkeypatch):
    # A tripwire: invalid admission must not even try to touch a DB or issue SQL.
    calls = []

    def blocked(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("invalid input reached psycopg.connect")

    monkeypatch.setattr(psycopg, "connect", blocked)
    yield
    assert not calls


def assert_cli_error(capsys, argv):
    assert cli.main(argv) == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert captured.err.strip()
    for raw in (DSN, "private-dummy-never-connect", OWNER, JID, PIN, "PRIVATE_BAD"):
        assert raw not in captured.err


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["run"],
        ARGS[:-2],
        ["unknown", *ARGS[1:]],
        [*ARGS, "--owner", "PRIVATE_BAD"],
        [*ARGS, "--job-id", str(uuid4())],
        [*ARGS, "--request-sha256", "f" * 64],
        [*ARGS, "--request-sha256=" + PIN],
        [*ARGS, "--dsn", "PRIVATE_BAD"],
        [*ARGS, "PRIVATE_BAD"],
        [*ARGS, "--lease-seconds", "30"],
        [*ARGS, "--cuts-per-step", "1"],
        [*ARGS, "--max-steps", "1"],
        ["status", "--own", OWNER, *ARGS[3:]],
        [*ARGS[:4], "PRIVATE_BAD", *ARGS[5:]],
        [*ARGS[:6], PIN.upper()],
        [*ARGS[:6], PIN[:-1]],
        ["status", "--owner", " ", *ARGS[3:]],
        ["status", "--owner", "x" * 129, *ARGS[3:]],
    ],
)
def test_cli_invalid_or_ambiguous_target_rejected_without_connection(
    isolated_env, forbid_connection, capsys, argv
):
    assert_cli_error(capsys, argv)


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--max-steps", "0"),
        ("--max-steps", "17"),
        ("--max-steps", "9" * 5000),
        ("--cuts-per-step", "0"),
        ("--cuts-per-step", "17"),
        ("--cuts-per-step", "true"),
        ("--lease-seconds", "0"),
        ("--lease-seconds", "601"),
        ("--lease-seconds", "1.5"),
    ],
)
def test_run_bounds_rejected_before_db(isolated_env, forbid_connection, capsys, option, value):
    assert_cli_error(capsys, ["run", *ARGS[1:], option, value])


@pytest.mark.parametrize(
    "duplicate",
    [
        ["--max-steps", "1", "--max-steps", "2"],
        ["--cuts-per-step", "1", "--cuts-per-step=1"],
        ["--lease-seconds=30", "--lease-seconds", "20"],
    ],
)
def test_run_duplicate_options_are_not_silent_overrides(
    isolated_env, forbid_connection, capsys, duplicate
):
    assert_cli_error(capsys, ["run", *ARGS[1:], *duplicate])


@pytest.mark.parametrize(
    "new_dsn",
    [
        None,
        "",
        "host=127.0.0.1 port=54321 dbname=autoaxe_backtest user=autoaxe_backtest_runtime",
        DSN.replace("127.0.0.1", "localhost"),
        DSN.replace("127.0.0.1", "example.invalid"),
        DSN.replace("127.0.0.1", "127.0.0.1,example.invalid"),
        DSN.replace("127.0.0.1", "/var/run/postgresql"),
        DSN.replace("port=54321 ", ""),
        DSN.replace("port=54321", "port=65536"),
        DSN.replace("dbname=autoaxe_backtest", "dbname=autoaxe_live"),
        DSN.replace("user=autoaxe_backtest_runtime", "user=postgres"),
        DSN + " service=PRIVATE_BAD",
        DSN + " hostaddr=192.0.2.1",
        DSN + " options='-c role=postgres'",
        DSN + " sslmode=verify-full",
        DSN + " passfile=PRIVATE_BAD",
        "postgresql://autoaxe_backtest_runtime:PRIVATE_BAD@example.invalid/autoaxe_backtest",
    ],
)
def test_no_cli_dsn_fallback_or_unapproved_connection_options(
    isolated_env, forbid_connection, capsys, monkeypatch, new_dsn
):
    if new_dsn is None:
        monkeypatch.delenv(DSN_ENV)
    else:
        monkeypatch.setenv(DSN_ENV, new_dsn)
    # A separate ambient DSN must not become a fallback.
    monkeypatch.setenv("DATABASE_URL", DSN)
    assert_cli_error(capsys, ARGS)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AUTOAXE_DISPOSABLE_DB", None),
        ("AUTOAXE_DISPOSABLE_DB", "false"),
        ("AUTOAXE_DISPOSABLE_DB", "TRUE"),
        ("AUTOAXE_ENVIRONMENT", "production"),
        ("AUTOAXE_LIVE_ENABLED", "true"),
        ("AUTOAXE_EXTERNAL_MCP_ENABLED", "true"),
    ],
)
def test_fixture_and_live_scope_guards_before_db(
    isolated_env, forbid_connection, capsys, monkeypatch, name, value
):
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    assert_cli_error(capsys, ARGS)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"job_id": "PRIVATE_BAD"},
        {"request_sha256": "INVALID"},
        {"request_sha256": PIN.upper()},
        {"owner": ""},
        {"owner": " "},
        {"owner": "x" * 129},
        {"max_steps": 0},
        {"max_steps": 17},
        {"max_steps": True},
        {"cuts_per_step": 0},
        {"cuts_per_step": 17},
        {"cuts_per_step": True},
        {"lease_seconds": 0},
        {"lease_seconds": 601},
        {"lease_seconds": True},
    ],
)
def test_application_guard_runs_before_connection_factory(isolated_env, kwargs):
    def must_not_connect():
        pytest.fail("invalid invocation acquired a database connection")

    arguments = {"owner": OWNER, "job_id": JID, "request_sha256": PIN} | kwargs
    with pytest.raises((ValueError, PermissionError)):
        runner.run_targeted_replay(must_not_connect, **arguments)


def _seed(pg17, owner=OWNER, key=None, body=None):
    if body is None:
        body = pack()
    with psycopg.connect(pg17()) as conn:
        return jobs.enqueue(conn, owner, key or uuid4().hex, body, digest(body))


def _state(pg17, job_id):
    with psycopg.connect(pg17()) as conn:
        return conn.execute(
            """SELECT status,generation,completed_cuts,checkpoint_sha256,
               lease_token,lease_until,request_sha256,request_bytes
               FROM ops.synthetic_replay_jobs WHERE id=%s""",
            (job_id,),
        ).fetchone()


def _env(pg17):
    # Scrub all ambient Auto-Axe / libpq configuration; child only gets fixture DSN.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("AUTOAXE_", "PG"))}
    return env | {
        "AUTOAXE_DISPOSABLE_DB": "true",
        DSN_ENV: pg17(),
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def _child(pg17, job, action="status", *extra, owner=None, pin=None, env=None):
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            MODULE,
            action,
            "--owner",
            job.owner if owner is None else owner,
            "--job-id",
            job.id,
            "--request-sha256",
            job.request_sha256 if pin is None else pin,
            *extra,
        ],
        env=_env(pg17) if env is None else env,
        capture_output=True,
        text=True,
        timeout=45,
    )


def _receipt(proc, expected, sensitive=()):
    assert proc.returncode == 0, "runner CLI did not return success"
    assert not proc.stderr
    assert (
        proc.stdout.encode()
        == (
            json.dumps(expected, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode()
    )
    assert json.loads(proc.stdout) == expected
    for private in (
        *sensitive,
        OWNER,
        OTHER,
        PIN,
        "postgres",
        "password",
        "lease_token",
        "fixture-release",
        "request_bytes",
    ):
        assert private not in proc.stdout


def _report(status, generation, completed, total, steps, stop):
    return {
        "status": status,
        "generation": generation,
        "completed_cuts": completed,
        "total_cuts": total,
        "steps_committed": steps,
        "stop_reason": stop,
        "external_order_allowed": False,
    }


def _expire(pg17, job_id):
    with psycopg.connect(pg17()) as conn:
        conn.execute(
            "SELECT pg_sleep(greatest(0,extract(epoch FROM lease_until-clock_timestamp()))"
            "::float8+0.05) FROM ops.synthetic_replay_jobs WHERE id=%s",
            (job_id,),
        )


@pytest.mark.integration
def test_actual_cli_status_is_canonical_redacted_and_never_changes_job(pg17):
    job = _seed(pg17)
    before = _state(pg17, job.id)
    result = _child(pg17, job)
    _receipt(result, _report("queued", 0, 0, len(CUTS), 0, "status_only"), (job.id,))
    assert _state(pg17, job.id) == before
    with psycopg.connect(pg17()) as conn:
        assert generic_jobs.claim(conn, owner=OWNER) is None
    assert _state(pg17, job.id) == before


@pytest.mark.integration
@pytest.mark.parametrize("action", ["status", "run"])
def test_actual_wrong_pin_owner_and_nonexistent_uuid_do_not_change_target(pg17, action):
    job = _seed(pg17)
    another = _seed(pg17, owner=OTHER)
    originals = [_state(pg17, job.id), _state(pg17, another.id)]
    attempts = (
        _child(pg17, job, action, owner=OTHER),
        _child(pg17, job, action, pin="f" * 64),
        _child(pg17, replace(job, id=str(uuid4())), action),
        _child(pg17, another, action, owner=OWNER),
    )
    for bad in attempts:
        assert bad.returncode == 2
        assert bad.stdout == ""
        assert bad.stderr.strip()
        assert OWNER not in bad.stderr and OTHER not in bad.stderr
        assert job.id not in bad.stderr and PIN not in bad.stderr
        assert "password" not in bad.stderr and "Traceback" not in bad.stderr
    assert [_state(pg17, job.id), _state(pg17, another.id)] == originals


@pytest.mark.integration
def test_real_separate_process_partial_resume_exact_final_and_no_cross_job_work(pg17):
    body = pack()
    job = _seed(pg17, key=uuid4().hex, body=body)
    unrelated = _seed(pg17, body=pack(rows=(*ROWS[:2], replace(ROWS[-1], actual="5"))))
    untouched = _state(pg17, unrelated.id)
    partial = _child(
        pg17,
        job,
        "run",
        "--max-steps",
        "2",
        "--lease-seconds",
        "5",
        "--cuts-per-step",
        "2",
    )
    _receipt(partial, _report("running", 1, 4, len(CUTS), 2, "step_limit"), (job.id,))
    first = _state(pg17, job.id)
    assert first[:4] == ("running", 1, 4, original_prefix(4).sha256)
    assert first[4] is not None and first[5] is not None
    assert _state(pg17, unrelated.id) == untouched
    _expire(pg17, job.id)
    done = _child(pg17, job, "run", "--max-steps", "16", "--cuts-per-step", "16")
    _receipt(done, _report("completed", 2, len(CUTS), len(CUTS), 1, "completed"), (job.id,))
    state = _state(pg17, job.id)
    assert state[:6] == ("completed", 2, len(CUTS), original_prefix(len(CUTS)).sha256, None, None)
    assert state[6:] == (digest(body), body)
    with psycopg.connect(pg17()) as conn:
        assert jobs.completed_result(conn, OWNER, job.id) == original_prefix(len(CUTS))
        assert generic_jobs.claim(conn, owner=OWNER) is None
    _receipt(
        _child(pg17, job, "run"),
        _report("completed", 2, len(CUTS), len(CUTS), 0, "completed"),
        (job.id,),
    )
    assert _state(pg17, job.id) == state
    assert _state(pg17, unrelated.id) == untouched


@pytest.mark.integration
def test_actual_active_lease_busy_neither_reclaims_nor_publishes(pg17):
    job = _seed(pg17)
    with psycopg.connect(pg17()) as conn:
        lease = jobs.claim(conn, OWNER, job.id, lease_seconds=120)
        assert lease
        jobs.advance(conn, lease, max_cuts=1)
    before = _state(pg17, job.id)
    _receipt(
        _child(pg17, job, "run", "--max-steps", "16", "--cuts-per-step", "16"),
        _report("running", 1, 1, len(CUTS), 0, "lease_unavailable"),
        (job.id, lease.token),
    )
    assert _state(pg17, job.id) == before


@pytest.mark.integration
@pytest.mark.parametrize("partial", [False, True])
def test_actual_cancelled_job_cannot_be_restarted_by_cli(pg17, partial):
    job = _seed(pg17)
    with psycopg.connect(pg17()) as conn:
        if partial:
            claim = jobs.claim(conn, OWNER, job.id)
            assert claim
            jobs.advance(conn, claim, max_cuts=2)
        cancelled = jobs.cancel(conn, OWNER, job.id)
        assert cancelled.status == "cancelled"
    before = _state(pg17, job.id)
    _receipt(
        _child(pg17, job, "run"),
        _report("cancelled", int(partial), 2 if partial else 0, len(CUTS), 0, "cancelled"),
        (job.id,),
    )
    assert _state(pg17, job.id) == before


@pytest.mark.integration
def test_actual_application_fresh_process_default_runs_exactly_one_cut_and_one_step(pg17):
    job = _seed(pg17)
    # Default execution is deliberately small and cannot drain another queue.
    _receipt(_child(pg17, job, "run"), _report("running", 1, 1, len(CUTS), 1, "step_limit"))
    assert _state(pg17, job.id)[:4] == ("running", 1, 1, original_prefix(1).sha256)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("database", "role", "autocommit"),
    [
        ("autoaxe_backtest", "read", False),
        ("autoaxe_backtest", "migration", False),
        ("autoaxe_app", "runtime", False),
        ("autoaxe_backtest", "runtime", True),
    ],
)
def test_application_rejects_same_database_wrong_role_or_wrong_database_and_autocommit(
    pg17, isolated_env, database, role, autocommit
):
    job = _seed(pg17)
    state = _state(pg17, job.id)
    for action in (runner.read_targeted_replay, runner.run_targeted_replay):
        with pytest.raises((ValueError, PermissionError)):
            action(
                lambda: psycopg.connect(pg17(database, role), autocommit=autocommit),
                owner=job.owner,
                job_id=job.id,
                request_sha256=job.request_sha256,
            )
    assert _state(pg17, job.id) == state


@pytest.mark.integration
def test_stale_during_computation_is_reported_as_no_committed_step(pg17, isolated_env, monkeypatch):
    job = _seed(pg17)
    real_advance = jobs.advance

    def cancel_before_write(conn, lease, *, max_cuts):
        with psycopg.connect(pg17()) as cancelling:
            removed = jobs.cancel(cancelling, OWNER, job.id)
            assert removed.status == "cancelled"
        return real_advance(conn, lease, max_cuts=max_cuts)

    monkeypatch.setattr(jobs, "advance", cancel_before_write)
    result = runner.run_targeted_replay(
        lambda: psycopg.connect(pg17()),
        owner=job.owner,
        job_id=job.id,
        request_sha256=job.request_sha256,
        max_steps=3,
        cuts_per_step=2,
    )
    assert (result.status, result.completed_cuts, result.steps_committed) == ("cancelled", 0, 0)
    assert result.stop_reason in ("lease_lost", "cancelled")
    assert _state(pg17, job.id)[:6] == ("cancelled", 1, 0, None, None, None)


@pytest.mark.integration
def test_actual_crash_after_second_uncommitted_step_then_resume_without_secret_stdout(pg17):
    job = _seed(pg17)
    env = _env(pg17)
    # This child uses the real CLI runner but deterministically exits immediately
    # after the repository's second write and before that connection's COMMIT.
    # The first commit and targeted lease are already durable.
    program = """
import os, sys
from autoaxe.entrypoints import synthetic_replay_job_cli as cli
from autoaxe.infrastructure import replay_jobs as jobs
original = jobs.advance
count = 0
def advance(conn, lease, *, max_cuts):
    global count
    value = original(conn, lease, max_cuts=max_cuts)
    count += 1
    if count == 2:
        assert value.completed_cuts == 4
        os._exit(23)
    return value
jobs.advance = advance
sys.exit(cli.main(sys.argv[1:]))
"""
    failed = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            program,
            "run",
            "--owner",
            OWNER,
            "--job-id",
            job.id,
            "--request-sha256",
            job.request_sha256,
            "--max-steps",
            "3",
            "--cuts-per-step",
            "2",
            "--lease-seconds",
            "5",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=35,
    )
    assert failed.returncode == 23, "child never reached intended second pre-commit crash"
    assert failed.stdout == ""
    assert failed.stderr == ""
    assert _state(pg17, job.id)[:4] == ("running", 1, 2, original_prefix(2).sha256)
    _expire(pg17, job.id)
    _receipt(
        _child(pg17, job, "run", "--max-steps", "16", "--cuts-per-step", "2"),
        _report("completed", 2, len(CUTS), len(CUTS), 2, "completed"),
        (job.id,),
    )
    with psycopg.connect(pg17()) as conn:
        assert jobs.completed_result(conn, OWNER, job.id) == original_prefix(len(CUTS))


@pytest.mark.parametrize(
    "key",
    ["PGHOSTADDR", "PGSERVICE", "PGOPTIONS", "PGPASSFILE", "PGDATABASE"],
)
def test_ambient_libpq_cannot_redirect_even_explicit_dsn(
    isolated_env, forbid_connection, capsys, monkeypatch, key
):
    monkeypatch.setenv(key, "PRIVATE_BAD")
    assert_cli_error(capsys, ARGS)


def test_connection_diagnostic_redacted_even_if_exception_contains_raw_secret(
    isolated_env, capsys, monkeypatch
):
    attempts = []

    def error(*args, **kwargs):
        attempts.append(1)
        raise psycopg.OperationalError("PRIVATE_BAD private-dummy-never-connect " + DSN)

    monkeypatch.setattr(psycopg, "connect", error)
    assert_cli_error(capsys, ARGS)
    assert attempts == [1]


@pytest.mark.integration
def test_actual_status_transaction_read_only_and_no_evaluator(pg17, isolated_env, monkeypatch):
    job = _seed(pg17)
    before = _state(pg17, job.id)
    real_read = jobs.get_job

    def must_be_readonly(conn, owner, jid):
        assert conn.execute("SHOW transaction_read_only").fetchone() == ("on",)
        return real_read(conn, owner, jid)

    def must_not_advance(*args, **kwargs):
        pytest.fail("status read reached the replay write path")

    monkeypatch.setattr(jobs, "get_job", must_be_readonly)
    monkeypatch.setattr(jobs, "claim", must_not_advance)
    monkeypatch.setattr(jobs, "advance", must_not_advance)
    monkeypatch.setattr(jobs, "cancel", must_not_advance)
    monkeypatch.setattr(jobs, "completed_result", must_not_advance)
    result = runner.read_targeted_replay(
        lambda: psycopg.connect(pg17()), owner=OWNER, job_id=job.id, request_sha256=PIN
    )
    assert (result.status, result.stop_reason, result.steps_committed) == (
        "queued",
        "status_only",
        0,
    )
    assert _state(pg17, job.id) == before


@pytest.mark.integration
@pytest.mark.parametrize("fail_connection_number", [1, 3])
def test_commit_ack_fault_does_not_blindly_retry_or_advance_past_uncertainty(
    pg17, isolated_env, fail_connection_number
):
    job = _seed(pg17)
    opened = 0

    class AcknowledgementFault(psycopg.Connection):
        def __exit__(self, exc_type, exc_val, exc_tb):
            result = super().__exit__(exc_type, exc_val, exc_tb)
            if exc_type is None and opened == fail_connection_number:
                # Real PostgreSQL commit succeeded. Inject a caller-visible
                # exception *after* it, not an actual network ACK-loss test.
                raise psycopg.OperationalError("simulated caller acknowledgement failure")
            return result

    def connect():
        nonlocal opened
        opened += 1
        return AcknowledgementFault.connect(pg17())

    with pytest.raises(psycopg.OperationalError, match="acknowledgement"):
        runner.run_targeted_replay(
            connect,
            owner=job.owner,
            job_id=job.id,
            request_sha256=job.request_sha256,
            max_steps=3,
            cuts_per_step=2,
        )
    assert opened == fail_connection_number
    n = 0 if fail_connection_number == 1 else 4
    assert _state(pg17, job.id)[:4] == (
        "running",
        1,
        n,
        None if n == 0 else original_prefix(n).sha256,
    )

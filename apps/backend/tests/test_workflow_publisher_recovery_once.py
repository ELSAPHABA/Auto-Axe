"""Session91: bounded, fail-closed, explicit disposable Publisher recovery plan."""

import os
import sys

import psycopg
import pytest

from autoaxe.entrypoints import workflow_publisher_recovery_once as recovery
from autoaxe.infrastructure import workflow_store as store


def operations(observer):
    return {name: (lambda name=name: observer(name)) for name in recovery.PHASES}


def test_fixed_stop_first_plan_and_single_lost_response_retry():
    observed = []
    failed = False
    slept = []

    def action(name):
        nonlocal failed
        observed.append(name)
        if name == "ack" and not failed:
            failed = True
            raise psycopg.OperationalError("synthetic response loss after commit")
        return f"verified_{name}"

    result = recovery.coordinate(operations(action), sleep=slept.append)
    assert observed == [
        "preflight",
        "receive",
        "ack",
        "ack",
        "capture",
        "stop",
        "audit",
        "complete",
        "verify",
    ]
    assert [(step.name, step.attempts) for step in result] == [
        (name, 2 if name == "ack" else 1) for name in recovery.PHASES
    ]
    assert slept == [0.1]


def test_no_retry_or_further_mutations_on_integrity_or_owner_denial():
    for failure in (store.Conflict("forged original"), PermissionError("not owner")):
        seen = []

        def action(name, *, seen=seen, failure=failure):
            seen.append(name)
            if name == "audit":
                raise failure
            return name

        with pytest.raises(type(failure)):
            recovery.coordinate(operations(action), sleep=lambda _: pytest.fail("slept"))
        assert seen == ["preflight", "receive", "ack", "capture", "stop", "audit"]


def test_no_retry_on_unexpected_database_authentication_or_sql_error():
    for error in (
        psycopg.errors.InvalidPassword("denied"),
        psycopg.errors.UniqueViolation("integrity failure"),
        RuntimeError("unexpected"),
    ):
        seen = []

        def action(name, *, seen=seen, error=error):
            seen.append(name)
            if name == "preflight":
                raise error
            return name

        with pytest.raises(type(error)):
            recovery.coordinate(operations(action), sleep=lambda _: pytest.fail("slept"))
        assert seen == ["preflight"]


def test_max_attempts_really_bounds_transient_database_failure():
    seen = []
    sleeps = []

    def action(name):
        seen.append(name)
        if name == "capture":
            raise psycopg.errors.LockNotAvailable("blocked")
        return name

    with pytest.raises(psycopg.errors.LockNotAvailable):
        recovery.coordinate(operations(action), sleep=sleeps.append, attempts=2)
    assert seen == ["preflight", "receive", "ack", "capture", "capture"]
    assert sleeps == [0.1]

    seen.clear()
    with pytest.raises(psycopg.errors.LockNotAvailable):
        recovery.coordinate(operations(action), sleep=sleeps.append, attempts=1)
    assert seen == ["preflight", "receive", "ack", "capture"]
    assert sleeps == [0.1]


def test_rejects_incomplete_plan_and_invalid_attempts():
    ok = operations(lambda name: name)
    for attempts in (0, 3, -1, True, 1.5):
        with pytest.raises(ValueError, match="attempts"):
            recovery.coordinate(ok, attempts=attempts)
    for bad in ({}, {"preflight": ok["preflight"]}, {**ok, "evaluate": lambda: "x"}):
        with pytest.raises(ValueError, match="fixed Publisher"):
            recovery.coordinate(bad)
    with pytest.raises(store.Conflict, match="no evidence"):
        recovery.coordinate(operations(lambda _: ""))


def test_disposable_and_configured_owner_guard_precedes_database_io(monkeypatch):
    monkeypatch.delenv("AUTOAXE_DISPOSABLE_DB", raising=False)
    with pytest.raises(PermissionError, match="disposable-only"):
        recovery.run_once("app", "dry", "market", "writer", owner="a", run_id="run")

    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.delenv("AUTOAXE_OWNER_SUBJECT_REF", raising=False)
    with pytest.raises(PermissionError, match="configured Owner"):
        recovery.run_once("app", "dry", "market", "writer", owner="a", run_id="run")
    assert os.environ.get("AUTOAXE_OWNER_SUBJECT_REF") is None


def test_cli_explicit_once_refuses_non_disposable_without_db_access(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["recovery", "--once", "--run-id", "fixture-run"])
    monkeypatch.delenv("AUTOAXE_DISPOSABLE_DB", raising=False)
    with pytest.raises(SystemExit) as error:
        recovery.main()
    assert error.value.code == 2
    output = capsys.readouterr()
    assert "disposable-only" in output.err
    assert "RECOVERY:" not in output.out


def test_cli_runtime_error_does_not_expose_database_credentials(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["recovery", "--once", "--run-id", "fixture-run"])
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    for key in (
        "AUTOAXE_APP_RUNTIME_DSN",
        "AUTOAXE_DRY_RUN_RUNTIME_DSN",
        "AUTOAXE_MARKET_READ_DSN",
        "AUTOAXE_MARKET_RUNTIME_DSN",
    ):
        monkeypatch.setenv(key, "password=secret-do-not-print")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", "synthetic-owner")
    monkeypatch.setattr(recovery, "is_configured_owner", lambda _: True)

    def fail(*args, **kwargs):
        raise RuntimeError("password=secret-do-not-print; source row raw")

    monkeypatch.setattr(recovery, "run_once", fail)
    with pytest.raises(SystemExit) as error:
        recovery.main()
    assert error.value.code == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "RECOVERY_FAILED:RuntimeError" in output.err
    assert "secret-do-not-print" not in output.err
    assert "source row raw" not in output.err


def test_reference_page_limit_validation_before_any_database_io(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", "synthetic-owner")
    monkeypatch.setattr(recovery, "is_configured_owner", lambda _: True)
    for pages in (0, -1, 5, True, 2.5):
        with pytest.raises(ValueError, match="reference page limit"):
            recovery.run_once(
                "unused_app",
                "unused_dry",
                "unused_market",
                "unused_writer",
                owner="synthetic-owner",
                run_id="synthetic-run",
                max_reference_pages=pages,
            )


def test_cli_requires_explicit_bounded_pages_and_preserves_default(monkeypatch, capsys):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", "synthetic-owner")
    monkeypatch.setattr(recovery, "is_configured_owner", lambda _: True)
    for key in (
        "AUTOAXE_APP_RUNTIME_DSN",
        "AUTOAXE_DRY_RUN_RUNTIME_DSN",
        "AUTOAXE_MARKET_READ_DSN",
        "AUTOAXE_MARKET_RUNTIME_DSN",
    ):
        monkeypatch.setenv(key, "disposable-test-dsn")
    invoked = []

    def fake_once(*args, **kwargs):
        invoked.append(kwargs["max_reference_pages"])
        return ()

    monkeypatch.setattr(recovery, "run_once", fake_once)
    for cli_options, expected_pages in (
        ([], 1),
        (["--max-reference-pages", "2"], 2),
        (["--max-reference-pages", "4"], 4),
    ):
        monkeypatch.setattr(
            sys, "argv", ["recovery", "--once", "--run-id", "synthetic-run", *cli_options]
        )
        recovery.main()
        assert invoked[-1] == expected_pages
    assert invoked == [1, 2, 4]
    monkeypatch.setattr(
        sys,
        "argv",
        ["recovery", "--once", "--run-id", "synthetic-run", "--max-reference-pages", "5"],
    )
    with pytest.raises(SystemExit) as error:
        recovery.main()
    assert error.value.code == 2
    assert invoked == [1, 2, 4]
    assert "invalid choice" in capsys.readouterr().err

"""Secret-free failure evidence, without contacting a database."""

import json
import queue
from contextlib import nullcontext
from datetime import UTC, datetime
from threading import BoundedSemaphore
from types import SimpleNamespace
from unittest.mock import Mock

import phase2_soak as soak
import psycopg
import pytest


def test_cleanup_failure_cannot_promote_soak_ledger():
    for errors in (["api_graceful_shutdown"], ["runtime_resources"], ["clock_cleanup"]):
        state = {"pre_acceptance_ledger": {"versions": {"fixture": 3}}}
        soak.finalize_cleanup(state, "soak_passed", errors)
        assert state["status"] == "failed"
        assert state["pre_cleanup_outcome"] == "soak_passed"
        assert state["cleanup_errors"] == errors and "final_ledger" not in state
        assert state["pre_acceptance_ledger"]["versions"]["fixture"] == 3
    state = {"pre_acceptance_ledger": {"versions": {"fixture": 3}}}
    soak.finalize_cleanup(state, "soak_passed", [])
    assert state["status"] == "soak_passed"
    assert state["final_ledger"] == state["pre_acceptance_ledger"]


def test_clock_failure_is_sticky_through_cleanup(monkeypatch):
    state = {}
    readings = iter(
        [
            {"status": "monitoring"},
            {"status": "relative_clock_failed", "reason": "wall_step"},
            {"status": "monitoring"},
        ]
    )
    monkeypatch.setattr(soak, "read_clocks", lambda _: object())
    evidence = soak.SoakClockEvidence(state, "linux_monotonic_raw", object())
    monkeypatch.setattr(evidence.monitor, "observe", lambda _: next(readings))
    evidence.check("setup_start")
    with pytest.raises(soak.SoakFailure):
        evidence.check("database_provisioned")
    first = state["clock_monitor"].copy()
    with pytest.raises(soak.SoakFailure):
        evidence.check("cleanup_complete")
    assert state["clock_monitor"] == first
    assert next(readings) == {"status": "monitoring"}


@pytest.mark.parametrize(
    "permits,db,clean", [(8, 0, True), (7, 0, True), (8, 1, True), (8, 0, False)]
)
def test_shutdown_resources_reports_independent_gates(monkeypatch, permits, db, clean):
    semaphore = BoundedSemaphore(8)
    for _ in range(8 - permits):
        semaphore.acquire()
    monkeypatch.setattr(soak.live, "_connections", semaphore)
    times = iter([0, 6])
    monkeypatch.setattr(soak.time, "monotonic", lambda: next(times))
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = (db,)
    monkeypatch.setattr(soak.psycopg, "connect", lambda *a, **kw: nullcontext(conn))
    server = Mock()
    server.shutdown_report.return_value = {"clean_shutdown": clean}
    thread = Mock()
    thread.is_alive.return_value = False
    report = soak.shutdown_resources(server, thread, True, "synthetic")
    server.shutdown_report.assert_called_once_with(completed=True, strict=True)
    assert report["returned_permits"] == permits and report["runtime_sessions"] == db
    assert report["resources_returned"] == ((permits, db) == (8, 0))
    assert report["clean_shutdown"] is clean


def test_server_connection_summary_excludes_raw_fields_and_future_events():
    raw = "\n".join(
        [
            "2026-12-09 00:00:00.000 UTC [11] LOG:  connection received: "
            "host=private-host port=12345",
            "2026-12-09 00:00:00.010 UTC [11] LOG:  connection authenticated: "
            'identity="private-identity"',
            "2026-12-09 00:00:00.020 UTC [11] LOG:  connection authorized: "
            "user=fixture_admin database=private-db",
            "2026-12-09 00:00:01.000 UTC [11] LOG:  disconnection: "
            "session time: 0:00:01 user=fixture_admin",
            "2026-12-09 00:00:02.000 UTC [12] FATAL:  "
            'password authentication failed for user "private-identity"',
            "2026-12-09 00:00:03.000 UTC [13] LOG:  connection authorized: "
            "user=private_identity database=private-db",
            "2026-12-09 00:00:04.000 UTC [14] LOG:  statement: private statement",
            "2026-12-09 00:00:06.000 UTC [15] LOG:  connection received: host=private-host",
        ]
    )
    evidence = soak.summarize_server_connections(raw, datetime(2026, 12, 9, 0, 0, 5, tzinfo=UTC))
    assert evidence["counts_in_tail"] == {
        "received": 1,
        "authenticated": 1,
        "authorized": 2,
        "disconnected": 1,
        "auth_rejected": 1,
    }
    assert evidence["authorized_roles_in_tail"] == {"fixture_admin": 1, "other": 1}
    assert evidence["recent_10s_count"] == 6
    assert not evidence["recent_10s_truncated"]
    assert "private" not in json.dumps(evidence)


def test_server_connection_summary_bounds_recent_events():
    line = "2026-12-09 00:00:00.000 UTC [11] LOG:  connection received: host=private-host"
    evidence = soak.summarize_server_connections(
        "\n".join([line] * 100), datetime(2026, 12, 9, 0, 0, 5, tzinfo=UTC)
    )
    assert evidence["recent_10s_count"] == 100
    assert len(evidence["recent_10s_events"]) == 80
    assert evidence["recent_10s_truncated"]
    assert "private" not in json.dumps(evidence)


def test_server_connection_evidence_handles_unavailable_logs():
    container = Mock()
    container.logs.side_effect = RuntimeError("private error")
    assert soak.server_connection_evidence(container, datetime.now(UTC)) == {
        "diagnostic": "unavailable"
    }
    container.logs.assert_called_once_with(stdout=True, stderr=True, tail=10000)


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        ('data: {"reason":"version_gap"}', "version_gap"),
        ('data: {"reason":"authority_unavailable"}', "authority_unavailable"),
        ('data: {"reason":"private DSN"}', "unknown"),
        ('data: {"reason":[]}', "unknown"),
        ("data: invalid json", "unknown"),
        ("", "unknown"),
    ],
)
def test_resync_reason_is_allowlisted(payload, reason):
    assert soak.sse_reason(payload) == reason


def test_worker_failure_envelope_survives_broken_pipe(monkeypatch, capsys):
    def fail(diagnostic):
        diagnostic["stage"] = "poll"
        raise psycopg.OperationalError("Address already in use (10048), secret password")

    monkeypatch.setattr(soak, "worker", fail)
    assert soak.worker_main() == 1
    raw = capsys.readouterr().out
    evidence = json.loads(raw)
    assert evidence["worker_error"] == "winsock_10048"
    assert evidence["worker_stage"] == "poll"
    assert evidence["worker_site"].startswith("soak:")
    assert evidence["worker_detail"] == "other_operational"
    assert "secret" not in raw
    worker = soak.Worker.__new__(soak.Worker)
    worker.messages = queue.Queue()
    worker.messages.put(raw)

    def broken_pipe(_):
        raise BrokenPipeError

    monkeypatch.setattr(worker, "send", broken_pipe)
    with pytest.raises(soak.SoakFailure, match="worker failure stage=poll code=winsock_10048"):
        worker.cycle()


@pytest.mark.parametrize(
    ("error", "detail"),
    [
        (psycopg.errors.ConnectionTimeout("secret DSN"), "connection_timeout"),
        (psycopg.OperationalError("connection refused; secret DSN"), "connection_refused"),
        (psycopg.OperationalError("server closed the connection unexpectedly"), "connection_lost"),
        (psycopg.OperationalError("could not receive data from server"), "receive_failed"),
        (psycopg.OperationalError("secret DSN"), "other_operational"),
        (psycopg.Error("secret DSN"), "database"),
        (RuntimeError("secret DSN"), "internal"),
    ],
)
def test_failure_detail_is_allowlisted(error, detail):
    assert soak.failure_detail(error) == detail


@pytest.mark.parametrize("field", ["worker_site", "worker_detail"])
def test_worker_rejects_unrecognized_diagnostics(monkeypatch, field):
    worker = soak.Worker.__new__(soak.Worker)
    worker.messages = queue.Queue()
    evidence = {
        "worker_error": "operational",
        "worker_stage": "poll",
        "worker_site": "polling:150",
        "worker_detail": "connection_timeout",
    }
    evidence[field] = "secret DSN"
    worker.messages.put(json.dumps(evidence))
    monkeypatch.setattr(worker, "send", lambda _: None)
    with pytest.raises(soak.SoakFailure, match="invalid worker error envelope"):
        worker.cycle()


def probe_container(port=54321):
    container = Mock()
    container.attrs = {
        "State": {"Running": True, "OOMKilled": False},
        "RestartCount": 0,
        "NetworkSettings": {
            "Ports": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(port)}]}
        },
    }
    container.exec_run.return_value = SimpleNamespace(exit_code=0)
    return container


def test_failure_probe_distinguishes_tcp_and_postgres_handshake(monkeypatch):
    container = probe_container()
    tcp = Mock(return_value=nullcontext())
    connect = Mock(side_effect=psycopg.errors.ConnectionTimeout("private DSN"))
    monkeypatch.setattr(soak.socket, "create_connection", tcp)
    monkeypatch.setattr(soak.psycopg, "connect", connect)
    result = soak.connection_failure_probe(container, 54321, "private DSN")
    assert result["host_tcp"] == "connected"
    assert result["host_postgres"] == "connection_timeout"
    assert result["host_postgres_code"] == "operational"
    assert result["internal_pg_ready"] == "accepting"
    assert result["binding_matches"] is True
    tcp.assert_called_once_with(("127.0.0.1", 54321), timeout=2)
    connect.assert_called_once_with("private DSN", connect_timeout=3)
    container.exec_run.assert_called_once_with(
        ["pg_isready", "-q", "-h", "127.0.0.1", "-p", "5432", "-t", "2"],
        stdout=True,
        stderr=True,
    )
    assert "private DSN" not in json.dumps(result)


def test_failure_probe_never_contacts_changed_binding(monkeypatch):
    container = probe_container(port=54322)
    tcp, connect = Mock(), Mock()
    monkeypatch.setattr(soak.socket, "create_connection", tcp)
    monkeypatch.setattr(soak.psycopg, "connect", connect)
    result = soak.connection_failure_probe(container, 54321, "private DSN")
    assert result["binding_matches"] is False
    assert result["internal_pg_ready"] == "accepting"
    assert "host_tcp" not in result and "host_postgres" not in result
    tcp.assert_not_called()
    connect.assert_not_called()


def test_failure_probe_records_unavailable_container_without_secrets():
    container = probe_container()
    container.reload.side_effect = RuntimeError("private path")
    result = soak.connection_failure_probe(container, 54321, "private DSN")
    assert result["container_inspection"] == "unavailable"
    assert "private" not in json.dumps(result)
    container.exec_run.assert_not_called()


def test_failure_probe_distinguishes_listener_refusal(monkeypatch):
    container = probe_container()
    container.exec_run.return_value = SimpleNamespace(exit_code=2)
    monkeypatch.setattr(
        soak.socket, "create_connection", Mock(side_effect=ConnectionRefusedError("secret"))
    )
    result = soak.connection_failure_probe(container, 54321, None)
    assert result["host_tcp"] == "refused"
    assert result["internal_pg_ready"] == "no_response"
    assert "host_postgres" not in result
    assert "secret" not in json.dumps(result)


@pytest.mark.parametrize("worker_failure", [False, True])
def test_failure_probe_targets_distinguish_disposable_roles(worker_failure):
    targets = soak.failure_probe_targets("admin dsn", "market dsn", worker_failure=worker_failure)
    assert targets["role"] == ("market_runtime" if worker_failure else "fixture_admin")
    assert targets["dsn"] == ("market dsn" if worker_failure else "admin dsn")
    assert targets["comparison_role"] == ("fixture_admin" if worker_failure else "market_runtime")
    assert targets["comparison_dsn"] == ("admin dsn" if worker_failure else "market dsn")


def test_failure_probe_separates_admin_and_runtime_outcomes(monkeypatch):
    container = probe_container()
    monkeypatch.setattr(soak.socket, "create_connection", Mock(return_value=nullcontext()))
    connect = Mock(side_effect=[psycopg.errors.ConnectionTimeout("admin secret"), nullcontext()])
    monkeypatch.setattr(soak.psycopg, "connect", connect)
    result = soak.connection_failure_probe(
        container,
        54321,
        **soak.failure_probe_targets("admin secret", "market secret", worker_failure=False),
    )
    assert result["host_postgres_role"] == "fixture_admin"
    assert result["host_postgres"] == "connection_timeout"
    assert result["host_postgres_comparison"]["role"] == "market_runtime"
    assert result["host_postgres_comparison"]["status"] == "connected"
    assert connect.call_count == 2
    assert "secret" not in json.dumps(result)


def test_failure_probe_comparison_is_blocked_on_binding_mismatch(monkeypatch):
    container = probe_container(port=54322)
    tcp, connect = Mock(), Mock()
    monkeypatch.setattr(soak.socket, "create_connection", tcp)
    monkeypatch.setattr(soak.psycopg, "connect", connect)
    result = soak.connection_failure_probe(
        container,
        54321,
        **soak.failure_probe_targets("admin secret", "market secret", worker_failure=False),
    )
    assert not result["binding_matches"]
    assert "host_postgres_comparison" not in result
    tcp.assert_not_called()
    connect.assert_not_called()


def test_connection_trace_records_wait_direction_and_preserves_failure(monkeypatch, tmp_path):
    def generator():
        yield (123456, 2)
        yield (123456, 1)
        yield (123456, 1)
        return "connection"

    def wait(gen, interval=0.0, timeout=None):
        assert next(gen) == (123456, 2)
        assert gen.send(2) == (123456, 1)
        assert gen.send(0) == (123456, 1)
        with pytest.raises(StopIteration) as end:
            gen.send(1)
        assert end.value.value == "connection"
        return end.value.value

    def connect(dsn, **kwargs):
        assert dsn == "private DSN"
        soak.psycopg.waiting.wait_conn(generator(), interval=0.1, timeout=3)
        raise psycopg.errors.ConnectionTimeout("private DSN")

    monkeypatch.setattr(soak.psycopg, "connect", connect)
    monkeypatch.setattr(soak.psycopg.waiting, "wait_conn", wait)
    restore = soak.install_connection_trace(tmp_path, "worker")
    try:
        with pytest.raises(psycopg.errors.ConnectionTimeout):
            soak.psycopg.connect("private DSN", connect_timeout=3)
    finally:
        restore()
    assert soak.psycopg.connect is connect
    assert soak.psycopg.waiting.wait_conn is wait
    raw = next(tmp_path.glob("connections-*.jsonl")).read_text()
    record = json.loads(raw)
    assert record["attempt"] == 1
    assert record["role"] == "worker"
    assert record["outcome"] == "failed"
    assert record["detail"] == "connection_timeout"
    assert record["last_wait"] == "read"
    assert record["wait_steps"] == 3
    assert record["empty_wakes"] == 1
    assert "private DSN" not in raw and "123456" not in raw


def test_connection_trace_returns_original_connection(monkeypatch, tmp_path):
    conn = object()
    connect = Mock(return_value=conn)
    monkeypatch.setattr(soak.psycopg, "connect", connect)
    restore = soak.install_connection_trace(tmp_path, "supervisor")
    try:
        assert soak.psycopg.connect("private DSN", autocommit=True) is conn
    finally:
        restore()
    connect.assert_called_once_with("private DSN", autocommit=True)
    record = json.loads(next(tmp_path.glob("connections-*.jsonl")).read_text())
    assert record["outcome"] == "connected"
    assert record["wait_steps"] == 0

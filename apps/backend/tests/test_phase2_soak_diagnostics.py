"""Secret-free failure evidence, without contacting a database."""

import json
import queue
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import phase2_soak as soak
import psycopg
import pytest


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

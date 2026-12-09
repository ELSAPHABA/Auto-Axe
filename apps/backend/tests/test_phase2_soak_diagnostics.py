"""Secret-free failure evidence, without contacting a database."""

import json
import queue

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
